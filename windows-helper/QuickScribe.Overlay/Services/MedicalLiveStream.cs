using System.Collections.Concurrent;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using SocketIOClient;
using SocketIOClient.Transport;
using IoClient = SocketIOClient.SocketIO;

namespace QuickScribe.Overlay.Services;

/// <summary>
/// Live medical ASR: Socket.IO for start/stop/events; PCM via HTTP
/// POST /api/medical_transcribe_audio?sid=… (same pattern as the Chrome extension).
/// Buffers mic PCM while the AWS session arms so the first spoken words are not lost.
/// </summary>
internal sealed class MedicalLiveStream : IDisposable
{
    private static readonly HttpClient Http = CreateAudioHttp();

    private static HttpClient CreateAudioHttp()
    {
        var handler = new SocketsHttpHandler
        {
            MaxConnectionsPerServer = 4,
            PooledConnectionLifetime = TimeSpan.FromMinutes(2),
            ConnectTimeout = TimeSpan.FromSeconds(8),
        };
        return new HttpClient(handler, disposeHandler: true)
        {
            Timeout = TimeSpan.FromSeconds(8),
        };
    }
    /// <summary>~6s of 16 kHz mono 16-bit PCM — enough to cover Socket.IO + AWS ready.</summary>
    private const int MaxPreReadyBytes = 16000 * 2 * 6;

    private readonly Func<string> _tokenProvider;
    private readonly Func<string> _apiBaseProvider;
    private IoClient? _socket;
    private string _apiBase = "";
    private readonly ConcurrentQueue<byte[]> _pcmQueue = new();
    private int _queuedBytes;
    private int _httpBusy;
    private int _chunksSent;
    private int _bytesPosted;
    private int _postOk;
    private int _postFail;
    private int _lastHttpStatus;
    private string _lastHttpError = "";
    private long _lastTextChangeTicks;
    private long _lastSpeechTicks;
    private int _stallLogged;
    private int _captureChunks;
    private int _captureBytes;
    private float _lastRms;
    private float _lastPeak;
    private int _acceptingPcm;
    private int _socketAudio;

    public bool Ready { get; private set; }
    public bool Failed { get; private set; }
    public string Transcript { get; private set; } = "";
    public bool IsHealthy => _socket?.Connected == true && Ready && !Failed && _chunksSent > 0;

    /// <summary>
    /// True when the mic kept hearing speech for 4s after the last real transcript change.
    /// A trailing period from AWS does not count as new speech.
    /// </summary>
    public bool LiveTextStale
    {
        get
        {
            var speech = Interlocked.Read(ref _lastSpeechTicks);
            var text = Interlocked.Read(ref _lastTextChangeTicks);
            if (speech == 0 || text == 0)
                return false;
            return speech - text >= 4000;
        }
    }

    public void NoteSpeech()
    {
        Interlocked.Exchange(ref _lastSpeechTicks, Environment.TickCount64);
        if (!LiveTextStale)
            return;
        if (Interlocked.Exchange(ref _stallLogged, 1) != 0)
            return;
        var textAge = Environment.TickCount64 - Interlocked.Read(ref _lastTextChangeTicks);
        OverlayDebugLog.Write(
            $"live text stalled while speech continues textAgeMs={textAge} postOk={_postOk} postFail={_postFail} lastHttp={_lastHttpStatus} {MicTrace()} lastError={OverlayDebugLog.Preview(_lastHttpError, 180)}");
    }

    public string MicTrace() =>
        $"micChunks={_captureChunks} micBytes={_captureBytes} rms={_lastRms:F4} peak={_lastPeak:F4} gain={SpeechGain.Last:F2}";

    public event Action<string>? PartialChanged;
    public event Action<string>? StatusChanged;

    public MedicalLiveStream(Func<string> tokenProvider, Func<string> apiBaseProvider)
    {
        _tokenProvider = tokenProvider;
        _apiBaseProvider = apiBaseProvider;
    }

    /// <summary>Start accepting PCM before the socket is up, so the words spoken during reconnect are kept.</summary>
    public void BeginBuffering()
    {
        Ready = false;
        Failed = false;
        DrainQueue();
        Volatile.Write(ref _acceptingPcm, 1);
    }

    public async Task StartAsync(
        int sampleRateHz = 16000,
        string languageCode = "he-IL",
        CancellationToken ct = default,
        string? committedTranscript = null)
    {
        var keepQueue = Volatile.Read(ref _acceptingPcm) == 1;
        Failed = false;
        Ready = false;
        Transcript = (committedTranscript ?? "").Trim();
        _chunksSent = 0;
        _bytesPosted = 0;
        _postOk = 0;
        _postFail = 0;
        _lastHttpStatus = 0;
        _lastHttpError = "";
        _captureChunks = 0;
        _captureBytes = 0;
        Volatile.Write(ref _socketAudio, 0);
        _lastRms = 0;
        _lastPeak = 0;
        if (!keepQueue)
        {
            DrainQueue();
            Volatile.Write(ref _acceptingPcm, 1);
        }

        _apiBase = NormalizeBase(_apiBaseProvider());
        var token = _tokenProvider();
        if (string.IsNullOrWhiteSpace(token))
            throw new InvalidOperationException("medical_auth_required");

        // Match website medical UI: fixed locale (he/en) — not "auto" multi-language.
        // Multi-language causes mid-utterance HE↔EN flips that break live field typing.
        var lang = OverlaySettings.NormalizeLanguage(languageCode);

        using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct);
        linked.CancelAfter(TimeSpan.FromSeconds(20));
        var tokenCt = linked.Token;

        _socket = new IoClient(_apiBase, new SocketIOOptions
        {
            // Stay on polling. AutoUpgrade to WebSocket hangs against local
            // gevent/Flask-SocketIO (ConnectAsync never returns; start never emits).
            Transport = TransportProtocol.Polling,
            AutoUpgrade = false,
            EIO = SocketIO.Core.EngineIO.V4,
            Reconnection = false,
            ConnectionTimeout = TimeSpan.FromSeconds(8),
        });

        _socket.On("medical_transcribe_event", response =>
        {
            try
            {
                if (TryReadPayload(response, out var payload))
                    HandleEvent(payload);
            }
            catch (Exception ex)
            {
                OverlayDebugLog.Write($"stream event parse failed: {ex.GetType().Name}: {ex.Message}");
            }
        });

        _socket.OnDisconnected += (_, reason) =>
        {
            OverlayDebugLog.Write(
                $"stream disconnected ready={Ready} failed={Failed} reason={reason}");
            if (!Ready)
            {
                Failed = true;
                StatusChanged?.Invoke("disconnected");
            }
        };

        StatusChanged?.Invoke("מתחבר לתמלול חי…");
        try
        {
            await _socket.ConnectAsync().WaitAsync(tokenCt).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            Failed = true;
            throw new TimeoutException("socket_connect_timeout");
        }
        catch (Exception ex)
        {
            Failed = true;
            throw new InvalidOperationException($"socket_connect_failed:{ex.GetType().Name}", ex);
        }

        StatusChanged?.Invoke("starting");
        try
        {
            await _socket.EmitAsync("medical_transcribe_start", new Dictionary<string, object?>
            {
                ["action"] = "start",
                ["client"] = "windows_helper",
                ["client_version"] = AppConfig.AppVersion,
                ["access_token"] = token,
                ["sample_rate_hz"] = sampleRateHz,
                ["language_code"] = lang,
                ["identify_multiple_languages"] = false,
                ["preferred_language"] = lang,
                ["committed_transcript"] = Transcript,
                ["transcript_prefix"] = Transcript,
            }).WaitAsync(tokenCt).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            Failed = true;
            throw new TimeoutException("socket_start_timeout");
        }

        // Match extension: AWS session can take up to ~15s after start.
        var deadline = DateTime.UtcNow.AddSeconds(15);
        while (!Ready && !Failed && DateTime.UtcNow < deadline)
        {
            tokenCt.ThrowIfCancellationRequested();
            await Task.Delay(50, tokenCt).ConfigureAwait(false);
        }

        if (Failed)
            throw new InvalidOperationException("stream_rejected");
        if (!Ready)
            throw new TimeoutException("stream_not_ready");
        if (string.IsNullOrEmpty(_socket.Id))
            throw new InvalidOperationException("socket_sid_missing");

        // Flush anything buffered while AWS was arming.
        _ = PumpHttpAsync();
        StatusChanged?.Invoke("מקליט (תמלול חי)");
    }

    public void SendPcm(byte[] buffer, int offset, int count)
    {
        if (Volatile.Read(ref _acceptingPcm) == 0 || Failed || count <= 0)
            return;
        MeasurePcm16(buffer, offset, count, out var rms, out var peak);
        _lastRms = rms;
        _lastPeak = peak;
        var chunkNo = ++_captureChunks;
        _captureBytes += count;
        if (chunkNo == 1 || chunkNo == 10 || chunkNo == 25 || chunkNo % 50 == 0)
        {
            OverlayDebugLog.Write(
                $"mic chunks={chunkNo} rms={rms:F4} peak={peak:F4} gain={SpeechGain.Last:F2} queued={Volatile.Read(ref _queuedBytes)} ready={Ready} postOk={_postOk} postFail={_postFail}");
        }

        var copy = new byte[count];
        Buffer.BlockCopy(buffer, offset, copy, 0, count);

        // Cap pre-ready backlog so a slow connect cannot grow without bound.
        if (!Ready)
        {
            while (Volatile.Read(ref _queuedBytes) + count > MaxPreReadyBytes
                   && _pcmQueue.TryDequeue(out var drop))
            {
                Interlocked.Add(ref _queuedBytes, -drop.Length);
            }
        }

        _pcmQueue.Enqueue(copy);
        Interlocked.Add(ref _queuedBytes, count);
        if (Ready)
            _ = PumpHttpAsync();
    }

    public async Task<(string Transcript, bool Failed)> StopAsync(CancellationToken ct = default)
    {
        Volatile.Write(ref _acceptingPcm, 0);
        var drainDeadline = DateTime.UtcNow.AddSeconds(2);
        while ((!_pcmQueue.IsEmpty || Volatile.Read(ref _httpBusy) != 0)
               && DateTime.UtcNow < drainDeadline)
        {
            await PumpHttpAsync().ConfigureAwait(false);
            await Task.Delay(40, ct).ConfigureAwait(false);
        }

        var sock = _socket;
        if (sock is null)
        {
            OverlayDebugLog.Write(
                $"stream stop aborted: socket missing ready={Ready} failed={Failed} chunks={_chunksSent} {MicTrace()}");
            return (Transcript, Failed || !Ready);
        }

        var finalTcs = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        void OnFinal(SocketIOResponse response)
        {
            try
            {
                if (!TryReadPayload(response, out var payload))
                    return;
                HandleEvent(payload);
                var type = payload.TryGetProperty("type", out var t) ? t.GetString() ?? "" : "";
                if (type is "transcript" or "final" or "error")
                    finalTcs.TrySetResult(true);
            }
            catch
            {
                finalTcs.TrySetResult(false);
            }
        }

        sock.On("medical_transcribe_event", OnFinal);
        var finalSeen = "timeout";
        try
        {
            using var stopCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            stopCts.CancelAfter(TimeSpan.FromSeconds(5));
            await sock.EmitAsync("medical_transcribe_stop").WaitAsync(stopCts.Token).ConfigureAwait(false);
            var finished = await Task.WhenAny(finalTcs.Task, Task.Delay(5000, ct)).ConfigureAwait(false);
            finalSeen = finished == finalTcs.Task
                ? (finalTcs.Task.IsCompletedSuccessfully && finalTcs.Task.Result ? "yes" : "handler-failed")
                : "timeout";
        }
        catch (Exception ex)
        {
            finalSeen = "threw";
            OverlayDebugLog.Write($"stream stop threw: {ex.GetType().Name}: {ex.Message}");
        }

        OverlayDebugLog.Write(
            $"stream stop ready={Ready} failed={Failed} chunks={_chunksSent} bytes={_bytesPosted} " +
            $"postOk={_postOk} postFail={_postFail} lastHttp={_lastHttpStatus} " +
            $"queueLeft={Volatile.Read(ref _queuedBytes)} final={finalSeen} {MicTrace()} " +
            $"lastError={OverlayDebugLog.Preview(_lastHttpError, 240)}");

        try { await sock.DisconnectAsync().WaitAsync(TimeSpan.FromSeconds(2)).ConfigureAwait(false); }
        catch { /* ignore */ }
        try { sock.Dispose(); } catch { /* ignore */ }
        _socket = null;

        return (Transcript, Failed || !Ready || _chunksSent == 0);
    }

    public void Dispose()
    {
        Volatile.Write(ref _acceptingPcm, 0);
        try
        {
            var sock = _socket;
            _socket = null;
            if (sock is null)
                return;
            try { sock.DisconnectAsync().Wait(1500); } catch { /* ignore */ }
            try { sock.Dispose(); } catch { /* ignore */ }
        }
        catch
        {
            // ignore
        }
    }

    private void DrainQueue()
    {
        while (_pcmQueue.TryDequeue(out _)) { }
        Volatile.Write(ref _queuedBytes, 0);
    }

    private static bool TryReadPayload(SocketIOResponse response, out JsonElement payload)
    {
        payload = default;
        try
        {
            payload = response.GetValue<JsonElement>();
            if (payload.ValueKind == JsonValueKind.Object)
                return true;
            if (payload.ValueKind == JsonValueKind.Array && payload.GetArrayLength() > 0)
            {
                payload = payload[0];
                return payload.ValueKind == JsonValueKind.Object;
            }
        }
        catch
        {
            // fall through
        }

        try
        {
            var raw = response.ToString();
            if (string.IsNullOrWhiteSpace(raw))
                return false;
            using var doc = JsonDocument.Parse(raw);
            if (doc.RootElement.ValueKind == JsonValueKind.Object)
            {
                payload = doc.RootElement.Clone();
                return true;
            }
            if (doc.RootElement.ValueKind == JsonValueKind.Array && doc.RootElement.GetArrayLength() > 0
                && doc.RootElement[0].ValueKind == JsonValueKind.Object)
            {
                payload = doc.RootElement[0].Clone();
                return true;
            }
        }
        catch
        {
            // ignore
        }
        return false;
    }

    private void HandleEvent(JsonElement payload)
    {
        if (payload.ValueKind != JsonValueKind.Object)
            return;
        var type = payload.TryGetProperty("type", out var t) ? t.GetString() ?? "" : "";
        if (type is "connected" or "starting" or "ready" or "resuming")
        {
            var extra = "";
            if (payload.TryGetProperty("language_code", out var langEl))
                extra += " lang=" + langEl;
            if (payload.TryGetProperty("identify_multiple_languages", out var multiEl))
                extra += " multi=" + multiEl;
            if (payload.TryGetProperty("preferred_language", out var prefEl))
                extra += " preferred=" + prefEl;
            OverlayDebugLog.Write($"stream {type}{extra}");
            if (type is "ready" or "resuming")
            {
                Ready = true;
                _ = PumpHttpAsync();
            }
            StatusChanged?.Invoke(type == "resuming" ? "ready" : type);
            return;
        }
        if (type is "partial" or "transcript" or "final")
        {
            var text = GetText(payload);
            OverlayDebugLog.Write($"stream {type} chars={text.Length} {OverlayDebugLog.Preview(text)}");
            if (!string.IsNullOrWhiteSpace(text))
            {
                if (!SameUtterance(Transcript, text))
                {
                    Interlocked.Exchange(ref _lastTextChangeTicks, Environment.TickCount64);
                    Interlocked.Exchange(ref _stallLogged, 0);
                }
                Transcript = text;
                PartialChanged?.Invoke(text);
            }
            return;
        }
        if (type == "error")
        {
            Failed = true;
            var err = payload.TryGetProperty("error", out var e) ? e.GetString() : "stream_error";
            OverlayDebugLog.Write($"stream error {err}");
            StatusChanged?.Invoke($"error:{err}");
        }
    }

    private static string GetText(JsonElement payload)
    {
        if (payload.TryGetProperty("transcript", out var tr) && tr.ValueKind == JsonValueKind.String)
            return tr.GetString()?.Trim() ?? "";
        if (payload.TryGetProperty("text", out var tx) && tx.ValueKind == JsonValueKind.String)
            return tx.GetString()?.Trim() ?? "";
        return "";
    }

    private static void MeasurePcm16(byte[] buffer, int offset, int count, out float rms, out float peak)
    {
        long sumSq = 0;
        var samples = 0;
        var peakAbs = 0;
        var end = offset + count;
        for (var i = offset; i + 1 < end; i += 2)
        {
            var sample = (short)(buffer[i] | (buffer[i + 1] << 8));
            var abs = sample == short.MinValue ? 32768 : Math.Abs(sample);
            if (abs > peakAbs)
                peakAbs = abs;
            sumSq += (long)sample * sample;
            samples++;
        }

        peak = samples == 0 ? 0f : peakAbs / 32768f;
        rms = samples == 0 ? 0f : MathF.Sqrt(sumSq / (float)samples) / 32768f;
    }

    private static bool SameUtterance(string previous, string next)
    {
        return string.Equals(CoreText(previous), CoreText(next), StringComparison.Ordinal);
    }

    private static string CoreText(string value)
    {
        return (value ?? "").Trim().TrimEnd('.', '。', '…', '!', '?', ',', ';', ':', ' ', '\u05C3');
    }

    private async Task PumpHttpAsync()
    {
        if (!Ready || Failed)
            return;
        if (Interlocked.CompareExchange(ref _httpBusy, 1, 0) != 0)
            return;
        try
        {
            while (_pcmQueue.TryDequeue(out var first))
            {
                Interlocked.Add(ref _queuedBytes, -first.Length);
                var parts = new List<byte[]> { first };
                var total = first.Length;
                // Smaller first batches after ready so AWS sees audio sooner.
                var batchLimit = _chunksSent == 0 ? 2400 : 32000;
                while (_pcmQueue.TryDequeue(out var next))
                {
                    Interlocked.Add(ref _queuedBytes, -next.Length);
                    parts.Add(next);
                    total += next.Length;
                    if (total >= batchLimit)
                        break;
                }
                if (total <= 0)
                    continue;
                var merged = new byte[total];
                var offset = 0;
                foreach (var part in parts)
                {
                    Buffer.BlockCopy(part, 0, merged, offset, part.Length);
                    offset += part.Length;
                }
                await PostAudioAsync(merged).ConfigureAwait(false);
            }
        }
        finally
        {
            Volatile.Write(ref _httpBusy, 0);
            if (!_pcmQueue.IsEmpty && Ready && !Failed)
                _ = PumpHttpAsync();
        }
    }

    private async Task PostAudioAsync(byte[] pcm)
    {
        var sid = _socket?.Id;
        if (string.IsNullOrEmpty(sid) || Failed)
            return;
        if (Volatile.Read(ref _socketAudio) != 0)
        {
            _chunksSent++;
            await PostAudioSocketAsync(pcm).ConfigureAwait(false);
            return;
        }
        _chunksSent++;
        var started = Environment.TickCount64;
        try
        {
            using var content = new ByteArrayContent(pcm);
            content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            using var res = await Http.PostAsync(
                $"{_apiBase}/api/medical_transcribe_audio?sid={Uri.EscapeDataString(sid)}",
                content,
                timeout.Token).ConfigureAwait(false);
            var elapsed = Environment.TickCount64 - started;
            if (elapsed >= 1500)
                OverlayDebugLog.Write($"audio post slow {elapsed}ms bytes={pcm.Length} status={(int)res.StatusCode}");
            _lastHttpStatus = (int)res.StatusCode;
            if ((int)res.StatusCode == 409)
            {
                // The audio POST landed on a process that does not hold this
                // Socket.IO session. The website keeps going by sending PCM on
                // the socket itself; killing the stream here drops the visit.
                _postFail++;
                _lastHttpError = "HTTP 409 no_bridge";
                if (Interlocked.Exchange(ref _socketAudio, 1) == 0)
                    OverlayDebugLog.Write("audio post HTTP 409 no_bridge; continuing on the socket");
                await PostAudioSocketAsync(pcm).ConfigureAwait(false);
                return;
            }
            if (!res.IsSuccessStatusCode)
            {
                _postFail++;
                var errBody = "";
                try { errBody = await res.Content.ReadAsStringAsync().ConfigureAwait(false); }
                catch { /* ignore */ }
                _lastHttpError = $"HTTP {(int)res.StatusCode} {errBody}";
                if (_postFail <= 3)
                    OverlayDebugLog.Write($"audio post fail {OverlayDebugLog.Preview(_lastHttpError, 240)}");
                return;
            }
            _postOk++;
            _bytesPosted += pcm.Length;
            var body = await res.Content.ReadAsStringAsync().ConfigureAwait(false);
            if (string.IsNullOrWhiteSpace(body))
                return;
            using var doc = JsonDocument.Parse(body);
            if (doc.RootElement.ValueKind == JsonValueKind.Object)
                HandleEvent(doc.RootElement);
        }
        catch (OperationCanceledException)
        {
            _postFail++;
            _lastHttpError = "timeout 5000ms";
            OverlayDebugLog.Write($"audio post timeout 5000ms bytes={pcm.Length} postFail={_postFail}");
        }
        catch (Exception ex)
        {
            _postFail++;
            _lastHttpError = $"{ex.GetType().Name}: {ex.Message}";
            if (_postFail <= 5)
                OverlayDebugLog.Write($"audio post fail {OverlayDebugLog.Preview(_lastHttpError, 240)}");
        }
    }

    private async Task PostAudioSocketAsync(byte[] pcm)
    {
        var sock = _socket;
        if (sock is null || !sock.Connected || Failed)
            return;
        var ackTcs = new TaskCompletionSource<JsonElement?>(TaskCreationOptions.RunContinuationsAsynchronously);
        try
        {
            await sock.EmitAsync(
                "medical_transcribe_audio",
                response =>
                {
                    try
                    {
                        ackTcs.TrySetResult(TryReadPayload(response, out var payload) ? payload : null);
                    }
                    catch (Exception ex)
                    {
                        ackTcs.TrySetException(ex);
                    }
                },
                Convert.ToBase64String(pcm)).ConfigureAwait(false);
            var finished = await Task.WhenAny(ackTcs.Task, Task.Delay(5000)).ConfigureAwait(false);
            if (finished != ackTcs.Task)
            {
                _postFail++;
                _lastHttpError = "socket audio ack timeout";
                if (_postFail <= 3)
                    OverlayDebugLog.Write($"socket audio ack timeout bytes={pcm.Length}");
                return;
            }
            var payload = await ackTcs.Task.ConfigureAwait(false);
            _postOk++;
            _bytesPosted += pcm.Length;
            if (payload is JsonElement element && element.ValueKind == JsonValueKind.Object)
                HandleEvent(element);
        }
        catch (Exception ex)
        {
            _postFail++;
            _lastHttpError = $"{ex.GetType().Name}: {ex.Message}";
            if (_postFail <= 5)
                OverlayDebugLog.Write($"socket audio fail {OverlayDebugLog.Preview(_lastHttpError, 240)}");
        }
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
}
