using System.Runtime.InteropServices;

namespace QuickScribe.Typing;

/// <summary>
/// Forces the foreground thread's input locale so scancodes map to the intended script.
/// Fixes local Notepad when the OS layout is English but the text is Hebrew.
/// Citrix remote layout still needs Alt+Shift (enable with harness --citrix).
/// </summary>
public static class OsKeyboardLayout
{
    private const uint KlfActivate = 0x00000001;
    private const uint KlfSetForProcess = 0x00000100;

    private static IntPtr _hebrew;
    private static IntPtr _english;

    public static void Activate(KeyboardLayoutKind layout)
    {
        var hkl = layout == KeyboardLayoutKind.Hebrew ? HebrewHandle() : EnglishHandle();
        if (hkl == IntPtr.Zero)
            return;

        var hwnd = GetForegroundWindow();
        uint targetThread = 0;
        if (hwnd != IntPtr.Zero)
            targetThread = GetWindowThreadProcessId(hwnd, out _);

        var currentThread = GetCurrentThreadId();
        var attached = false;
        if (targetThread != 0 && targetThread != currentThread)
            attached = AttachThreadInput(currentThread, targetThread, true);

        try
        {
            ActivateKeyboardLayout(hkl, KlfActivate);
        }
        finally
        {
            if (attached)
                AttachThreadInput(currentThread, targetThread, false);
        }
    }

    private static IntPtr HebrewHandle()
    {
        if (_hebrew == IntPtr.Zero)
            _hebrew = LoadKeyboardLayout("0000040D", KlfActivate | KlfSetForProcess);
        return _hebrew;
    }

    private static IntPtr EnglishHandle()
    {
        if (_english == IntPtr.Zero)
            _english = LoadKeyboardLayout("00000409", KlfActivate | KlfSetForProcess);
        return _english;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr LoadKeyboardLayout(string pwszKLID, uint flags);

    [DllImport("user32.dll")]
    private static extern IntPtr ActivateKeyboardLayout(IntPtr hkl, uint flags);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll")]
    private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
}
