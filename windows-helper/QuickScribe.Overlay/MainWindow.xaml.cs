using System.Diagnostics;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using QuickScribe.Overlay.Native;
using QuickScribe.Overlay.Services;
using QuickScribe.Typing;

namespace QuickScribe.Overlay;

public partial class MainWindow : NonActivatingWindow
{
    private const double CollapsedWidth = 104;
    private const double CollapsedHeight = 220;
    private const double RemoteWidth = 340;
    private const double LoginWidth = 420;
    private const double LoginHeight = 480;
    private static readonly SolidColorBrush RecordRedBrush = CreateFrozenBrush(0xBE, 0x12, 0x3C);

    private static SolidColorBrush CreateFrozenBrush(byte r, byte g, byte b)
    {
        var brush = new SolidColorBrush(Color.FromRgb(r, g, b));
        brush.Freeze();
        return brush;
    }

    private readonly SupabaseAuth _auth = new();
    private readonly TypingService _typing = new();
    private readonly LiveFieldTyper _liveTyper;
    private OverlaySettings _settings = SettingsStore.Load();
    private AuthSession? _session;
    private MedicalApiClient? _api;
    private VisitSession? _visit;
    private string _lastTranscript = "";
    private string _fieldPrefix = "";
    private bool _expanded;
    private bool _busy;
    private bool _placedByUser;
    private int _liveResyncBusy;
    /// <summary>Last EMR/Notepad hwnd that should receive typed text.</summary>
    private nint _typeTargetHwnd;

    public MainWindow()
    {
        _liveTyper = new LiveFieldTyper(_typing);
        _liveTyper.ResyncNeeded += OnLiveResyncNeeded;
        InitializeComponent();
        Loaded += OnLoaded;
        PreviewMouseLeftButtonDown += OnPreviewMouseForFocus;
    }

    private void OnLiveResyncNeeded(string text)
    {
        if (string.IsNullOrEmpty(text) || _visit?.IsRecording != true || !_settings.AutoTypeAfterStop)
            return;
        if (Interlocked.CompareExchange(ref _liveResyncBusy, 1, 0) != 0)
            return;

        _ = Dispatcher.InvokeAsync(async () =>
        {
            try
            {
                if (_visit?.IsRecording != true || string.IsNullOrEmpty(text))
                    return;
                ReadSettingsFromUi();
                ProtectFocus = true;
                RememberTypeTarget();
                if (_typing.IsTyping)
                    _typing.Abort();
                await Task.Delay(60);
                var rewrite = _liveTyper.PlanTailRewrite(text);
                OverlayDebugLog.Write(
                    $"rewrite tail delete={rewrite.DeleteCount} typeChars={rewrite.TypeText.Length} keepPrior={_fieldPrefix.Length}");
                await _typing.RewriteTailAsync(rewrite.DeleteCount, rewrite.TypeText, _settings);
                _liveTyper.MarkTailRewritten(text, rewrite.SeparatorTyped);
            }
            catch
            {
                // Keep diverged — pause catch-up will still fix the field.
            }
            finally
            {
                Volatile.Write(ref _liveResyncBusy, 0);
            }
        });
    }

    private void OnPreviewMouseForFocus(object sender, MouseButtonEventArgs e)
    {
        if (e.OriginalSource is not DependencyObject dep)
            return;

        if (FindAncestor<System.Windows.Controls.TextBox>(dep) is not null
            || FindAncestor<System.Windows.Controls.PasswordBox>(dep) is not null
            || FindAncestor<System.Windows.Controls.CheckBox>(dep) is not null
            || FindAncestor<System.Windows.Controls.ComboBox>(dep) is not null)
        {
            ProtectFocus = false;
        }
    }

    private static T? FindAncestor<T>(DependencyObject? start) where T : DependencyObject
    {
        var dep = start;
        while (dep is not null)
        {
            if (dep is T match)
                return match;
            dep = System.Windows.Media.VisualTreeHelper.GetParent(dep);
        }
        return null;
    }

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        ApplySettingsToUi();
        RestoreSavedPosition();
        SetExpanded(_settings.Expanded, persist: false);
        SetStatus("בודק התחברות…");
        try
        {
            _session = await _auth.TryRestoreAndRefreshAsync();
        }
        catch
        {
            _session = _auth.TryRestore();
        }

        if (_session is not null)
            EnterMain();
        else
        {
            SetExpanded(true, persist: false);
            ShowLogin();
        }

        StartUpdateChecks();
    }

    private void StartUpdateChecks()
    {
        var timer = new DispatcherTimer { Interval = TimeSpan.FromHours(6) };
        timer.Tick += (_, _) => _ = LookForHelperUpdateAsync();
        timer.Start();
        _ = LookForHelperUpdateAsync();
    }

    private async Task LookForHelperUpdateAsync()
    {
        try
        {
            var newer = await HelperUpdateCheck.NewerVersionAsync(CancellationToken.None);
            if (string.IsNullOrWhiteSpace(newer))
                return;
            await Dispatcher.InvokeAsync(() =>
            {
                UpdateNotice.Content = $"גרסה {newer} זמינה";
                UpdateNotice.Visibility = Visibility.Visible;
                if (!_expanded)
                    FitWindowToContent();
            });
        }
        catch
        {
            // The clinic keeps working if the version check cannot reach the site.
        }
    }

    private void UpdateNotice_OnClick(object sender, RoutedEventArgs e)
    {
        e.Handled = true;
        try
        {
            Process.Start(new ProcessStartInfo(AppConfig.HelperDownloadUrl) { UseShellExecute = true });
        }
        catch
        {
            SetStatus("לא ניתן לפתוח את הורדת העדכון");
        }
    }

    private void ShowLogin()
    {
        LoginPanel.Visibility = Visibility.Visible;
        MainPanel.Visibility = Visibility.Collapsed;
        SetStatus("התחברו עם חשבון QuickScribe רפואי");
        FitWindowToContent();
    }

    private async Task<bool> RefreshSessionAsync(CancellationToken ct)
    {
        var refresh = _session?.RefreshToken;
        if (string.IsNullOrWhiteSpace(refresh))
            return false;
        try
        {
            _session = await _auth.RefreshAsync(refresh, _session?.Email, ct);
            Dispatcher.Invoke(() =>
            {
                UserLabel.Text = string.IsNullOrWhiteSpace(_session?.Email)
                    ? "מחובר"
                    : $"מחובר: {_session!.Email}";
            });
            return true;
        }
        catch
        {
            return false;
        }
    }

    private void EnterMain()
    {
        LoginPanel.Visibility = Visibility.Collapsed;
        MainPanel.Visibility = Visibility.Visible;
        UserLabel.Text = string.IsNullOrWhiteSpace(_session?.Email)
            ? "מחובר"
            : $"מחובר: {_session!.Email}";
        _api = new MedicalApiClient(
            () => _session?.AccessToken ?? "",
            () => _settings.ApiBase,
            RefreshSessionAsync);
        _visit = new VisitSession(
            _api,
            () => _session?.AccessToken ?? "",
            () => _settings.ApiBase,
            () => _settings.LanguageCode);
        _visit.LevelChanged += level =>
            Dispatcher.BeginInvoke(() => LevelBar.Value = Math.Min(1, level * 3));
        _visit.LiveTranscriptChanged += text =>
            Dispatcher.BeginInvoke(() =>
            {
                var preview = text.Length > 80 ? "…" + text[^80..] : text;
                StatusText.Text = preview;
                if (_expanded)
                    TranscriptBox.Text = text;

                if (_settings.AutoTypeAfterStop && _visit?.IsRecording == true)
                {
                    ReadSettingsFromUi();
                    _liveTyper.OnTranscript(text, _settings);
                }
            });
        ProtectFocus = true;
        SetRecordIdleUi();
        UpdateTranscriptActionsEnabled();
        SetStatus("לחצו בשדה, ואז «הקלטה»");
        FitWindowToContent();
    }

    private async void BtnLogin_OnClick(object sender, RoutedEventArgs e)
    {
        SetLoginEnabled(false);
        try
        {
            SetStatus("מתחבר…");
            _session = await _auth.SignInAsync(EmailBox.Text.Trim(), PasswordBox.Password);
            EnterMain();
            SetExpanded(false);
        }
        catch (Exception ex)
        {
            SetStatus($"שגיאת התחברות: {ex.Message}");
        }
        finally
        {
            SetLoginEnabled(true);
        }
    }

    private async void BtnGoogle_OnClick(object sender, RoutedEventArgs e)
    {
        SetLoginEnabled(false);
        try
        {
            SetStatus("נפתח דפדפן ל־Google…");
            _session = await _auth.SignInWithGoogleAsync();
            EnterMain();
            SetExpanded(false);
        }
        catch (Exception ex)
        {
            SetStatus($"שגיאת Google: {ex.Message}");
        }
        finally
        {
            SetLoginEnabled(true);
        }
    }

    private void SetLoginEnabled(bool enabled)
    {
        BtnLogin.IsEnabled = enabled;
        BtnGoogle.IsEnabled = enabled;
    }

    private void BtnLogout_OnClick(object sender, RoutedEventArgs e)
    {
        _visit?.CancelSoft();
        _auth.SignOut();
        _session = null;
        _lastTranscript = "";
        _fieldPrefix = "";
        TranscriptBox.Text = "";
        BtnTypeAgain.IsEnabled = false;
        BtnMedicalFix.IsEnabled = false;
        SetRecordIdleUi();
        SetExpanded(true);
        ShowLogin();
    }

    private async void BtnToggleRecord_OnClick(object sender, RoutedEventArgs e)
    {
        if (_visit is null || _busy)
            return;

        if (_visit.IsRecording)
            await PauseAndTypeAsync();
        else
            await StartRecordingAsync();
    }

    private async Task StartRecordingAsync()
    {
        if (_visit is null)
            return;

        ProtectFocus = true;
        RememberTypeTarget();
        ReadSettingsFromUi();
        _fieldPrefix = _lastTranscript.Trim();
        _liveTyper.Reset();
        if (_fieldPrefix.Length > 0 && !char.IsWhiteSpace(_fieldPrefix[^1]))
            _liveTyper.ContinueAfterExistingField();
        OverlayDebugLog.Write($"live continue prefixChars={_fieldPrefix.Length}");
        _busy = true;
        BtnToggleRecord.IsEnabled = false;
        try
        {
            await _visit.StartAsync(SetStatus);
            SetRecordActiveUi();
            BtnMedicalFix.IsEnabled = false;
            BtnMedicalFix.Visibility = Visibility.Collapsed;
        }
        catch (Exception ex)
        {
            SetStatus($"שגיאה: {ex.Message}");
            _visit.CancelSoft();
            SetRecordIdleUi();
            UpdateTranscriptActionsEnabled();
        }
        finally
        {
            _busy = false;
            BtnToggleRecord.IsEnabled = true;
        }
    }

    private async Task PauseAndTypeAsync()
    {
        if (_visit is null)
            return;

        ProtectFocus = true;
        RememberTypeTarget();
        _busy = true;
        BtnToggleRecord.IsEnabled = false;
        try
        {
            var transcript = await _visit.StopAndTranscribeAsync(SetStatus);
            var sessionText = transcript?.Trim() ?? "";
            _lastTranscript = JoinField(_fieldPrefix, sessionText);
            TranscriptBox.Text = _lastTranscript;
            UpdateTranscriptActionsEnabled();
            SetRecordIdleUi();
            LevelBar.Value = 0;

            if (string.IsNullOrWhiteSpace(_lastTranscript))
            {
                SetStatus("לא התקבל תמלול");
                return;
            }

            ReadSettingsFromUi();
            if (_settings.AutoTypeAfterStop)
            {
                var catchUp = _liveTyper.CatchUp(sessionText);
                var countdown = _settings.TypeCountdownMs;
                if (_liveTyper.TypedSoFar.Length > 0 || catchUp.ReplaceAll)
                    _settings.TypeCountdownMs = 0;
                try
                {
                    if (catchUp.ReplaceAll)
                    {
                        var rewrite = _liveTyper.PlanTailRewrite(sessionText);
                        OverlayDebugLog.Write(
                            $"pause rewrite tail delete={rewrite.DeleteCount} typeChars={rewrite.TypeText.Length}");
                        await _typing.RewriteTailAsync(rewrite.DeleteCount, rewrite.TypeText, _settings);
                        _liveTyper.MarkTailRewritten(sessionText, rewrite.SeparatorTyped);
                        SetStatus("תמלול עודכן בשדה");
                    }
                    else if (!string.IsNullOrEmpty(catchUp.Text))
                    {
                        await TypeIntoFocusedFieldAsync(catchUp.Text);
                    }
                    else if (_liveTyper.TypedSoFar.Length > 0)
                        SetStatus("הוקלד בזמן אמת");
                    else
                        await TypeIntoFocusedFieldAsync(sessionText);
                }
                finally
                {
                    _settings.TypeCountdownMs = countdown;
                }
            }
            else
                SetStatus("תמלול מוכן — התאמה רפואית זמינה");
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"pause ui failed: {ex.GetType().Name}: {ex.Message}");
            SetStatus($"שגיאה: {ex.Message}");
            SetRecordIdleUi();
            LevelBar.Value = 0;
            UpdateTranscriptActionsEnabled();
        }
        finally
        {
            _busy = false;
            BtnToggleRecord.IsEnabled = true;
            UpdateTranscriptActionsEnabled();
        }
    }

    private void SetRecordIdleUi()
    {
        MicIcon.Visibility = Visibility.Visible;
        PauseIcon.Visibility = Visibility.Collapsed;
        BtnToggleRecord.Background = RecordRedBrush;
        BtnToggleRecord.BorderThickness = new Thickness(0);
        BtnToggleRecord.ToolTip = "הקלטה";
    }

    private void SetRecordActiveUi()
    {
        MicIcon.Visibility = Visibility.Collapsed;
        PauseIcon.Visibility = Visibility.Visible;
        BtnToggleRecord.Background = Brushes.White;
        BtnToggleRecord.BorderBrush = new SolidColorBrush(Color.FromRgb(0xE2, 0xE8, 0xF0));
        BtnToggleRecord.BorderThickness = new Thickness(2);
        BtnToggleRecord.ToolTip = "השהיה";
    }

    private async void BtnTypeAgain_OnClick(object sender, RoutedEventArgs e)
    {
        ReadSettingsFromUi();
        var text = (TranscriptBox.Text ?? "").Trim();
        if (string.IsNullOrEmpty(text))
            text = _lastTranscript;
        if (string.IsNullOrWhiteSpace(text))
        {
            SetStatus("אין תמלול להקלדה");
            return;
        }

        // Keep EMR focused — expanded mode must not steal the target field.
        ProtectFocus = true;
        RememberTypeTarget();
        var countdown = _settings.TypeCountdownMs;
        _settings.TypeCountdownMs = 0;
        try
        {
            await ReplaceFocusedFieldAsync(text);
        }
        finally
        {
            _settings.TypeCountdownMs = countdown;
        }
    }

    private async void BtnMedicalFix_OnClick(object sender, RoutedEventArgs e)
    {
        if (_api is null || _busy || _visit?.IsRecording == true)
            return;

        var text = (TranscriptBox.Text ?? "").Trim();
        if (string.IsNullOrEmpty(text))
            text = _lastTranscript;
        if (string.IsNullOrWhiteSpace(text))
        {
            SetStatus("אין תמלול להתאמה");
            return;
        }

        // Capture the EMR hwnd now — the GPT call can take long enough to lose focus.
        ProtectFocus = true;
        RememberTypeTarget();
        ReadSettingsFromUi();
        _busy = true;
        BtnMedicalFix.IsEnabled = false;
        BtnToggleRecord.IsEnabled = false;
        try
        {
            SetStatus("מבצע התאמה רפואית…");
            var (cleaned, changed) = await _api.FixMedicalTyposAsync(text);
            _lastTranscript = cleaned;
            TranscriptBox.Text = cleaned;
            UpdateTranscriptActionsEnabled();

            ProtectFocus = true;
            RestoreTypeTarget();
            await Task.Delay(250);

            var field = TryReadFocusedField();
            var toType = field is null ? cleaned : FieldLineBreaks.Preserve(field, cleaned);
            var lineBreaks = toType.Count(ch => ch == '\n');
            if (!changed || (field is not null && FieldLineBreaks.SameVisible(field, toType)))
            {
                OverlayDebugLog.Write($"medical fix unchanged; kept lineBreaks={lineBreaks}");
                SetStatus("התאמה רפואית — ללא שינוי");
                return;
            }

            _liveTyper.Reset();
            OverlayDebugLog.Write(
                $"medical fix replace changed={changed} lineBreaks={lineBreaks} copied={(field is null ? "no" : "yes")}");
            await ReplaceFocusedFieldAsync(toType, typeNewlinesAsEnter: lineBreaks > 0);
            SetStatus(changed
                ? "התאמה רפואית הושלמה — השדה עודכן"
                : "התאמה רפואית — ללא שינוי, השדה רוענן");
        }
        catch (OperationCanceledException)
        {
            SetStatus("הקלדה בוטלה");
        }
        catch (Exception ex)
        {
            SetStatus($"התאמה רפואית נכשלה: {ex.Message}");
        }
        finally
        {
            _busy = false;
            BtnToggleRecord.IsEnabled = true;
            UpdateTranscriptActionsEnabled();
        }
    }

    private void UpdateTranscriptActionsEnabled()
    {
        var has = !string.IsNullOrWhiteSpace(_lastTranscript)
            || !string.IsNullOrWhiteSpace(TranscriptBox.Text);
        var showFix = has && _visit?.IsRecording != true;
        BtnTypeAgain.IsEnabled = has;
        BtnMedicalFix.IsEnabled = showFix;
        BtnMedicalFix.Visibility = showFix ? Visibility.Visible : Visibility.Collapsed;
        if (!_expanded && LoginPanel.Visibility != Visibility.Visible)
            FitWindowToContent();
    }

    private async Task TypeIntoFocusedFieldAsync(string text)
    {
        if (_typing.IsTyping)
        {
            _typing.Abort();
            return;
        }

        try
        {
            await _typing.TypeAsync(
                new[] { text },
                _settings,
                new Progress<string>(SetStatus));
        }
        catch (OperationCanceledException)
        {
            SetStatus("הקלדה בוטלה");
        }
        catch (Exception ex)
        {
            SetStatus($"שגיאת הקלדה: {ex.Message}");
        }
    }

    private async Task ReplaceFocusedFieldAsync(string text, bool typeNewlinesAsEnter = false)
    {
        if (_typing.IsTyping)
        {
            _typing.Abort();
            var waitUntil = DateTime.UtcNow.AddMilliseconds(600);
            while (_typing.IsTyping && DateTime.UtcNow < waitUntil)
                await Task.Delay(25);
        }

        ProtectFocus = true;
        RestoreTypeTarget();
        await Task.Delay(80);

        await _typing.ReplaceFocusedFieldAsync(
            text,
            _settings,
            new Progress<string>(SetStatus),
            typeNewlinesAsEnter: typeNewlinesAsEnter);
    }

    /// <summary>
    /// Ctrl+A, Ctrl+C on the focused note so a correction can keep manual Enter keys.
    /// Returns null when the field text cannot be read.
    /// </summary>
    private string? TryReadFocusedField()
    {
        var hadClipboard = false;
        var previous = "";
        try
        {
            if (Clipboard.ContainsText())
            {
                previous = Clipboard.GetText() ?? "";
                hadClipboard = true;
            }
        }
        catch
        {
            // The correction can still run; line breaks just cannot be copied.
        }

        var marker = "\u0001qs" + Guid.NewGuid().ToString("N");
        try
        {
            Clipboard.SetText(marker);
        }
        catch
        {
            return null;
        }

        var sink = new SendInputSink();
        sink.SelectAll();
        sink.Sleep(80);
        sink.Copy();
        sink.Sleep(400);

        string? copied = null;
        try
        {
            var now = Clipboard.ContainsText() ? (Clipboard.GetText() ?? "") : "";
            if (now.Length > 0 && now != marker)
                copied = now;
        }
        catch
        {
            copied = null;
        }

        try
        {
            if (hadClipboard)
                Clipboard.SetText(previous);
            else
                Clipboard.Clear();
        }
        catch
        {
            // Leave the note text on the clipboard rather than failing the correction.
        }

        sink.SendVirtualKey(0x23);
        return copied;
    }

    private void RememberTypeTarget()
    {
        var hwnd = Win32.GetForegroundWindow();
        var self = new System.Windows.Interop.WindowInteropHelper(this).Handle;
        if (hwnd != nint.Zero && hwnd != self)
            _typeTargetHwnd = hwnd;
    }

    private void RestoreTypeTarget()
    {
        if (_typeTargetHwnd == nint.Zero || !Win32.IsWindow(_typeTargetHwnd))
            return;
        var self = new System.Windows.Interop.WindowInteropHelper(this).Handle;
        if (_typeTargetHwnd == self)
            return;
        try { Win32.SetForegroundWindow(_typeTargetHwnd); }
        catch { /* ignore */ }
    }

    private void BtnExpand_OnClick(object sender, RoutedEventArgs e)
        => SetExpanded(!_expanded);

    private void SetExpanded(bool expanded, bool persist = true)
    {
        _expanded = expanded;
        ExpandedPanel.Visibility = expanded && MainPanel.Visibility == Visibility.Visible
            ? Visibility.Visible
            : Visibility.Collapsed;
        BtnExpand.Content = expanded ? "▴" : "▾";
        // Keep EMR focused while expanded; TextBox/ComboBox still release focus via PreviewMouse.
        if (MainPanel.Visibility == Visibility.Visible)
            ProtectFocus = true;

        FitWindowToContent();
        if (persist)
        {
            _settings.Expanded = expanded;
            SettingsStore.Save(_settings);
        }
    }

    private void FitWindowToContent()
    {
        if (_expanded && MainPanel.Visibility == Visibility.Visible)
        {
            var area = SystemParameters.WorkArea;
            MinWidth = RemoteWidth;
            MinHeight = 280;
            Width = RemoteWidth;
            Height = area.Height - 16;
            ResizeMode = ResizeMode.NoResize;
            ApplyWindowPosition(center: false, topMargin: 8);
        }
        else if (LoginPanel.Visibility == Visibility.Visible)
        {
            var area = SystemParameters.WorkArea;
            var width = Math.Min(LoginWidth, Math.Max(280, area.Width - 24));
            var height = Math.Min(LoginHeight, Math.Max(220, area.Height - 24));
            MinWidth = Math.Min(320, width);
            MinHeight = Math.Min(280, height);
            Width = width;
            Height = height;
            ResizeMode = ResizeMode.CanResizeWithGrip;
            ApplyWindowPosition(center: true, topMargin: 0);
        }
        else
        {
            MinWidth = CollapsedWidth;
            MinHeight = 100;
            Width = CollapsedWidth;
            Height = UpdateNotice.Visibility == Visibility.Visible
                ? CollapsedHeight + 36
                : CollapsedHeight;
            ResizeMode = ResizeMode.NoResize;
            ApplyWindowPosition(center: false, topMargin: 16);
        }
    }

    private void BtnSaveSettings_OnClick(object sender, RoutedEventArgs e)
    {
        ReadSettingsFromUi();
        SettingsStore.Save(_settings);
        SetStatus("הגדרות נשמרו");
    }

    private void ApplySettingsToUi()
    {
        ChkCitrix.IsChecked = _settings.CitrixMode;
        ChkStartHe.IsChecked = _settings.FieldsStartHebrew;
        ChkCtrlShift.IsChecked = _settings.UseCtrlShift;
        ApiBaseBox.Text = _settings.ApiBase;
        SelectLanguage(_settings.LanguageCode);
    }

    private void ReadSettingsFromUi()
    {
        _settings.AutoTypeAfterStop = true;
        _settings.CitrixMode = ChkCitrix.IsChecked == true;
        _settings.FieldsStartHebrew = ChkStartHe.IsChecked == true;
        _settings.UseCtrlShift = ChkCtrlShift.IsChecked == true;
        _settings.UseEnterForNewlines = false;
        _settings.LanguageCode = ReadLanguageFromUi();
        _settings.ApiBase = string.IsNullOrWhiteSpace(ApiBaseBox.Text)
            ? AppConfig.DefaultApiBase
            : ApiBaseBox.Text.Trim().TrimEnd('/');
        _settings.Expanded = _expanded;
    }

    private void SelectLanguage(string? code)
    {
        var normalized = OverlaySettings.NormalizeLanguage(code);
        foreach (var item in LanguageBox.Items.OfType<System.Windows.Controls.ComboBoxItem>())
        {
            if (string.Equals(item.Tag as string, normalized, StringComparison.OrdinalIgnoreCase))
            {
                LanguageBox.SelectedItem = item;
                return;
            }
        }
        LanguageBox.SelectedIndex = 0;
    }

    private string ReadLanguageFromUi()
    {
        if (LanguageBox.SelectedItem is System.Windows.Controls.ComboBoxItem item
            && item.Tag is string tag)
            return OverlaySettings.NormalizeLanguage(tag);
        return "he-IL";
    }

    private void SetStatus(string text) =>
        Dispatcher.Invoke(() =>
        {
            StatusText.Text = text;
            StatusText.ToolTip = text;
        });

    private void RestoreSavedPosition()
    {
        if (_settings.WindowLeft is not double left || _settings.WindowTop is not double top)
            return;
        if (double.IsNaN(left) || double.IsNaN(top) || double.IsInfinity(left) || double.IsInfinity(top))
            return;
        Left = left;
        Top = top;
        _placedByUser = true;
    }

    private void ApplyWindowPosition(bool center, double topMargin)
    {
        if (_placedByUser)
        {
            KeepWindowOnScreen();
            return;
        }

        var area = SystemParameters.WorkArea;
        if (center)
        {
            Left = area.Left + Math.Max(0, (area.Width - Width) / 2);
            Top = area.Top + Math.Max(0, (area.Height - Height) / 2);
            return;
        }

        Left = area.Right - Width - 12;
        Top = area.Top + topMargin;
    }

    private void KeepWindowOnScreen()
    {
        var area = SystemParameters.WorkArea;
        if (Left < area.Left)
            Left = area.Left + 8;
        if (Top < area.Top)
            Top = area.Top + 8;
        if (Left + Width > area.Right)
            Left = Math.Max(area.Left, area.Right - Width - 8);
        if (Top + Height > area.Bottom)
            Top = Math.Max(area.Top, area.Bottom - Height - 8);
    }

    private void RememberWindowPosition()
    {
        if (double.IsNaN(Left) || double.IsNaN(Top))
            return;
        _placedByUser = true;
        _settings.WindowLeft = Left;
        _settings.WindowTop = Top;
        SettingsStore.Save(_settings);
    }

    private static string JoinField(string prefix, string next)
    {
        prefix = (prefix ?? "").TrimEnd();
        next = (next ?? "").Trim();
        if (prefix.Length == 0)
            return next;
        if (next.Length == 0)
            return prefix;
        return prefix + " " + next;
    }

    private void BtnClose_OnClick(object sender, RoutedEventArgs e) => Close();

    private void TitleBar_OnMouseLeftButtonDown(object sender, MouseButtonEventArgs e)
    {
        if (e.ChangedButton != MouseButton.Left || e.ClickCount != 1)
            return;
        if (IsInteractiveSource(e.OriginalSource))
            return;

        var restoreProtect = ProtectFocus;
        ProtectFocus = false;
        try
        {
            DragMove();
        }
        catch
        {
            // ignored
        }
        finally
        {
            ProtectFocus = restoreProtect;
            RememberWindowPosition();
        }
    }

    protected override void OnClosed(EventArgs e)
    {
        RememberWindowPosition();
        _visit?.CancelSoft();
        _liveTyper.Reset();
        _typing.Abort();
        base.OnClosed(e);
    }
}
