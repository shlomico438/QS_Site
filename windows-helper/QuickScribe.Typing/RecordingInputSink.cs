namespace QuickScribe.Typing;

/// <summary>Test double that records sink calls without touching the OS.</summary>
public sealed class RecordingInputSink : IInputSink
{
    public List<string> Events { get; } = [];

    public KeyboardLayoutKind SimulatedLayout { get; set; } = KeyboardLayoutKind.English;

    public void ActivateOsLayout(KeyboardLayoutKind layout)
    {
        Events.Add($"activate:{layout}");
        SimulatedLayout = layout;
    }

    public void SwitchLayout(LayoutSwitchChord chord)
    {
        Events.Add($"switch:{chord}");
        SimulatedLayout = SimulatedLayout == KeyboardLayoutKind.Hebrew
            ? KeyboardLayoutKind.English
            : KeyboardLayoutKind.Hebrew;
    }

    public void SendScanCode(ushort scanCode)
    {
        // Mirror SendInputSink: Hebrew scancodes require Hebrew layout.
        ActivateOsLayout(KeyboardLayoutKind.Hebrew);
        Events.Add($"scan:0x{scanCode:X2}");
    }

    public void SendUnicodeChar(char ch) => Events.Add($"unicode:{ch}");

    public void SendWmChar(char ch) => Events.Add($"wmchar:{ch}");

    public void SendVirtualKey(ushort virtualKey) => Events.Add($"vk:0x{virtualKey:X2}");

    public void Sleep(int milliseconds) => Events.Add($"sleep:{milliseconds}");
}
