using System.Runtime.InteropServices;
using System.Text;

namespace QuickScribe.Typing;

public sealed record InstalledKeyboardLayout(ushort LanguageId, string Name);

/// <summary>Detects installed layouts and warns if standard Hebrew (0x040D) is missing.</summary>
public static class KeyboardLayoutProbe
{
    public const ushort HebrewLanguageId = 0x040D;

    public static IReadOnlyList<InstalledKeyboardLayout> ListInstalled()
    {
        var count = GetKeyboardLayoutList(0, null);
        if (count <= 0)
            return [];

        var handles = new IntPtr[count];
        var written = GetKeyboardLayoutList(count, handles);
        var list = new List<InstalledKeyboardLayout>(written);
        for (var i = 0; i < written; i++)
        {
            var langId = (ushort)((ulong)handles[i].ToInt64() & 0xFFFF);
            list.Add(new InstalledKeyboardLayout(langId, LanguageDisplayName(langId)));
        }

        return list;
    }

    public static bool HasStandardHebrew(IEnumerable<InstalledKeyboardLayout>? layouts = null)
    {
        layouts ??= ListInstalled();
        return layouts.Any(l => l.LanguageId == HebrewLanguageId);
    }

    public static string? MissingHebrewWarning(IEnumerable<InstalledKeyboardLayout>? layouts = null)
    {
        if (HasStandardHebrew(layouts))
            return null;
        return "Standard Hebrew keyboard (0x040D) is not installed. "
            + "Typing Hebrew via scancodes will produce garbage. "
            + "Add Hebrew under Windows Settings → Time & language → Language.";
    }

    private static string LanguageDisplayName(ushort langId)
    {
        var sb = new StringBuilder(256);
        var n = GetLocaleInfoW(langId, 0x00000002 /* LOCALE_SLANGUAGE */, sb, sb.Capacity);
        return n > 0 ? sb.ToString() : $"0x{langId:X4}";
    }

    [DllImport("user32.dll")]
    private static extern int GetKeyboardLayoutList(int nBuff, [Out] IntPtr[]? lpList);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetLocaleInfoW(uint locale, uint lcType, StringBuilder lpLCData, int cchData);
}
