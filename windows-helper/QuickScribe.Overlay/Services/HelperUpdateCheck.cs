using System.Net.Http;
using System.Text.Json;

namespace QuickScribe.Overlay.Services;

/// <summary>
/// Asks the site which setup file is newest in R2. The installed helper only notices
/// updates once this check is in the build the clinic is running.
/// </summary>
internal static class HelperUpdateCheck
{
    private static readonly HttpClient Http = new()
    {
        Timeout = TimeSpan.FromSeconds(8),
    };

    public static async Task<string?> NewerVersionAsync(CancellationToken ct)
    {
        using var response = await Http.GetAsync(AppConfig.HelperVersionUrl, ct).ConfigureAwait(false);
        if (!response.IsSuccessStatusCode)
            return null;
        var body = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        using var doc = JsonDocument.Parse(body);
        var remoteText = doc.RootElement.TryGetProperty("version", out var versionEl)
            ? versionEl.GetString()
            : null;
        if (!Version.TryParse(remoteText, out var remote))
            return null;
        if (!Version.TryParse(AppConfig.AppVersion, out var local))
            return null;
        return remote > local ? remote.ToString() : null;
    }
}
