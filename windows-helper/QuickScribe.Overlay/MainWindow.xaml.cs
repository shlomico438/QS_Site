using System.Diagnostics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Text;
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
    private int _linkCheck;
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

    private void OnLoaded(object sender, RoutedEventArgs e)
    {
        ApplySettingsToUi();
        RestoreSavedPosition();
        SetExpanded(_settings.Expanded, persist: false);
        SetStatus("בודק התחברות…");
        _session = _auth.TryRestore();

        if (_session is not null)
            EnterMain();
        else
        {
            SetExpanded(true, persist: false);
            ShowLogin();
        }

        StartUpdateChecks();
        StartFocusTracking();
    }

    private void StartFocusTracking()
    {
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(250) };
        timer.Tick += (_, _) => RememberTypeTarget();
        timer.Start();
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

    private async Task ConfirmSessionAsync(int check)
    {
        if (_api is null)
            return;
        var link = await _api.ProbeSessionAsync();
        if (check != _linkCheck)
            return;
        ApplySessionLink(link);
    }

    private void ApplySessionLink(SessionLink link)
    {
        Dispatcher.Invoke(() =>
        {
            if (link == SessionLink.Accepted)
            {
                var email = _session?.Email;
                UserLabel.Text = string.IsNullOrWhiteSpace(email) ? "מחובר" : $"מחובר: {email}";
                UserLabel.Foreground = (System.Windows.Media.Brush)FindResource("QsMuted");
                return;
            }
            if (link == SessionLink.Unreachable)
            {
                UserLabel.Text = "אין קשר לאתר";
                UserLabel.Foreground = new System.Windows.Media.SolidColorBrush(
                    System.Windows.Media.Color.FromRgb(0xB4, 0x53, 0x09));
                if (_visit?.IsRecording != true)
                    SetStatus("אין קשר לאתר. בדקו את החיבור ונסו שוב.");
                return;
            }
            MarkSessionRejected();
        });
    }

    private void MarkSessionRejected()
    {
        Dispatcher.Invoke(() =>
        {
            _linkCheck++;
            UserLabel.Text = "לא מחובר";
            UserLabel.Foreground = new System.Windows.Media.SolidColorBrush(
                System.Windows.Media.Color.FromRgb(0xB9, 0x1C, 0x1C));
            if (_visit?.IsRecording == true)
            {
                SetStatus("ההתחברות פגה. התחברו שוב אחרי ההקלטה.");
                return;
            }
            if (_session is null && LoginPanel.Visibility == Visibility.Visible)
                return;
            _auth.SignOut();
            _session = null;
            ShowLogin();
            SetStatus("ההתחברות פגה. התחברו שוב.");
        });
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
        UserLabel.Text = "בודק חיבור…";
        UserLabel.Foreground = (System.Windows.Media.Brush)FindResource("QsMuted");
        _api = new MedicalApiClient(
            () => _session?.AccessToken ?? "",
            () => _settings.ApiBase,
            RefreshSessionAsync,
            MarkSessionRejected);
        var check = ++_linkCheck;
        _ = ConfirmSessionAsync(check);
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
                if (!_statusIsError)
                    SetStatus(preview);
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
        catch (MicAccessException ex)
        {
            SetStatus(ex.Message);
            _visit.CancelSoft();
            SetRecordIdleUi();
            UpdateTranscriptActionsEnabled();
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

        // The note in the focused field is the text to adapt. The overlay transcript
        // keeps earlier pauses, and sending that makes the correction invent old lines.
        ProtectFocus = true;
        RememberTypeTarget();
        FocusTypeTarget();
        await Task.Delay(180);
        var read = await TryReadFocusedFieldAsync();
        if (read is null)
        {
            SetStatus("לא ניתן לקרוא את השדה להתאמה");
            return;
        }
        var field = read.Text;
        var text = field.Trim();
        if (string.IsNullOrWhiteSpace(text))
        {
            SetStatus("אין טקסט בשדה להתאמה");
            return;
        }

        ReadSettingsFromUi();
        _busy = true;
        BtnMedicalFix.IsEnabled = false;
        BtnToggleRecord.IsEnabled = false;
        try
        {
            OverlayDebugLog.Write(
                $"medical fix source={(read.SelectionOnly ? "selection" : "field")} chars={text.Length} storedTranscript={_lastTranscript.Length}");
            SetStatus(read.SelectionOnly ? "מתאים את הקטע המסומן…" : "מבצע התאמה רפואית…");
            var (cleaned, changed) = await _api.FixMedicalTyposAsync(text);
            var withDigits = HebrewNumberWords.Apply(cleaned);
            if (!string.Equals(withDigits, cleaned, StringComparison.Ordinal))
            {
                cleaned = withDigits;
                changed = true;
            }
            if (!read.SelectionOnly)
            {
                _lastTranscript = cleaned;
                TranscriptBox.Text = cleaned;
                UpdateTranscriptActionsEnabled();
            }

            ProtectFocus = true;
            FocusTypeTarget();
            await Task.Delay(250);
            if (read.SelectionOnly)
            {
                try { read.Range?.Select(); }
                catch { /* the marked stretch is still selected */ }
            }

            var toType = FieldLineBreaks.Preserve(field, cleaned);
            var lineBreaks = toType.Count(ch => ch == '\n');
            if (!changed || FieldLineBreaks.SameVisible(field, toType))
            {
                OverlayDebugLog.Write($"medical fix unchanged; kept lineBreaks={lineBreaks}");
                SetStatus("התאמה רפואית — ללא שינוי");
                return;
            }

            _liveTyper.Reset();
            OverlayDebugLog.Write(
                $"medical fix replace changed={changed} lineBreaks={lineBreaks} fieldChars={text.Length}");
            await ReplaceFocusedFieldAsync(
                toType,
                typeNewlinesAsEnter: lineBreaks > 0,
                selectionOnly: read.SelectionOnly);
            SetStatus(read.SelectionOnly
                ? "התאמה רפואית הושלמה — הקטע המסומן עודכן"
                : "התאמה רפואית הושלמה — השדה עודכן");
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

    private async Task ReplaceFocusedFieldAsync(
        string text,
        bool typeNewlinesAsEnter = false,
        bool selectionOnly = false)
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
            typeNewlinesAsEnter: typeNewlinesAsEnter,
            selectionOnly: selectionOnly);
    }

    private sealed class FieldRead
    {
        public required string Text { get; init; }
        public bool SelectionOnly { get; init; }
        public TextPatternRange? Range { get; init; }
    }

    /// <summary>
    /// Read the focused note. Notepad and other local editors expose the text
    /// directly. Citrix often does not, so those fall back to Ctrl+A, Ctrl+C.
    /// Returns null when the field text cannot be read.
    /// </summary>
    private async Task<FieldRead?> TryReadFocusedFieldAsync()
    {
        var viaUi = TryReadViaAutomation();
        if (viaUi is not null && viaUi.Text.Length > 0)
        {
            OverlayDebugLog.Write(
                $"field read via ui chars={viaUi.Text.Length} selection={viaUi.SelectionOnly} {OverlayDebugLog.Preview(viaUi.Text, 80)}");
            return viaUi;
        }

        FocusTypeTarget();
        var marked = false;
        if (_typeTargetHwnd != nint.Zero)
            Win32.FocusEditor(_typeTargetHwnd, out marked);
        var copied = await ReadFieldViaClipboardAsync(preferWholeField: !marked);
        if (copied.Text is not null)
        {
            OverlayDebugLog.Write(
                $"field read via copy chars={copied.Text.Length} selection={copied.SelectionOnly} {OverlayDebugLog.Preview(copied.Text, 80)}");
            return new FieldRead { Text = copied.Text, SelectionOnly = copied.SelectionOnly };
        }

        OverlayDebugLog.Write("field read failed: copy did not change the clipboard");
        return null;
    }

    /// <summary>
    /// Copy the focused note. A marked stretch is copied as-is unless the caller
    /// already has a fragment and needs the whole field.
    /// </summary>
    private async Task<(string? Text, bool SelectionOnly)> ReadFieldViaClipboardAsync(bool preferWholeField)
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
            Clipboard.SetDataObject(marker, true);
        }
        catch
        {
            OverlayDebugLog.Write("field read failed: clipboard unavailable");
            return (null, false);
        }

        var sink = new SendInputSink();
        if (!preferWholeField)
        {
            var marked = await WaitForCopyAsync(marker);
            if (marked is not null)
            {
                RestoreClipboard(hadClipboard, previous);
                return (marked, true);
            }
        }

        sink.SelectAll();
        await Task.Delay(120);
        var copied = await WaitForCopyAsync(marker);
        RestoreClipboard(hadClipboard, previous);
        if (copied is not null)
            sink.SendVirtualKey(0x23);
        return (copied, false);
    }

    private static void RestoreClipboard(bool hadClipboard, string previous)
    {
        try
        {
            if (hadClipboard)
                Clipboard.SetDataObject(previous, true);
            else
                Clipboard.Clear();
        }
        catch
        {
            // Leave the note text on the clipboard rather than failing the correction.
        }
    }

    private static async Task<string?> WaitForCopyAsync(string marker)
    {
        var sink = new SendInputSink();
        sink.Copy();
        for (var attempt = 0; attempt < 8; attempt++)
        {
            await Task.Delay(80);
            try
            {
                var now = Clipboard.ContainsText() ? (Clipboard.GetText() ?? "") : "";
                if (now.Length > 0 && now != marker)
                    return now;
            }
            catch
            {
                // Keep waiting while the target app finishes the copy.
            }
        }

        return null;
    }

    private FieldRead? TryReadViaAutomation()
    {
        try
        {
            var self = Process.GetCurrentProcess().Id;
            var hwnd = _typeTargetHwnd;
            if (hwnd == nint.Zero)
                hwnd = Win32.GetForegroundWindow();
            var selfHwnd = new System.Windows.Interop.WindowInteropHelper(this).Handle;
            if (hwnd == nint.Zero || hwnd == selfHwnd)
                return null;

            var window = AutomationElement.FromHandle(hwnd);
            if (window is null || window.Current.ProcessId == self)
                return null;

            TextPattern? bestPattern = null;
            var bestDocument = "";
            void Consider(AutomationElement candidate)
            {
                if (candidate.Current.ProcessId == self)
                    return;
                if (!candidate.TryGetCurrentPattern(TextPattern.Pattern, out var textObj) || textObj is not TextPattern pattern)
                    return;
                var document = DocumentText(pattern);
                if (document.Length > bestDocument.Length)
                {
                    bestDocument = document;
                    bestPattern = pattern;
                }
            }

            Consider(window);
            AutomationElementCollection? matches = null;
            try
            {
                matches = window.FindAll(
                    TreeScope.Descendants,
                    new PropertyCondition(AutomationElement.IsTextPatternAvailableProperty, true));
            }
            catch
            {
                matches = null;
            }

            if (matches is not null)
            {
                foreach (AutomationElement match in matches)
                    Consider(match);
            }

            if (bestPattern is null || bestDocument.Length == 0)
                return null;

            try
            {
                var ranges = bestPattern.GetSelection();
                if (ranges is { Length: > 0 } && !IsCollapsed(ranges[0]))
                {
                    var markedText = NormalizeFieldText(ranges[0].GetText(-1));
                    if (!string.IsNullOrWhiteSpace(markedText) && !FieldLineBreaks.SameVisible(bestDocument, markedText))
                        return new FieldRead { Text = markedText, SelectionOnly = true, Range = ranges[0] };
                }
            }
            catch
            {
                // No selection range: the whole note is the text to adapt.
            }

            return new FieldRead { Text = bestDocument, SelectionOnly = false };
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"field ui read failed: {ex.GetType().Name}");
        }

        return null;
    }

    private static bool IsCollapsed(TextPatternRange range)
    {
        try
        {
            return range.CompareEndpoints(
                TextPatternRangeEndpoint.Start,
                range,
                TextPatternRangeEndpoint.End) == 0;
        }
        catch
        {
            return string.IsNullOrEmpty(range.GetText(-1));
        }
    }

    private static string DocumentText(TextPattern pattern)
    {
        var document = NormalizeFieldText(pattern.DocumentRange.GetText(-1));
        if (document.Length > 0)
            return document;

        try
        {
            var ranges = pattern.GetSelection();
            if (ranges is not { Length: > 0 })
                return document;
            var expanded = ranges[0].Clone();
            expanded.ExpandToEnclosingUnit(TextUnit.Document);
            return NormalizeFieldText(expanded.GetText(-1));
        }
        catch
        {
            return document;
        }
    }

    private static string NormalizeFieldText(string? value)
        => (value ?? "").Replace("\r\n", "\n").Replace('\r', '\n');

    private void RememberTypeTarget()
    {
        var hwnd = Win32.GetForegroundWindow();
        var self = new System.Windows.Interop.WindowInteropHelper(this).Handle;
        if (hwnd != nint.Zero && hwnd != self)
            _typeTargetHwnd = hwnd;
    }

    private void FocusTypeTarget()
    {
        if (_typeTargetHwnd == nint.Zero || !Win32.IsWindow(_typeTargetHwnd))
            return;
        var self = new System.Windows.Interop.WindowInteropHelper(this).Handle;
        if (_typeTargetHwnd == self)
            return;
        try { Win32.FocusEditor(_typeTargetHwnd, out _); }
        catch { /* the last known note window is enough */ }
    }

    private void RestoreTypeTarget() => FocusTypeTarget();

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
            if (_statusIsError)
            {
                MinWidth = 300;
                MinHeight = 180;
                Width = 340;
                Height = 300;
            }
            else
            {
                MinWidth = CollapsedWidth;
                MinHeight = 100;
                Width = CollapsedWidth;
                Height = UpdateNotice.Visibility == Visibility.Visible
                    ? CollapsedHeight + 36
                    : CollapsedHeight;
            }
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

    private bool _statusIsError;

    private static bool IsErrorStatus(string text)
    {
        if (string.IsNullOrWhiteSpace(text))
            return false;
        if (text.StartsWith("שגיאה", StringComparison.Ordinal) || text.StartsWith("שגיאת", StringComparison.Ordinal))
            return true;
        if (text.Contains("נכשל", StringComparison.Ordinal) || text.Contains("פגה", StringComparison.Ordinal))
            return true;
        return text is MicMessages.NoDevice
            or MicMessages.OsBlock
            or MicMessages.Busy
            or MicMessages.DeviceFailed
            or MicMessages.HardwareMute
            or MicMessages.DeadDevice
            or MicMessages.Cutoff
            or MicMessages.LowLevel;
    }

    private void SetStatus(string text) =>
        Dispatcher.Invoke(() =>
        {
            var error = IsErrorStatus(text);
            var changed = error != _statusIsError;
            _statusIsError = error;
            StatusText.Text = text;
            StatusText.ToolTip = text;
            if (error)
            {
                StatusText.Foreground = new System.Windows.Media.SolidColorBrush(
                    System.Windows.Media.Color.FromRgb(0xB9, 0x1C, 0x1C));
                StatusText.FontSize = 14;
                StatusText.FontWeight = FontWeights.SemiBold;
                StatusText.MaxHeight = 140;
                StatusText.TextTrimming = TextTrimming.None;
            }
            else
            {
                StatusText.Foreground = (System.Windows.Media.Brush)FindResource("QsMuted");
                StatusText.FontSize = 10;
                StatusText.FontWeight = FontWeights.Normal;
                StatusText.MaxHeight = 46;
                StatusText.TextTrimming = TextTrimming.CharacterEllipsis;
            }
            if (changed)
                FitWindowToContent();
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
