using System.Reflection;

namespace QuickScribe.Overlay;

internal static class AppConfig
{
    /// <summary>QuickScribe.Overlay.csproj Version, stamped into AssemblyInformationalVersion at build.</summary>
    public static string AppVersion { get; } = ReadInformationalVersion();

    private static string ReadInformationalVersion()
    {
        var info = typeof(AppConfig).Assembly
            .GetCustomAttribute<AssemblyInformationalVersionAttribute>()
            ?.InformationalVersion;
        if (string.IsNullOrWhiteSpace(info))
            return "0.0.0";
        var plus = info.IndexOf('+');
        return (plus >= 0 ? info[..plus] : info).Trim();
    }

    public const string DefaultApiBase = "https://www.getquickscribe.com/medical";
    /// <summary>Permanent installer link. The site redirects it to the newest setup file in R2.</summary>
    public const string HelperDownloadUrl = "https://www.getquickscribe.com/download/medical-helper";
    public const string HelperVersionUrl = "https://www.getquickscribe.com/download/medical-helper/version";
    public const string SupabaseUrl = "https://vojesnnvehecenjymrko.supabase.co";
    // Same publishable/anon key as the website / Chrome extension (not a secret service role).
    public const string SupabaseAnonKey = "sb_publishable_BhoKDe-_iL04tOVYCbbX0w_3TjKWaGG";
    public const string CredentialTarget = "QuickScribeMedicalHelper";
    /// <summary>
    /// Loopback redirect for Google OAuth. Must be allowlisted in Supabase Auth → Redirect URLs:
    /// http://127.0.0.1:17864/oauth/callback
    /// </summary>
    public const int OAuthLoopbackPort = 17864;
    public static string OAuthRedirectUri => $"http://127.0.0.1:{OAuthLoopbackPort}/oauth/callback";
}
