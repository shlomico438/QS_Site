namespace QuickScribe.Typing;

public enum TypeActionKind
{
    EnsureLayout,
    ScanCode,
    UnicodeChar,
    VirtualKey,
    Pause,
}

/// <summary>One step in a typing plan. Pure data — no Win32.</summary>
public readonly record struct TypeAction(TypeActionKind Kind, ushort Code = 0, char Character = '\0', int Milliseconds = 0)
{
    public static TypeAction EnsureLayout(KeyboardLayoutKind layout) =>
        new(TypeActionKind.EnsureLayout, Code: (ushort)layout);

    public static TypeAction Scan(ushort scanCode) =>
        new(TypeActionKind.ScanCode, Code: scanCode);

    public static TypeAction Unicode(char ch) =>
        new(TypeActionKind.UnicodeChar, Character: ch);

    public static TypeAction VirtualKey(ushort vk) =>
        new(TypeActionKind.VirtualKey, Code: vk);

    public static TypeAction Pause(int milliseconds) =>
        new(TypeActionKind.Pause, Milliseconds: milliseconds);

    public KeyboardLayoutKind AsLayout() => (KeyboardLayoutKind)Code;
}
