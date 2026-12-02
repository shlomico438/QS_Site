using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using QuickScribe.Overlay.Native;

namespace QuickScribe.Overlay.Services;

/// <summary>Persists Supabase tokens in Windows Credential Manager (DPAPI-backed).</summary>
internal static class TokenStore
{
    private sealed class StoredTokens
    {
        public string AccessToken { get; set; } = "";
        public string? RefreshToken { get; set; }
    }

    public static void Save(string accessToken, string? refreshToken = null, string? email = null)
    {
        var payload = JsonSerializer.Serialize(new StoredTokens
        {
            AccessToken = accessToken ?? "",
            RefreshToken = refreshToken,
        });
        WriteBlob(payload, email);
    }

    public static bool TryLoad(out string accessToken, out string? refreshToken, out string? email)
    {
        accessToken = "";
        refreshToken = null;
        email = null;
        if (!TryReadBlob(out var raw, out email) || string.IsNullOrWhiteSpace(raw))
            return false;

        // Legacy: plain access token string.
        if (!raw.TrimStart().StartsWith('{'))
        {
            accessToken = raw;
            return true;
        }

        try
        {
            var parsed = JsonSerializer.Deserialize<StoredTokens>(raw);
            accessToken = parsed?.AccessToken ?? "";
            refreshToken = parsed?.RefreshToken;
            return !string.IsNullOrWhiteSpace(accessToken);
        }
        catch
        {
            accessToken = raw;
            return true;
        }
    }

    // Back-compat helper used by older call sites.
    public static bool TryLoad(out string accessToken, out string? email)
        => TryLoad(out accessToken, out _, out email);

    public static void Clear()
    {
        Win32.CredDelete(AppConfig.CredentialTarget, Win32.CredentialType.Generic, 0);
    }

    private static void WriteBlob(string payload, string? email)
    {
        var blob = Encoding.UTF8.GetBytes(payload ?? "");
        var handle = Marshal.AllocHGlobal(blob.Length);
        try
        {
            Marshal.Copy(blob, 0, handle, blob.Length);
            var cred = new Win32.NativeCredential
            {
                Type = Win32.CredentialType.Generic,
                TargetName = AppConfig.CredentialTarget,
                UserName = string.IsNullOrWhiteSpace(email) ? "quickscribe" : email.Trim(),
                CredentialBlob = handle,
                CredentialBlobSize = (uint)blob.Length,
                Persist = Win32.CredentialPersist.LocalMachine,
            };
            if (!Win32.CredWrite(ref cred, 0))
                throw new InvalidOperationException($"CredWrite failed: {Marshal.GetLastWin32Error()}");
        }
        finally
        {
            Marshal.FreeHGlobal(handle);
        }
    }

    private static bool TryReadBlob(out string payload, out string? email)
    {
        payload = "";
        email = null;
        if (!Win32.CredRead(AppConfig.CredentialTarget, Win32.CredentialType.Generic, 0, out var ptr) || ptr == nint.Zero)
            return false;

        try
        {
            var cred = Marshal.PtrToStructure<Win32.NativeCredential>(ptr);
            email = cred.UserName;
            if (cred.CredentialBlob == nint.Zero || cred.CredentialBlobSize == 0)
                return false;
            var bytes = new byte[cred.CredentialBlobSize];
            Marshal.Copy(cred.CredentialBlob, bytes, 0, bytes.Length);
            payload = Encoding.UTF8.GetString(bytes);
            return !string.IsNullOrWhiteSpace(payload);
        }
        finally
        {
            Win32.CredFree(ptr);
        }
    }
}
