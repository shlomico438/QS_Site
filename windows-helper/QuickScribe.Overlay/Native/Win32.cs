using System.Runtime.InteropServices;

namespace QuickScribe.Overlay.Native;

internal static class Win32
{
    public const int GwlExstyle = -20;
    public const int WsExNoactivate = 0x08000000;
    public const int WsExToolwindow = 0x00000080;
    public const int WsExTopmost = 0x00000008;
    public const int WmMouseactivate = 0x0021;
    public const int MaNoactivate = 3;
    public const int MaNoactivateandeat = 4;

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW", SetLastError = true)]
    private static extern nint GetWindowLongPtr64(nint hWnd, int nIndex);

    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW", SetLastError = true)]
    private static extern nint SetWindowLongPtr64(nint hWnd, int nIndex, nint dwNewLong);

    [DllImport("user32.dll", EntryPoint = "GetWindowLongW", SetLastError = true)]
    private static extern int GetWindowLong32(nint hWnd, int nIndex);

    [DllImport("user32.dll", EntryPoint = "SetWindowLongW", SetLastError = true)]
    private static extern int SetWindowLong32(nint hWnd, int nIndex, int dwNewLong);

    [DllImport("user32.dll")]
    public static extern short GetAsyncKeyState(int vKey);

    [DllImport("user32.dll")]
    public static extern nint GetForegroundWindow();

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(nint hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsWindow(nint hWnd);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(nint hWnd, out uint processId);

    [DllImport("kernel32.dll")]
    public static extern uint GetCurrentThreadId();

    [DllImport("user32.dll")]
    public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool attach);

    [DllImport("user32.dll")]
    public static extern nint SetFocus(nint hWnd);

    [DllImport("user32.dll")]
    public static extern bool GetGUIThreadInfo(uint idThread, ref GuiThreadInfo info);

    [DllImport("user32.dll", EntryPoint = "SendMessageW")]
    public static extern nint SendMessage(nint hWnd, int msg, ref int wParam, ref int lParam);

    public const int EmGetSel = 0x00B0;

    /// <summary>
    /// Put the keyboard in the note the doctor was editing.
    /// Returns whether that editor already has a marked stretch.
    /// </summary>
    public static bool FocusEditor(nint hwnd, out bool hasSelection)
    {
        hasSelection = false;
        if (hwnd == nint.Zero || !IsWindow(hwnd))
            return false;

        SetForegroundWindow(hwnd);
        var thread = GetWindowThreadProcessId(hwnd, out _);
        var current = GetCurrentThreadId();
        var attached = thread != 0 && thread != current && AttachThreadInput(current, thread, true);
        try
        {
            var info = new GuiThreadInfo { cbSize = Marshal.SizeOf<GuiThreadInfo>() };
            var focus = hwnd;
            if (GetGUIThreadInfo(thread, ref info) && info.hwndFocus != nint.Zero)
                focus = info.hwndFocus;
            SetFocus(focus);
            var start = 0;
            var end = 0;
            SendMessage(focus, EmGetSel, ref start, ref end);
            hasSelection = end > start;
            return true;
        }
        finally
        {
            if (attached)
                AttachThreadInput(current, thread, false);
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct GuiThreadInfo
    {
        public int cbSize;
        public int flags;
        public nint hwndActive;
        public nint hwndFocus;
        public nint hwndCapture;
        public nint hwndMenuOwner;
        public nint hwndMoveSize;
        public nint hwndCaret;
        public Rect rcCaret;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Rect
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern bool CredWrite(ref NativeCredential credential, uint flags);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern bool CredRead(string target, CredentialType type, int reservedFlag, out nint credentialPtr);

    [DllImport("advapi32.dll", SetLastError = true)]
    public static extern void CredFree(nint buffer);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern bool CredDelete(string target, CredentialType type, int flags);

    public static nint GetWindowLongPtr(nint hWnd, int nIndex)
        => IntPtr.Size == 8 ? GetWindowLongPtr64(hWnd, nIndex) : GetWindowLong32(hWnd, nIndex);

    public static nint SetWindowLongPtr(nint hWnd, int nIndex, nint dwNewLong)
        => IntPtr.Size == 8
            ? SetWindowLongPtr64(hWnd, nIndex, dwNewLong)
            : SetWindowLong32(hWnd, nIndex, (int)dwNewLong);

    public enum CredentialType
    {
        Generic = 1,
    }

    public enum CredentialPersist
    {
        LocalMachine = 2,
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct NativeCredential
    {
        public uint Flags;
        public CredentialType Type;
        public string TargetName;
        public string? Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
        public uint CredentialBlobSize;
        public nint CredentialBlob;
        public CredentialPersist Persist;
        public uint AttributeCount;
        public nint Attributes;
        public string? TargetAlias;
        public string? UserName;
    }
}
