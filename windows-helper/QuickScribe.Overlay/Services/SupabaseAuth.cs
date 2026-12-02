using System.Net.Http;
using System.Text;
using System.Text.Json;

namespace QuickScribe.Overlay.Services;

internal sealed class AuthSession
{
    public required string AccessToken { get; init; }
    public string? RefreshToken { get; init; }
    public string? Email { get; init; }
    public string? UserId { get; init; }
}

internal sealed class SupabaseAuth
{
    private static readonly HttpClient Http = CreateHttp();

    private static HttpClient CreateHttp()
    {
        var c = new HttpClient { Timeout = TimeSpan.FromSeconds(45) };
        c.DefaultRequestHeaders.Add("apikey", AppConfig.SupabaseAnonKey);
        return c;
    }

    public async Task<AuthSession> SignInAsync(string email, string password, CancellationToken ct = default)
    {
        var url = $"{AppConfig.SupabaseUrl.TrimEnd('/')}/auth/v1/token?grant_type=password";
        using var req = new HttpRequestMessage(HttpMethod.Post, url);
        req.Content = new StringContent(
            JsonSerializer.Serialize(new { email, password }),
            Encoding.UTF8,
            "application/json");

        using var res = await Http.SendAsync(req, ct).ConfigureAwait(false);
        var body = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
            throw new InvalidOperationException(FriendlyAuthError(res.StatusCode, body));

        return PersistFromTokenResponse(body, email);
    }

    /// <summary>
    /// Opens the system browser for Google OAuth (Supabase PKCE) and waits for the
    /// loopback redirect. Requires <see cref="AppConfig.OAuthRedirectUri"/> in Supabase Redirect URLs.
    /// </summary>
    public async Task<AuthSession> SignInWithGoogleAsync(CancellationToken ct = default)
    {
        var (verifier, challenge) = OAuthLoopback.CreatePkce();
        var redirect = AppConfig.OAuthRedirectUri;
        var authorize =
            $"{AppConfig.SupabaseUrl.TrimEnd('/')}/auth/v1/authorize"
            + $"?provider=google"
            + $"&redirect_to={Uri.EscapeDataString(redirect)}"
            + $"&code_challenge={Uri.EscapeDataString(challenge)}"
            + $"&code_challenge_method=s256";

        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(TimeSpan.FromMinutes(3));

        string code;
        try
        {
            code = await OAuthLoopback.WaitForAuthorizationCodeAsync(authorize, redirect, timeoutCts.Token)
                .ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new TimeoutException("התחברות Google בוטלה או פגה הזמן (3 דקות)");
        }

        var tokenUrl = $"{AppConfig.SupabaseUrl.TrimEnd('/')}/auth/v1/token?grant_type=pkce";
        using var req = new HttpRequestMessage(HttpMethod.Post, tokenUrl);
        req.Content = new StringContent(
            JsonSerializer.Serialize(new { auth_code = code, code_verifier = verifier }),
            Encoding.UTF8,
            "application/json");

        using var res = await Http.SendAsync(req, ct).ConfigureAwait(false);
        var body = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
        {
            // Older/newer Supabase builds disagree on auth_code vs code — retry once.
            using var req2 = new HttpRequestMessage(HttpMethod.Post, tokenUrl);
            req2.Content = new StringContent(
                JsonSerializer.Serialize(new { code, code_verifier = verifier }),
                Encoding.UTF8,
                "application/json");
            using var res2 = await Http.SendAsync(req2, ct).ConfigureAwait(false);
            body = await res2.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            if (!res2.IsSuccessStatusCode)
                throw new InvalidOperationException(FriendlyAuthError(res2.StatusCode, body));
        }

        return PersistFromTokenResponse(body, fallbackEmail: null);
    }

    public AuthSession? TryRestore()
    {
        if (!TokenStore.TryLoad(out var access, out var refresh, out var email))
            return null;
        return new AuthSession
        {
            AccessToken = access,
            RefreshToken = refresh,
            Email = email,
        };
    }

    /// <summary>Exchange refresh_token for a new access token (Supabase grant_type=refresh_token).</summary>
    public async Task<AuthSession> RefreshAsync(string refreshToken, string? email = null, CancellationToken ct = default)
    {
        refreshToken = (refreshToken ?? "").Trim();
        if (string.IsNullOrEmpty(refreshToken))
            throw new InvalidOperationException("missing_refresh_token");

        var url = $"{AppConfig.SupabaseUrl.TrimEnd('/')}/auth/v1/token?grant_type=refresh_token";
        using var req = new HttpRequestMessage(HttpMethod.Post, url);
        req.Content = new StringContent(
            JsonSerializer.Serialize(new { refresh_token = refreshToken }),
            Encoding.UTF8,
            "application/json");

        using var res = await Http.SendAsync(req, ct).ConfigureAwait(false);
        var body = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
            throw new InvalidOperationException(FriendlyAuthError(res.StatusCode, body));

        return PersistFromTokenResponse(body, email);
    }

    /// <summary>Restore stored tokens and refresh if a refresh_token is available.</summary>
    public async Task<AuthSession?> TryRestoreAndRefreshAsync(CancellationToken ct = default)
    {
        var session = TryRestore();
        if (session is null)
            return null;
        if (string.IsNullOrWhiteSpace(session.RefreshToken))
            return session;
        try
        {
            return await RefreshAsync(session.RefreshToken!, session.Email, ct).ConfigureAwait(false);
        }
        catch
        {
            // Keep the old access token; API calls may still work until it expires.
            return session;
        }
    }

    public void SignOut() => TokenStore.Clear();

    private static AuthSession PersistFromTokenResponse(string body, string? fallbackEmail)
    {
        using var doc = JsonDocument.Parse(body);
        var root = doc.RootElement;
        var access = root.GetProperty("access_token").GetString()
            ?? throw new InvalidOperationException("missing_access_token");
        var refresh = root.TryGetProperty("refresh_token", out var rt) ? rt.GetString() : null;
        string? userId = null;
        string? userEmail = fallbackEmail;
        if (root.TryGetProperty("user", out var user))
        {
            if (user.TryGetProperty("id", out var id))
                userId = id.GetString();
            if (user.TryGetProperty("email", out var em))
                userEmail = em.GetString() ?? fallbackEmail;
        }

        var session = new AuthSession
        {
            AccessToken = access,
            RefreshToken = refresh,
            Email = userEmail,
            UserId = userId,
        };
        TokenStore.Save(session.AccessToken, session.RefreshToken, session.Email);
        return session;
    }

    private static string FriendlyAuthError(System.Net.HttpStatusCode status, string body)
    {
        try
        {
            using var doc = JsonDocument.Parse(body);
            if (doc.RootElement.TryGetProperty("error_description", out var d))
                return d.GetString() ?? $"auth_{(int)status}";
            if (doc.RootElement.TryGetProperty("msg", out var m))
                return m.GetString() ?? $"auth_{(int)status}";
            if (doc.RootElement.TryGetProperty("error", out var e))
                return e.GetString() ?? $"auth_{(int)status}";
        }
        catch
        {
            // ignore
        }
        return $"auth_{(int)status}";
    }
}
