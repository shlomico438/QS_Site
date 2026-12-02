using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Interop;
using System.Windows.Media;
using QuickScribe.Overlay.Native;

namespace QuickScribe.Overlay;

/// <summary>
/// Overlay that can avoid activating (stealing focus from Citrix) when clicking
/// type buttons, while still allowing TextBox/settings editing when needed.
/// </summary>
public class NonActivatingWindow : Window
{
    private bool _protectFocus = true;
    private HwndSource? _source;

    public NonActivatingWindow()
    {
        ShowActivated = false;
        Topmost = true;
        WindowStyle = WindowStyle.None;
        AllowsTransparency = true;
        ResizeMode = ResizeMode.CanResizeWithGrip;
        Background = Brushes.Transparent;
    }

    /// <summary>
    /// When true, clicks do not activate the window (EMR keeps focus).
    /// Turn off temporarily so settings / login fields can receive keyboard input.
    /// </summary>
    public bool ProtectFocus
    {
        get => _protectFocus;
        set
        {
            if (_protectFocus == value)
                return;
            _protectFocus = value;
            ApplyExStyle();
            if (!_protectFocus)
                Activate();
        }
    }

    protected override void OnSourceInitialized(EventArgs e)
    {
        base.OnSourceInitialized(e);
        _source = PresentationSource.FromVisual(this) as HwndSource;
        _source?.AddHook(WndProc);
        ApplyExStyle();
    }

    private void ApplyExStyle()
    {
        var hwnd = new WindowInteropHelper(this).Handle;
        if (hwnd == nint.Zero)
            return;

        var ex = Win32.GetWindowLongPtr(hwnd, Win32.GwlExstyle);
        // Always keep topmost + toolwindow chrome.
        ex |= Win32.WsExToolwindow | Win32.WsExTopmost;
        if (_protectFocus)
            ex |= Win32.WsExNoactivate;
        else
            ex = (nint)((long)ex & ~Win32.WsExNoactivate);

        _ = Win32.SetWindowLongPtr(hwnd, Win32.GwlExstyle, ex);
    }

    private nint WndProc(nint hwnd, int msg, nint wParam, nint lParam, ref bool handled)
    {
        if (_protectFocus && msg == Win32.WmMouseactivate)
        {
            handled = true;
            return Win32.MaNoactivate;
        }
        return 0;
    }

    /// <summary>True if the click landed on a control that needs interaction / focus.</summary>
    public static bool IsInteractiveSource(object? source)
    {
        if (source is not DependencyObject dep)
            return false;

        while (dep is not null)
        {
            if (dep is TextBox or PasswordBox or RichTextBox)
                return true;
            if (dep is ButtonBase) // Button, ToggleButton, CheckBox, RadioButton, RepeatButton
                return true;
            if (dep is ComboBox or Slider or Expander or ScrollBar)
                return true;
            dep = VisualTreeHelper.GetParent(dep);
        }
        return false;
    }
}
