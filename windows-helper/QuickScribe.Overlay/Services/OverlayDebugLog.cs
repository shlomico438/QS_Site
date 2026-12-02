using System.IO;
using System.Text;

namespace QuickScribe.Overlay.Services;

/// <summary>
/// Debug-only trace. Release builds do not create overlay-debug.log.
/// </summary>
internal static class OverlayDebugLog
{
#if DEBUG
    private static readonly object Gate = new();
    private const int MaxBytes = 1_500_000;
#endif

    public static string FilePath { get; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "QuickScribe",
        "overlay-debug.log");

    public static void Write(string message)
    {
#if DEBUG
        try
        {
            var line = $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} {message}{Environment.NewLine}";
            lock (Gate)
            {
                var dir = Path.GetDirectoryName(FilePath);
                if (!string.IsNullOrEmpty(dir))
                    Directory.CreateDirectory(dir);
                if (File.Exists(FilePath) && new FileInfo(FilePath).Length > MaxBytes)
                    File.WriteAllText(FilePath, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} log rotated{Environment.NewLine}");
                File.AppendAllText(FilePath, line, Encoding.UTF8);
            }
        }
        catch
        {
            // Debug logging must not break recording.
        }
#else
        _ = message;
#endif
    }

    public static string Preview(string? text, int max = 180)
    {
        var value = (text ?? "").Replace("\r", " ").Replace("\n", " ");
        if (value.Length <= max)
            return value;
        return value[..max] + "…";
    }
}
