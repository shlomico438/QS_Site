namespace QuickScribe.Typing;

/// <summary>
/// Standard Hebrew keyboard: Unicode letter → hardware scancode.
/// Ported from qs_typer.ahk HE map (including final forms ם ן ץ ף ך).
/// </summary>
public static class HebrewLayoutMap
{
    // AHK sc0XX values are hex scancodes (e.g. sc012 => 0x12).
    private static readonly Dictionary<char, ushort> LetterToScan = new()
    {
        ['\u05E7'] = 0x12, // ק
        ['\u05E8'] = 0x13, // ר
        ['\u05D0'] = 0x14, // א
        ['\u05D8'] = 0x15, // ט
        ['\u05D5'] = 0x16, // ו
        ['\u05DF'] = 0x17, // ן
        ['\u05DD'] = 0x18, // ם
        ['\u05E4'] = 0x19, // פ
        ['\u05E9'] = 0x1E, // ש
        ['\u05D3'] = 0x1F, // ד
        ['\u05D2'] = 0x20, // ג
        ['\u05DB'] = 0x21, // כ
        ['\u05E2'] = 0x22, // ע
        ['\u05D9'] = 0x23, // י
        ['\u05D7'] = 0x24, // ח
        ['\u05DC'] = 0x25, // ל
        ['\u05DA'] = 0x26, // ך
        ['\u05E3'] = 0x27, // ף
        ['\u05D6'] = 0x2C, // ז
        ['\u05E1'] = 0x2D, // ס
        ['\u05D1'] = 0x2E, // ב
        ['\u05D4'] = 0x2F, // ה
        ['\u05E0'] = 0x30, // נ
        ['\u05DE'] = 0x31, // מ
        ['\u05E6'] = 0x32, // צ
        ['\u05EA'] = 0x33, // ת
        ['\u05E5'] = 0x34, // ץ
    };

    /// <summary>Spacebar (set-1 scancode). Citrix drops VK_SPACE often enough to glue words.</summary>
    public const ushort SpaceScan = 0x39;

    /// <summary>Period / full stop while Hebrew layout is active (AHK sc035).</summary>
    public const ushort HebrewPeriodScan = 0x35;

    /// <summary>Comma while Hebrew layout is active (AHK sc028).</summary>
    public const ushort HebrewCommaScan = 0x28;

    public static bool TryGetLetterScan(char ch, out ushort scanCode) =>
        LetterToScan.TryGetValue(ch, out scanCode);

    public static bool IsHebrewLetter(char ch) => LetterToScan.ContainsKey(ch);
}
