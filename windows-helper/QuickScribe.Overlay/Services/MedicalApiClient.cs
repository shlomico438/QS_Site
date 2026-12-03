using System.IO;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace QuickScribe.Overlay.Services;

internal sealed class UploadSession
{
    public required string JobId { get; init; }
    public required string S3Key { get; init; }
    public string? Bucket { get; init; }
}

internal sealed class VisitResult
{
    public string? JobId { get; init; }
    public string CorrectedTranscript { get; set; } = "";
    public string ChiefComplaint { get; set; } = "";
    public string Examination { get; set; } = "";
    public string Recommendations { get; set; } = "";
}

internal enum SessionLink
{
    Accepted,
    Rejected,
    Unreachable,
}

internal sealed class MedicalApiClient
{
    private readonly Func<string> _tokenProvider;
    private readonly Func<string> _apiBaseProvider;
    private readonly Func<CancellationToken, Task<bool>>? _refreshSession;
    private readonly Action? _onSessionRejected;
    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromMinutes(4) };

    public MedicalApiClient(
        Func<string> tokenProvider,
        Func<string> apiBaseProvider,
        Func<CancellationToken, Task<bool>>? refreshSession = null,
        Action? onSessionRejected = null)
    {
        _tokenProvider = tokenProvider;
        _apiBaseProvider = apiBaseProvider;
        _refreshSession = refreshSession;
        _onSessionRejected = onSessionRejected;
    }

    /// <summary>
    /// Asks the site whether this login is accepted. The saved email alone is not enough.
    /// </summary>
    public async Task<SessionLink> ProbeSessionAsync(CancellationToken ct = default)
    {
        try
        {
            using var res = await SendAsync(
                    HttpMethod.Get,
                    "/api/medical/client/v1/config",
                    null,
                    ct,
                    timeoutMs: 12_000)
                .ConfigureAwait(false);
            var code = (int)res.StatusCode;
            if (code is >= 200 and < 300 or 403 or 428)
                return SessionLink.Accepted;
            if (code == 401)
                return SessionLink.Rejected;
            return SessionLink.Unreachable;
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"session probe failed: {ex.GetType().Name}: {ex.Message}");
            return SessionLink.Unreachable;
        }
    }

    public async Task<string> ReportMicEventAsync(
        string cause,
        string phase,
        string? deviceLabel,
        string sessionId,
        CancellationToken ct = default)
    {
        try
        {
            var payload = new Dictionary<string, object?>
            {
                ["cause"] = cause,
                ["phase"] = phase,
                ["browser_family"] = "other",
                ["os_family"] = "windows",
                ["device_label"] = string.IsNullOrWhiteSpace(deviceLabel) ? null : deviceLabel.Trim(),
                ["session_id"] = sessionId,
            };
            using var res = await SendAsync(HttpMethod.Post, "/api/medical/mic-event", payload, ct, timeoutMs: 8_000)
                .ConfigureAwait(false);
            if (!res.IsSuccessStatusCode)
                return "";
            using var doc = await ReadJson(res, ct).ConfigureAwait(false);
            return doc.RootElement.TryGetProperty("id", out var id) ? (id.GetString() ?? "") : "";
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"mic event failed: {ex.GetType().Name}: {ex.Message}");
            return "";
        }
    }

    public async Task ReportMicRecoveryAsync(string eventId, int recoverySeconds, CancellationToken ct = default)
    {
        try
        {
            using var res = await SendAsync(
                    HttpMethod.Post,
                    $"/api/medical/mic-event/{eventId}/recovered",
                    new Dictionary<string, object?> { ["recovery_seconds"] = recoverySeconds },
                    ct,
                    timeoutMs: 8_000)
                .ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"mic recovery failed: {ex.GetType().Name}: {ex.Message}");
        }
    }

    public async Task EnsureConfigAsync(CancellationToken ct = default)
    {
        using var res = await SendAsync(HttpMethod.Get, "/api/medical/client/v1/config", null, ct).ConfigureAwait(false);
        await EnsureOk(res, ct).ConfigureAwait(false);
    }

    public async Task<UploadSession> SignUploadAsync(string filename, string filetype, CancellationToken ct = default)
    {
        var payload = new
        {
            filename,
            filetype,
            isMedical = true,
            language = "he",
        };
        using var res = await SendAsync(HttpMethod.Post, "/api/sign-s3", payload, ct).ConfigureAwait(false);
        using var doc = await ReadJson(res, ct).ConfigureAwait(false);
        var root = doc.RootElement;
        var data = root.TryGetProperty("data", out var d) ? d : root;
        var jobId = GetString(data, "jobId", "job_id");
        var s3Key = GetString(data, "s3Key", "s3_key", "key");
        if (string.IsNullOrWhiteSpace(jobId) || string.IsNullOrWhiteSpace(s3Key))
            throw new InvalidOperationException("sign-s3 missing jobId/s3Key");
        return new UploadSession
        {
            JobId = jobId!,
            S3Key = s3Key!,
            Bucket = GetString(data, "bucket"),
        };
    }

    public async Task ArchiveRecordingAsync(
        UploadSession upload,
        string wavPath,
        string filetype,
        CancellationToken ct = default)
    {
        var baseUrl = NormalizeBase(_apiBaseProvider());
        var token = _tokenProvider();
        using var form = new MultipartFormDataContent();
        form.Add(new StringContent(upload.JobId), "jobId");
        form.Add(new StringContent(upload.S3Key), "s3Key");
        form.Add(new StringContent(filetype), "filetype");
        await using var fs = File.OpenRead(wavPath);
        var fileContent = new StreamContent(fs);
        fileContent.Headers.ContentType = new MediaTypeHeaderValue(filetype);
        form.Add(fileContent, "file", Path.GetFileName(wavPath));

        using var req = new HttpRequestMessage(HttpMethod.Post, $"{baseUrl}/api/medical/archive_recording");
        ApplyAuth(req, token);
        // Desktop helper: omit Origin (Bearer + entitlement).
        req.Content = form;
        using var res = await Http.SendAsync(req, ct).ConfigureAwait(false);
        await EnsureOk(res, ct).ConfigureAwait(false);
    }

    public async Task<string> RecoverFullTranscriptAsync(
        UploadSession upload,
        int durationMs,
        string? languageCode = null,
        CancellationToken ct = default)
    {
        durationMs = Math.Max(250, durationMs);
        var lang = OverlaySettings.NormalizeLanguage(languageCode);
        var locale = lang.StartsWith("en", StringComparison.OrdinalIgnoreCase) ? "en" : "he";
        var placeholder = GapPlaceholder(0, durationMs);
        var payload = new Dictionary<string, object?>
        {
            ["jobId"] = upload.JobId,
            ["s3Key"] = upload.S3Key,
            ["transcript"] = placeholder,
            ["durationMs"] = durationMs,
            ["locale"] = locale,
            ["language_code"] = lang,
            ["identify_multiple_languages"] = false,
            ["gaps"] = new[]
            {
                new Dictionary<string, object?>
                {
                    ["id"] = "full",
                    ["startMs"] = 0,
                    ["endMs"] = durationMs,
                    ["placeholder"] = placeholder,
                },
            },
        };
        if (!string.IsNullOrWhiteSpace(upload.Bucket))
            payload["bucket"] = upload.Bucket;

        using var res = await SendAsync(HttpMethod.Post, "/api/medical/transcribe_gaps", payload, ct, timeoutMs: 180_000)
            .ConfigureAwait(false);
        using var doc = await ReadJson(res, ct).ConfigureAwait(false);
        var transcript = GetString(doc.RootElement, "transcript") ?? "";
        if (string.IsNullOrWhiteSpace(transcript))
            throw new InvalidOperationException("לא התקבל תמלול מההקלטה");
        return transcript.Trim();
    }

    /// <summary>
    /// Fill jobs.user_name, user_email, and credit_minutes_used for this visit.
    /// The live helper does not run the website insert that normally writes them.
    /// </summary>
    public async Task StampJobAccountAsync(UploadSession upload, double durationSec, CancellationToken ct = default)
    {
        try
        {
            var stamped = await TryRecordVisitAsync(upload, durationSec, ct).ConfigureAwait(false);
            if (!stamped)
                stamped = await TryPatchJobsRowAsync(upload, durationSec, ct).ConfigureAwait(false);
            var minutes = CreditMinutes(durationSec);
            OverlayDebugLog.Write(
                stamped
                    ? $"job stamp ok minutes={minutes} job={upload.JobId}"
                    : $"job stamp failed minutes={minutes} job={upload.JobId}");
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"job stamp failed: {ex.GetType().Name}: {ex.Message}");
        }
    }

    private async Task<bool> TryRecordVisitAsync(UploadSession upload, double durationSec, CancellationToken ct)
    {
        var payload = new Dictionary<string, object?>
        {
            ["jobId"] = upload.JobId,
            ["s3Key"] = upload.S3Key,
            ["durationSec"] = durationSec,
            ["isMedical"] = true,
        };
        if (!string.IsNullOrWhiteSpace(upload.Bucket))
            payload["bucket"] = upload.Bucket;
        using var res = await SendAsync(
            HttpMethod.Post,
            "/api/medical/client/v1/record_visit",
            payload,
            ct).ConfigureAwait(false);
        if ((int)res.StatusCode == 404 || (int)res.StatusCode == 405)
            return false;
        if (!res.IsSuccessStatusCode)
        {
            OverlayDebugLog.Write($"job stamp api HTTP {(int)res.StatusCode}");
            return false;
        }
        return true;
    }

    private async Task<bool> TryPatchJobsRowAsync(UploadSession upload, double durationSec, CancellationToken ct)
    {
        var token = _tokenProvider();
        if (!TryReadAccount(token, out var userId, out var email, out var name))
        {
            OverlayDebugLog.Write("job stamp skipped: account missing from session");
            return false;
        }

        var patch = new Dictionary<string, object?>
        {
            ["updated_at"] = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ"),
        };
        if (!string.IsNullOrWhiteSpace(name))
            patch["user_name"] = name;
        if (!string.IsNullOrWhiteSpace(email))
            patch["user_email"] = email;
        if (durationSec > 0)
        {
            patch["file_duration_sec"] = durationSec;
            patch["credit_minutes_used"] = CreditMinutes(durationSec);
        }

        var url =
            $"{AppConfig.SupabaseUrl.TrimEnd('/')}/rest/v1/jobs" +
            $"?runpod_job_id=eq.{Uri.EscapeDataString(upload.JobId)}" +
            $"&user_id=eq.{Uri.EscapeDataString(userId)}";
        using var req = new HttpRequestMessage(HttpMethod.Patch, url);
        req.Headers.TryAddWithoutValidation("apikey", AppConfig.SupabaseAnonKey);
        req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        req.Headers.TryAddWithoutValidation("Prefer", "return=representation");
        req.Content = new StringContent(JsonSerializer.Serialize(patch), Encoding.UTF8, "application/json");
        using var res = await Http.SendAsync(req, ct).ConfigureAwait(false);
        var body = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
        {
            OverlayDebugLog.Write($"job stamp db HTTP {(int)res.StatusCode} {OverlayDebugLog.Preview(body, 180)}");
            return false;
        }
        var updated = body.TrimStart().StartsWith('[') && body.Trim() != "[]";
        if (!updated)
            OverlayDebugLog.Write("job stamp db updated 0 rows");
        return updated;
    }

    private static int CreditMinutes(double durationSec)
    {
        if (durationSec <= 0)
            return 0;
        return Math.Max(1, (int)Math.Ceiling(durationSec / 60.0));
    }

    private static bool TryReadAccount(string accessToken, out string userId, out string email, out string name)
    {
        userId = "";
        email = "";
        name = "";
        var parts = (accessToken ?? "").Split('.');
        if (parts.Length < 2)
            return false;
        try
        {
            var payload = parts[1].Replace('-', '+').Replace('_', '/');
            switch (payload.Length % 4)
            {
                case 2: payload += "=="; break;
                case 3: payload += "="; break;
            }
            var json = Encoding.UTF8.GetString(Convert.FromBase64String(payload));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            userId = root.TryGetProperty("sub", out var sub) ? sub.GetString() ?? "" : "";
            email = root.TryGetProperty("email", out var em) ? em.GetString() ?? "" : "";
            if (root.TryGetProperty("user_metadata", out var meta) && meta.ValueKind == JsonValueKind.Object)
            {
                name = FirstString(meta, "full_name", "name");
                if (string.IsNullOrWhiteSpace(name))
                {
                    var given = FirstString(meta, "given_name");
                    var family = FirstString(meta, "family_name");
                    name = string.Join(" ", new[] { given, family }.Where(part => !string.IsNullOrWhiteSpace(part)));
                }
            }
            if (string.IsNullOrWhiteSpace(name) && email.Contains('@'))
            {
                var local = email.Split('@')[0];
                name = local.Length == 0 ? "" : char.ToUpperInvariant(local[0]) + local[1..];
            }
            return !string.IsNullOrWhiteSpace(userId);
        }
        catch
        {
            return false;
        }
    }

    private static string FirstString(JsonElement obj, params string[] names)
    {
        foreach (var name in names)
        {
            if (obj.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String)
            {
                var text = value.GetString()?.Trim() ?? "";
                if (text.Length > 0)
                    return text;
            }
        }
        return "";
    }

    /// <summary>
    /// Medical «התאמה רפואית»: ASR typo + phonetic medical-term cleanup (no summary).
    /// </summary>
    public async Task<(string Cleaned, bool Changed)> FixMedicalTyposAsync(
        string transcript,
        string? jobId = null,
        CancellationToken ct = default)
    {
        transcript = (transcript ?? "").Trim();
        if (string.IsNullOrEmpty(transcript))
            throw new InvalidOperationException("אין תמלול להתאמה");

        var payload = new Dictionary<string, object?>
        {
            ["mode"] = "typo_fix",
            ["typoFix"] = true,
            ["isMedical"] = true,
            ["target_lang"] = "preserve",
            ["text"] = transcript,
        };
        if (!string.IsNullOrWhiteSpace(jobId))
            payload["jobId"] = jobId.Trim();

        using var res = await SendAsync(
                HttpMethod.Post,
                "/api/format_transcript_summary",
                payload,
                ct,
                timeoutMs: 120_000)
            .ConfigureAwait(false);
        using var doc = await ReadJson(res, ct).ConfigureAwait(false);
        var root = doc.RootElement;
        var cleaned = (GetString(root, "clean_transcript", "cleanTranscript") ?? "").Trim();
        if (string.IsNullOrEmpty(cleaned))
            throw new InvalidOperationException("התאמה רפואית לא החזירה טקסט");
        var changed = root.TryGetProperty("changed", out var ch) && ch.ValueKind is JsonValueKind.True or JsonValueKind.False
            ? ch.GetBoolean()
            : !string.Equals(cleaned, transcript, StringComparison.Ordinal);
        return (cleaned, changed);
    }

    /// <summary>Summarize a pasted/edited transcript without uploading audio.</summary>
    public async Task<VisitResult> ProcessTranscriptAsync(
        string transcript,
        string? jobId = null,
        CancellationToken ct = default)
    {
        transcript = (transcript ?? "").Trim();
        if (string.IsNullOrEmpty(transcript))
            throw new InvalidOperationException("אין תמלול לעיבוד");

        jobId = string.IsNullOrWhiteSpace(jobId)
            ? $"job_paste_{Guid.NewGuid():N}"
            : jobId.Trim();

        using var res = await SendAsync(
                HttpMethod.Post,
                "/api/medical/client/v1/process",
                new { jobId, transcript },
                ct,
                timeoutMs: 120_000)
            .ConfigureAwait(false);
        using var doc = await ReadJson(res, ct).ConfigureAwait(false);
        return ParseVisitResult(doc.RootElement);
    }

    public async Task<VisitResult> FinalizeAsync(
        UploadSession upload,
        string transcript,
        double durationSec,
        CancellationToken ct = default)
    {
        var payload = new Dictionary<string, object?>
        {
            ["jobId"] = upload.JobId,
            ["s3Key"] = upload.S3Key,
            ["transcript"] = transcript,
            ["durationSec"] = durationSec,
        };
        if (!string.IsNullOrWhiteSpace(upload.Bucket))
            payload["bucket"] = upload.Bucket;

        try
        {
            using var res = await SendAsync(HttpMethod.Post, "/api/medical/client/v1/finalize", payload, ct, timeoutMs: 120_000)
                .ConfigureAwait(false);
            using var doc = await ReadJson(res, ct).ConfigureAwait(false);
            return ParseVisitResult(doc.RootElement);
        }
        catch (ApiException ex) when (ex.StatusCode == 502 || ex.TranscriptionFinalized)
        {
            using var res = await SendAsync(
                    HttpMethod.Post,
                    "/api/medical/client/v1/process",
                    new { jobId = upload.JobId, transcript },
                    ct,
                    timeoutMs: 120_000)
                .ConfigureAwait(false);
            using var doc = await ReadJson(res, ct).ConfigureAwait(false);
            return ParseVisitResult(doc.RootElement);
        }
    }

    private async Task<HttpResponseMessage> SendAsync(
        HttpMethod method,
        string path,
        object? body,
        CancellationToken ct,
        int timeoutMs = 30_000)
    {
        var res = await SendOnceAsync(method, path, body, ct, timeoutMs).ConfigureAwait(false);
        if ((int)res.StatusCode != 401 || _refreshSession is null)
            return res;

        res.Dispose();
        try
        {
            await _refreshSession(ct).ConfigureAwait(false);
        }
        catch
        {
            // The retry below still carries the rejected login to the caller.
        }
        var again = await SendOnceAsync(method, path, body, ct, timeoutMs).ConfigureAwait(false);
        if ((int)again.StatusCode == 401)
            _onSessionRejected?.Invoke();
        return again;
    }

    private async Task<HttpResponseMessage> SendOnceAsync(
        HttpMethod method,
        string path,
        object? body,
        CancellationToken ct,
        int timeoutMs)
    {
        var baseUrl = NormalizeBase(_apiBaseProvider());
        var token = _tokenProvider();
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeoutMs);

        using var req = new HttpRequestMessage(method, $"{baseUrl}{path}");
        ApplyAuth(req, token);
        if (body is not null)
        {
            req.Content = new StringContent(
                JsonSerializer.Serialize(body),
                Encoding.UTF8,
                "application/json");
        }

        return await Http.SendAsync(req, cts.Token).ConfigureAwait(false);
    }

    private static void ApplyAuth(HttpRequestMessage req, string token)
    {
        req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        req.Headers.TryAddWithoutValidation("X-QS-Access-Token", token);
        // Intentionally no Origin header for the Windows helper.
    }

    private static string NormalizeBase(string value)
    {
        var raw = (value ?? "").Trim().TrimEnd('/');
        if (string.IsNullOrEmpty(raw))
            raw = AppConfig.DefaultApiBase;
        if (raw.EndsWith("/medical", StringComparison.OrdinalIgnoreCase))
            raw = raw[..^"/medical".Length].TrimEnd('/');
        return raw;
    }

    private static async Task EnsureOk(HttpResponseMessage res, CancellationToken ct)
    {
        if (res.IsSuccessStatusCode)
            return;
        var body = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        throw ApiException.From(res.StatusCode, body);
    }

    private static async Task<JsonDocument> ReadJson(HttpResponseMessage res, CancellationToken ct)
    {
        var body = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
            throw ApiException.From(res.StatusCode, body);
        return JsonDocument.Parse(string.IsNullOrWhiteSpace(body) ? "{}" : body);
    }

    private static VisitResult ParseVisitResult(JsonElement root)
    {
        var sections = root.TryGetProperty("sections", out var s) ? s : default;
        var chief = GetSection(sections, "medical_chief_complaint")
            ?? GetString(root, "medical_chief_complaint")
            ?? "";
        var exam = GetSection(sections, "medical_examination_transcript")
            ?? GetString(root, "medical_examination_transcript")
            ?? "";
        var recs = GetSection(sections, "medical_patient_recommendations")
            ?? GetString(root, "medical_patient_recommendations")
            ?? "";

        // Older servers / personal-template letter mode: whole note in chief only.
        if (string.IsNullOrWhiteSpace(exam) && string.IsNullOrWhiteSpace(recs))
            SplitLetterIntoPanes(chief, out chief, out exam, out recs);

        return new VisitResult
        {
            JobId = GetString(root, "jobId", "job_id"),
            CorrectedTranscript = GetString(root, "correctedTranscript", "corrected_transcript") ?? "",
            ChiefComplaint = chief,
            Examination = exam,
            Recommendations = recs,
        };
    }

    private static void SplitLetterIntoPanes(
        string letter,
        out string chief,
        out string exam,
        out string recs)
    {
        chief = letter ?? "";
        exam = "";
        recs = "";
        if (string.IsNullOrWhiteSpace(letter))
            return;

        var lines = letter.Replace("\r\n", "\n").Split('\n');
        var chiefLines = new List<string>();
        var examLines = new List<string>();
        var recLines = new List<string>();
        var bucket = chiefLines;

        foreach (var raw in lines)
        {
            var role = PaneRoleForLine(raw);
            if (role == "exam")
                bucket = examLines;
            else if (role == "rec")
                bucket = recLines;
            else if (role == "chief" && examLines.Count == 0 && recLines.Count == 0)
                bucket = chiefLines;
            bucket.Add(raw);
        }

        if (examLines.Count == 0 && recLines.Count == 0)
            return;

        chief = string.Join("\n", chiefLines).Trim();
        exam = string.Join("\n", examLines).Trim();
        recs = string.Join("\n", recLines).Trim();
    }

    private static string? PaneRoleForLine(string line)
    {
        var probe = Regex.Replace((line ?? "").Replace("*", " "), @"\s+", " ").Trim();
        probe = Regex.Replace(probe, @"^[\s·•\-–—]+", "").Trim();
        if (string.IsNullOrEmpty(probe))
            return null;

        var label = Regex.Split(probe, @"\s*[:：\-–—]\s*")[0].Trim();
        var first = label.Split(' ', 2)[0].Trim();
        foreach (var candidate in new[] { label, first })
        {
            var c = candidate.Trim().ToLowerInvariant();
            if (c is "ממצאים" or "בבדיקה" or "בדיקה" or "examination" or "findings"
                || c.StartsWith("בדיקה אורתופדית") || c.StartsWith("בדיקה נוירולוגית")
                || c.StartsWith("orthopedic examination") || c.StartsWith("neurological examination")
                || c.StartsWith("past medical") || c.StartsWith("past history")
                || c.StartsWith("medications") || c.StartsWith("range of motion")
                || c.StartsWith("mental status") || c.StartsWith("cranial nerves"))
                return "exam";
            if (c is "המלצות" or "המלצות למטופל" or "לסיכום" or "plan" or "assessment"
                || c.StartsWith("המלצות") || c.StartsWith("לסיכום") || c.StartsWith("הערכה")
                || c.StartsWith("assessment") || c.StartsWith("plan")
                || c.StartsWith("סיכום והמלצות"))
                return "rec";
            if (c is "תלונה" or "ברקע" or "הנדון" or "אנמנזה" or "hpi"
                || c.StartsWith("תלונה") || c.StartsWith("chief complaint")
                || c.StartsWith("history of present"))
                return "chief";
        }
        return null;
    }

    private static string? GetSection(JsonElement sections, string key)
    {
        if (sections.ValueKind != JsonValueKind.Object)
            return null;
        return GetString(sections, key);
    }

    private static string? GetString(JsonElement el, params string[] names)
    {
        foreach (var name in names)
        {
            if (el.TryGetProperty(name, out var p) && p.ValueKind == JsonValueKind.String)
                return p.GetString();
        }
        return null;
    }

    private static string GapPlaceholder(int startMs, int endMs)
    {
        static string Fmt(int ms)
        {
            var total = Math.Max(0, ms / 1000);
            return $"{total / 60:00}:{total % 60:00}";
        }
        return $"[קטע בהשלמה {Fmt(startMs)}–{Fmt(endMs)}]";
    }
}

internal sealed class ApiException : Exception
{
    public int StatusCode { get; }
    public bool TranscriptionFinalized { get; }

    public ApiException(int statusCode, string message, bool transcriptionFinalized = false)
        : base(message)
    {
        StatusCode = statusCode;
        TranscriptionFinalized = transcriptionFinalized;
    }

    public static ApiException From(System.Net.HttpStatusCode status, string body)
    {
        var code = (int)status;
        var message = $"http_{code}";
        var finalized = false;
        try
        {
            using var doc = JsonDocument.Parse(body);
            if (doc.RootElement.TryGetProperty("error", out var err))
                message = err.GetString() ?? message;
            else if (doc.RootElement.TryGetProperty("message", out var msg))
                message = msg.GetString() ?? message;
            if (doc.RootElement.TryGetProperty("transcriptionFinalized", out var tf)
                && tf.ValueKind is JsonValueKind.True)
                finalized = true;
        }
        catch
        {
            if (!string.IsNullOrWhiteSpace(body))
                message = body.Length > 180 ? body[..180] : body;
        }

        return new ApiException(code, Friendly(code, message), finalized);
    }

    private static string Friendly(int status, string raw)
    {
        return raw switch
        {
            "medical_auth_required" => "נדרשת התחברות מחדש",
            "extension_origin_not_allowed" => "שגיאת Origin — השתמשו בעוזר שולחני ללא Origin",
            "medical_onboarding_required" => "יש להשלים onboarding רפואי באתר",
            "medical_entitlement_unavailable" => "שירות הזכאות זמנית לא זמין — נסו שוב",
            _ when status == 401 => "נדרשת התחברות מחדש",
            _ when status == 403 => raw,
            _ => raw,
        };
    }
}
