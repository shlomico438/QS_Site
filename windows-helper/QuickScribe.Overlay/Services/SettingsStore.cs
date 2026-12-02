using System.IO;
using System.Text.Json;

namespace QuickScribe.Overlay.Services;

internal sealed class OverlaySettings
{
    public string ApiBase { get; set; } = AppConfig.DefaultApiBase;
    /// <summary>AWS Transcribe language, e.g. he-IL or en-US.</summary>
    public string LanguageCode { get; set; } = "he-IL";
    /// <summary>Scancode + layout-toggle typing for Clicks via Citrix. Off = Unicode (Notepad).</summary>
    public bool CitrixMode { get; set; } = true;
    public bool FieldsStartHebrew { get; set; } = true;
    public bool UseCtrlShift { get; set; }
    public bool UseEnterForNewlines { get; set; }
    /// <summary>Countdown before typing into the focused Citrix field after stop.</summary>
    public int TypeCountdownMs { get; set; } = 800;
    public bool AutoTypeAfterStop { get; set; } = true;
    public bool Expanded { get; set; }
    /// <summary>Last place the user dragged the window. Null until they move it.</summary>
    public double? WindowLeft { get; set; }
    public double? WindowTop { get; set; }

    public static string NormalizeLanguage(string? code)
    {
        var raw = (code ?? "").Trim();
        if (raw.Equals("en-US", StringComparison.OrdinalIgnoreCase)
            || raw.Equals("en", StringComparison.OrdinalIgnoreCase))
            return "en-US";
        return "he-IL";
    }
}

internal static class SettingsStore
{
    private static readonly JsonSerializerOptions JsonOptions = new() { WriteIndented = true };

    private static string Path =>
        System.IO.Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "QuickScribe",
            "overlay-settings.json");

    public static OverlaySettings Load()
    {
        try
        {
            if (!File.Exists(Path))
                return new OverlaySettings();
            var json = File.ReadAllText(Path);
            return JsonSerializer.Deserialize<OverlaySettings>(json) ?? new OverlaySettings();
        }
        catch
        {
            return new OverlaySettings();
        }
    }

    public static void Save(OverlaySettings settings)
    {
        var dir = System.IO.Path.GetDirectoryName(Path);
        if (!string.IsNullOrEmpty(dir))
            Directory.CreateDirectory(dir);
        File.WriteAllText(Path, JsonSerializer.Serialize(settings, JsonOptions));
    }
}
