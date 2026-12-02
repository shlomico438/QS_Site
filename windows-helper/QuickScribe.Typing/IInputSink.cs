namespace QuickScribe.Typing;

/// <summary>Executes physical input. Implementations may be fake (tests) or Win32 SendInput.</summary>
public interface IInputSink
{
    /// <summary>Force OS input locale (local windows). No-op in recording tests.</summary>
    void ActivateOsLayout(KeyboardLayoutKind layout);

    /// <summary>Alt+Shift / Ctrl+Shift toggle for Citrix remote layout.</summary>
    void SwitchLayout(LayoutSwitchChord chord);

    void SendScanCode(ushort scanCode);

    void SendUnicodeChar(char ch);

    /// <summary>
    /// Local layout-agnostic path: post WM_CHAR to the focused window.
    /// Prefer this for Notepad tests; Citrix needs scancodes/SendInput instead.
    /// </summary>
    void SendWmChar(char ch);

    void SendVirtualKey(ushort virtualKey);

    void Sleep(int milliseconds);
}
