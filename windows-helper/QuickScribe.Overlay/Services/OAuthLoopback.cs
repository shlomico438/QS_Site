using System.Diagnostics;
using System.Net;
using System.Security.Cryptography;
using System.Text;

namespace QuickScribe.Overlay.Services;

/// <summary>PKCE + localhost HttpListener for Supabase Google OAuth.</summary>
internal static class OAuthLoopback
{
    public static (string Verifier, string Challenge) CreatePkce()
    {
        var bytes = RandomNumberGenerator.GetBytes(32);
        var verifier = Base64Url(bytes);
        var challenge = Base64Url(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
        return (verifier, challenge);
    }

    public static async Task<string> WaitForAuthorizationCodeAsync(
        string authorizeUrl,
        string redirectUri,
        CancellationToken ct)
    {
        if (!HttpListener.IsSupported)
            throw new InvalidOperationException("HttpListener not supported on this OS");

        var listenRoot = $"http://127.0.0.1:{AppConfig.OAuthLoopbackPort}/";

        using var listener = new HttpListener();
        listener.Prefixes.Add(listenRoot);
        try
        {
            listener.Start();
        }
        catch (HttpListenerException ex)
        {
            throw new InvalidOperationException(
                $"לא ניתן לפתוח פורט מקומי {AppConfig.OAuthLoopbackPort} לקבלת התחברות Google: {ex.Message}",
                ex);
        }

        OpenBrowser(authorizeUrl);

        while (true)
        {
            ct.ThrowIfCancellationRequested();
            var getContext = listener.GetContextAsync();
            var completed = await Task.WhenAny(getContext, Task.Delay(Timeout.Infinite, ct)).ConfigureAwait(false);
            if (completed != getContext)
            {
                ct.ThrowIfCancellationRequested();
                continue;
            }

            var context = await getContext.ConfigureAwait(false);
            var req = context.Request;
            var path = req.Url?.AbsolutePath?.TrimEnd('/') ?? "";
            if (!path.Equals("/oauth/callback", StringComparison.OrdinalIgnoreCase))
            {
                WriteHtml(context.Response, 404, "<p>Not found</p>");
                continue;
            }

            var query = ParseQuery(req.Url?.Query);
            query.TryGetValue("error", out var error);
            query.TryGetValue("error_description", out var errorDesc);
            query.TryGetValue("code", out var code);

            if (!string.IsNullOrWhiteSpace(error))
            {
                WriteHtml(context.Response, 400,
                    $"<h2>Login failed</h2><p>{WebUtility.HtmlEncode(errorDesc ?? error)}</p><p>You can close this tab.</p>");
                throw new InvalidOperationException(errorDesc ?? error);
            }

            if (string.IsNullOrWhiteSpace(code))
            {
                WriteHtml(context.Response, 400, "<h2>Missing code</h2><p>You can close this tab.</p>");
                throw new InvalidOperationException("oauth_missing_code");
            }

            WriteHtml(context.Response, 200,
                "<h2>QuickScribe</h2><p>התחברות הצליחה. אפשר לסגור את החלון ולחזור לעוזר.</p>");
            return code;
        }
    }

    private static Dictionary<string, string> ParseQuery(string? query)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (string.IsNullOrEmpty(query))
            return result;
        var q = query.StartsWith('?') ? query[1..] : query;
        foreach (var part in q.Split('&', StringSplitOptions.RemoveEmptyEntries))
        {
            var eq = part.IndexOf('=');
            if (eq < 0)
            {
                result[Uri.UnescapeDataString(part)] = "";
                continue;
            }
            var key = Uri.UnescapeDataString(part[..eq]);
            var val = Uri.UnescapeDataString(part[(eq + 1)..].Replace('+', ' '));
            result[key] = val;
        }
        return result;
    }

    private static void OpenBrowser(string url)
    {
        Process.Start(new ProcessStartInfo
        {
            FileName = url,
            UseShellExecute = true,
        });
    }

    private static void WriteHtml(HttpListenerResponse response, int status, string body)
    {
        var html = "<!doctype html><html><head><meta charset=\"utf-8\"><title>QuickScribe</title></head><body style=\"font-family:Segoe UI,sans-serif;padding:2rem\">"
            + body + "</body></html>";
        var bytes = Encoding.UTF8.GetBytes(html);
        response.StatusCode = status;
        response.ContentType = "text/html; charset=utf-8";
        response.ContentLength64 = bytes.Length;
        response.OutputStream.Write(bytes, 0, bytes.Length);
        response.OutputStream.Close();
    }

    private static string Base64Url(byte[] data)
        => Convert.ToBase64String(data).TrimEnd('=').Replace('+', '-').Replace('/', '_');
}
