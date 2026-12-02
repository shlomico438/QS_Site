namespace QuickScribe.Typing;

public enum LayoutSwitchChord
{
    /// <summary>Alt+Shift (default in the AHK prototype).</summary>
    AltShift = 0,

    /// <summary>Ctrl+Shift (some Windows / clinic setups).</summary>
    CtrlShift = 1,
}

public sealed class TypePlanOptions
{
    /// <summary>Assumed layout of the focused remote field before typing starts.</summary>
    public KeyboardLayoutKind FieldsStartIn { get; init; } = KeyboardLayoutKind.Hebrew;

    /// <summary>How to toggle HE/EN. Do not use layout detection under Citrix.</summary>
    public LayoutSwitchChord SwitchChord { get; init; } = LayoutSwitchChord.AltShift;

    /// <summary>Delay after each layout switch so Citrix can catch up.</summary>
    public int SwitchDelayMs { get; init; } = 200;

    /// <summary>
    /// When true (default), Hebrew letters are emitted as Unicode — layout-agnostic
    /// for local Notepad. Set false for Citrix, where Unicode becomes '?' and
    /// scancodes + layout switching are required instead.
    /// </summary>
    public bool UseUnicodeForHebrew { get; init; } = true;

    /// <summary>If true, newlines become Enter; otherwise Space (safe for single-line fields).</summary>
    public bool UseEnterForNewlines { get; init; }

    /// <summary>Pause every N characters (0 disables).</summary>
    public int ChunkSize { get; init; } = 40;

    /// <summary>Pause duration between chunks.</summary>
    public int ChunkPauseMs { get; init; } = 30;

    /// <summary>Delay before the first key (lets the mouse button release).</summary>
    public int StartDelayMs { get; init; } = 150;
}
