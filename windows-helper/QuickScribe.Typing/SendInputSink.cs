using System.Runtime.InteropServices;
using System.Text;

namespace QuickScribe.Typing;

/// <summary>Win32 SendInput adapter for Citrix key passthrough and local Notepad tests.</summary>
public sealed class SendInputSink : IInputSink
{
    private const int InputKeyboard = 1;
    private const uint KeyeventfExtendedkey = 0x0001;
    private const uint KeyeventfKeyup = 0x0002;
    private const uint KeyeventfUnicode = 0x0004;
    private const uint KeyeventfScancode = 0x0008;
    private const uint WmChar = 0x0102;

    private const ushort VkShift = 0x10;
    private const ushort VkControl = 0x11;
    private const ushort VkMenu = 0x12; // Alt

    private static readonly int InputSize = Marshal.SizeOf<INPUT>();

    private KeyboardLayoutKind? _osLayout;

    public void ActivateOsLayout(KeyboardLayoutKind layout)
    {
        if (_osLayout == layout)
            return;
        OsKeyboardLayout.Activate(layout);
        _osLayout = layout;
        Thread.Sleep(30);
    }

    public void SwitchLayout(LayoutSwitchChord chord)
    {
        if (chord == LayoutSwitchChord.CtrlShift)
        {
            KeyDownVk(VkControl);
            KeyDownVk(VkShift);
            KeyUpVk(VkShift);
            KeyUpVk(VkControl);
        }
        else
        {
            KeyDownVk(VkMenu);
            KeyDownVk(VkShift);
            KeyUpVk(VkShift);
            KeyUpVk(VkMenu);
        }
        _osLayout = null;
    }

    public void SendScanCode(ushort scanCode)
    {
        // Space is layout-independent. Forcing Hebrew here switches away from English
        // mid-sentence and is the moment Citrix drops the following word gap.
        if (scanCode != HebrewLayoutMap.SpaceScan)
            ActivateOsLayout(KeyboardLayoutKind.Hebrew);
        Send(MakeScan(scanCode, keyUp: false), MakeScan(scanCode, keyUp: true));
    }

    public void SendUnicodeChar(char ch)
    {
        // Layout-agnostic path:
        // - Hebrew / non-ASCII / punctuation / digits → KEYEVENTF_UNICODE
        //   (VK '.' while the target field is Hebrew becomes ץ; VK ',' becomes ת)
        // - ASCII letters only → English OS layout + virtual key
        //   (Unicode Latin was producing stuck/'n' repeats on this machine)
        if (!IsAsciiLetter(ch))
        {
            Send(MakeUnicode(ch, keyUp: false), MakeUnicode(ch, keyUp: true));
            return;
        }

        ActivateOsLayout(KeyboardLayoutKind.English);
        var scanned = VkKeyScan(ch);
        if (scanned == -1)
        {
            Send(MakeUnicode(ch, keyUp: false), MakeUnicode(ch, keyUp: true));
            return;
        }

        var vk = (ushort)(scanned & 0xFF);
        var shift = (scanned & 0x100) != 0;
        if (shift)
            KeyDownVk(VkShift);
        try
        {
            KeyDownVk(vk);
            KeyUpVk(vk);
        }
        finally
        {
            if (shift)
                KeyUpVk(VkShift);
        }
    }

    private static bool IsAsciiLetter(char ch) =>
        (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z');

    public void SendWmChar(char ch)
    {
        var target = ResolveFocusedControl();
        if (target == IntPtr.Zero)
            throw new InvalidOperationException("No focused control for WM_CHAR.");
        SendMessage(target, WmChar, (IntPtr)ch, IntPtr.Zero);
    }

    /// <summary>Debug helper: hwnd + class of the control that would receive WM_CHAR.</summary>
    public static string DescribeFocusTarget()
    {
        var hwnd = ResolveFocusedControl();
        if (hwnd == IntPtr.Zero)
            return "(no focus target)";
        var sb = new StringBuilder(256);
        GetClassName(hwnd, sb, sb.Capacity);
        return $"0x{hwnd.ToInt64():X} class={sb}";
    }

    public void SendVirtualKey(ushort virtualKey)
    {
        Send(MakeVk(virtualKey, keyUp: false), MakeVk(virtualKey, keyUp: true));
    }

    /// <summary>Ctrl+A — selects all text in the focused field so the next type replaces it.</summary>
    public void SelectAll()
    {
        const ushort vkA = 0x41;
        KeyDownVk(VkControl);
        try
        {
            KeyDownVk(vkA);
            KeyUpVk(vkA);
        }
        finally
        {
            KeyUpVk(VkControl);
        }
    }

    /// <summary>Ctrl+C — copies the current selection.</summary>
    public void Copy()
    {
        const ushort vkC = 0x43;
        KeyDownVk(VkControl);
        try
        {
            KeyDownVk(vkC);
            KeyUpVk(vkC);
        }
        finally
        {
            KeyUpVk(VkControl);
        }
    }

    public void Sleep(int milliseconds)
    {
        if (milliseconds > 0)
            Thread.Sleep(milliseconds);
    }

    private static IntPtr ResolveFocusedControl()
    {
        var fg = GetForegroundWindow();
        if (fg == IntPtr.Zero)
            return IntPtr.Zero;

        var tid = GetWindowThreadProcessId(fg, out _);
        var info = new GUITHREADINFO { cbSize = Marshal.SizeOf<GUITHREADINFO>() };
        if (GetGUIThreadInfo(tid, ref info) && info.hwndFocus != IntPtr.Zero)
            return info.hwndFocus;

        var current = GetCurrentThreadId();
        var attached = tid != 0 && tid != current && AttachThreadInput(current, tid, true);
        try
        {
            var focus = GetFocus();
            return focus != IntPtr.Zero ? focus : fg;
        }
        finally
        {
            if (attached)
                AttachThreadInput(current, tid, false);
        }
    }

    private static void KeyDownVk(ushort vk) => Send(MakeVk(vk, keyUp: false));

    private static void KeyUpVk(ushort vk) => Send(MakeVk(vk, keyUp: true));

    private static INPUT MakeVk(ushort vk, bool keyUp)
    {
        return new INPUT
        {
            type = InputKeyboard,
            U = new InputUnion
            {
                ki = new KEYBDINPUT
                {
                    wVk = vk,
                    wScan = (ushort)MapVirtualKey(vk, 0),
                    dwFlags = keyUp ? KeyeventfKeyup : 0,
                    time = 0,
                    dwExtraInfo = UIntPtr.Zero,
                },
            },
        };
    }

    private static INPUT MakeScan(ushort scan, bool keyUp)
    {
        uint flags = KeyeventfScancode | (keyUp ? KeyeventfKeyup : 0);
        if ((scan & 0xFF00) != 0)
            flags |= KeyeventfExtendedkey;

        return new INPUT
        {
            type = InputKeyboard,
            U = new InputUnion
            {
                ki = new KEYBDINPUT
                {
                    wVk = 0,
                    wScan = (ushort)(scan & 0xFF),
                    dwFlags = flags,
                    time = 0,
                    dwExtraInfo = UIntPtr.Zero,
                },
            },
        };
    }

    private static INPUT MakeUnicode(char ch, bool keyUp)
    {
        return new INPUT
        {
            type = InputKeyboard,
            U = new InputUnion
            {
                ki = new KEYBDINPUT
                {
                    wVk = 0,
                    wScan = ch,
                    dwFlags = KeyeventfUnicode | (keyUp ? KeyeventfKeyup : 0),
                    time = 0,
                    dwExtraInfo = UIntPtr.Zero,
                },
            },
        };
    }

    private static void Send(params INPUT[] inputs)
    {
        var n = (uint)inputs.Length;
        var sent = SendInput(n, inputs, InputSize);
        if (sent != n)
        {
            throw new InvalidOperationException(
                $"SendInput sent {sent}/{n} events (GetLastError={Marshal.GetLastWin32Error()}, cbSize={InputSize}).");
        }
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll")]
    private static extern uint MapVirtualKey(uint uCode, uint uMapType);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern short VkKeyScan(char ch);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll")]
    private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);

    [DllImport("user32.dll")]
    private static extern IntPtr GetFocus();

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool GetGUIThreadInfo(uint idThread, ref GUITHREADINFO pgui);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr SendMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    [StructLayout(LayoutKind.Sequential)]
    private struct GUITHREADINFO
    {
        public int cbSize;
        public int flags;
        public IntPtr hwndActive;
        public IntPtr hwndFocus;
        public IntPtr hwndCapture;
        public IntPtr hwndMenuOwner;
        public IntPtr hwndMoveSize;
        public IntPtr hwndCaret;
        public RECT rcCaret;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct RECT
    {
        public int left, top, right, bottom;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct INPUT
    {
        public int type;
        public InputUnion U;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputUnion
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
        [FieldOffset(0)] public HARDWAREINPUT hi;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MOUSEINPUT
    {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public UIntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KEYBDINPUT
    {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public UIntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct HARDWAREINPUT
    {
        public uint uMsg;
        public ushort wParamL;
        public ushort wParamH;
    }
}
