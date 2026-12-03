using QuickScribe.Typing;

namespace QuickScribe.Overlay.Services;

internal sealed class TypingService
{
    private TypePlanPlayer? _player;
    private CancellationTokenSource? _escWatch;

    public bool IsTyping { get; private set; }

    public async Task TypeAsync(
        IEnumerable<string?> sections,
        OverlaySettings settings,
        IProgress<string>? status = null,
        CancellationToken ct = default)
    {
        if (IsTyping)
            throw new InvalidOperationException("typing_in_progress");

        var list = sections.Where(s => !string.IsNullOrWhiteSpace(s)).Select(s => s!).ToList();
        if (list.Count == 0)
            throw new InvalidOperationException("אין טקסט להקלדה");

        IsTyping = true;
        try
        {
            var options = BuildOptions(settings, startDelayMs: 0);
            var plan = list.Count == 1
                ? new TypePlanBuilder(options).Build(list[0])
                : new TypePlanBuilder(options).BuildAll(list);

            var delay = Math.Min(200, Math.Max(0, settings.TypeCountdownMs));
            if (delay > 0)
            {
                status?.Report($"הקליקו בשדה היעד — מקליד בעוד {delay / 1000.0:0.0}ש…");
                await Task.Delay(delay, ct).ConfigureAwait(false);
            }

            status?.Report("מקליד… (Esc לביטול)");
            await PlayPlanAsync(plan, settings, options.SwitchChord, ct).ConfigureAwait(false);
            status?.Report("הקלדה הושלמה");
        }
        catch (OperationCanceledException)
        {
            status?.Report("הקלדה בוטלה");
            throw;
        }
        finally
        {
            CleanupPlayer();
            IsTyping = false;
        }
    }

    /// <summary>Type a short live-ASR delta with no countdown (focused field already set).</summary>
    public async Task TypeDeltaAsync(string delta, OverlaySettings settings, CancellationToken ct = default)
    {
        if (string.IsNullOrEmpty(delta))
            return;

        // Brief wait if a previous delta is still finishing (Citrix is slow).
        var waitDeadline = DateTime.UtcNow.AddMilliseconds(250);
        while (IsTyping && DateTime.UtcNow < waitDeadline)
        {
            ct.ThrowIfCancellationRequested();
            await Task.Delay(25, ct).ConfigureAwait(false);
        }
        if (IsTyping)
            throw new InvalidOperationException("typing_in_progress");

        IsTyping = true;
        try
        {
            // Live deltas often mix HE/EN mid-phrase; keep FieldsStartIn from settings
            // but always allow Unicode Hebrew so Latin VK path stays reliable.
            var options = new TypePlanOptions
            {
                FieldsStartIn = settings.FieldsStartHebrew
                    ? KeyboardLayoutKind.Hebrew
                    : KeyboardLayoutKind.English,
                SwitchChord = settings.UseCtrlShift
                    ? LayoutSwitchChord.CtrlShift
                    : LayoutSwitchChord.AltShift,
                UseUnicodeForHebrew = !settings.CitrixMode,
                UseEnterForNewlines = settings.UseEnterForNewlines,
                StartDelayMs = 0,
                // Slightly snappier Citrix switches — long delays let ASR revise mid-type.
                SwitchDelayMs = settings.CitrixMode ? 45 : 40,
                ChunkSize = settings.CitrixMode ? 40 : 120,
                ChunkPauseMs = 0,
            };
            var plan = new TypePlanBuilder(options).Build(delta);
            await PlayPlanAsync(plan, settings, options.SwitchChord, ct).ConfigureAwait(false);
        }
        finally
        {
            CleanupPlayer();
            IsTyping = false;
        }
    }

    /// <summary>
    /// Delete only the live sentence we typed, then type the corrected sentence.
    /// Does not select-all, so earlier lines and manual Enter keys stay.
    /// </summary>
    public async Task RewriteTailAsync(
        int deleteCount,
        string text,
        OverlaySettings settings,
        CancellationToken ct = default)
    {
        deleteCount = Math.Max(0, deleteCount);
        text ??= "";
        if (deleteCount == 0 && text.Length == 0)
            return;

        var waitDeadline = DateTime.UtcNow.AddMilliseconds(250);
        while (IsTyping && DateTime.UtcNow < waitDeadline)
        {
            ct.ThrowIfCancellationRequested();
            await Task.Delay(25, ct).ConfigureAwait(false);
        }
        if (IsTyping)
            throw new InvalidOperationException("typing_in_progress");

        IsTyping = true;
        try
        {
            if (deleteCount > 0)
            {
                await Task.Run(() =>
                {
                    var sink = new SendInputSink();
                    for (var i = 0; i < deleteCount; i++)
                    {
                        ct.ThrowIfCancellationRequested();
                        sink.SendVirtualKey(0x08);
                        if ((i + 1) % 12 == 0)
                            sink.Sleep(8);
                    }
                }, ct).ConfigureAwait(false);
            }

            if (text.Length == 0)
                return;

            var options = new TypePlanOptions
            {
                FieldsStartIn = settings.FieldsStartHebrew
                    ? KeyboardLayoutKind.Hebrew
                    : KeyboardLayoutKind.English,
                SwitchChord = settings.UseCtrlShift
                    ? LayoutSwitchChord.CtrlShift
                    : LayoutSwitchChord.AltShift,
                UseUnicodeForHebrew = !settings.CitrixMode,
                UseEnterForNewlines = settings.UseEnterForNewlines,
                StartDelayMs = 0,
                SwitchDelayMs = settings.CitrixMode ? 45 : 40,
                ChunkSize = settings.CitrixMode ? 40 : 120,
                ChunkPauseMs = 0,
            };
            var plan = new TypePlanBuilder(options).Build(text);
            await PlayPlanAsync(plan, settings, options.SwitchChord, ct).ConfigureAwait(false);
        }
        finally
        {
            CleanupPlayer();
            IsTyping = false;
        }
    }

    /// <summary>
    /// Ctrl+A, Delete, then type <paramref name="text"/>.
    /// Clears first so layout switches cannot drop the start of a selected replace.
    /// </summary>
    public async Task ReplaceFocusedFieldAsync(
        string text,
        OverlaySettings settings,
        IProgress<string>? status = null,
        CancellationToken ct = default,
        bool typeNewlinesAsEnter = false,
        bool selectionOnly = false)
    {
        if (string.IsNullOrEmpty(text))
            throw new InvalidOperationException("אין טקסט להקלדה");
        if (IsTyping)
            throw new InvalidOperationException("typing_in_progress");

        IsTyping = true;
        try
        {
            var options = BuildOptions(settings, startDelayMs: 0);
            options = new TypePlanOptions
            {
                FieldsStartIn = options.FieldsStartIn,
                SwitchChord = options.SwitchChord,
                UseUnicodeForHebrew = options.UseUnicodeForHebrew,
                UseEnterForNewlines = typeNewlinesAsEnter || options.UseEnterForNewlines,
                StartDelayMs = 0,
                SwitchDelayMs = settings.CitrixMode ? 200 : 40,
                ChunkSize = 60,
                ChunkPauseMs = 20,
            };
            var plan = new TypePlanBuilder(options).Build(text);
            status?.Report("מחליף טקסט בשדה… (Esc לביטול)");
            await PlayPlanAsync(
                plan,
                settings,
                options.SwitchChord,
                ct,
                clearFieldFirst: true,
                selectionOnly: selectionOnly)
                .ConfigureAwait(false);
            status?.Report("ההחלפה הושלמה");
        }
        catch (OperationCanceledException)
        {
            status?.Report("הקלדה בוטלה");
            throw;
        }
        finally
        {
            CleanupPlayer();
            IsTyping = false;
        }
    }

    public void Abort() => _player?.Abort();

    private static TypePlanOptions BuildOptions(OverlaySettings settings, int startDelayMs) =>
        new()
        {
            FieldsStartIn = settings.FieldsStartHebrew
                ? KeyboardLayoutKind.Hebrew
                : KeyboardLayoutKind.English,
            SwitchChord = settings.UseCtrlShift
                ? LayoutSwitchChord.CtrlShift
                : LayoutSwitchChord.AltShift,
            UseUnicodeForHebrew = !settings.CitrixMode,
            UseEnterForNewlines = settings.UseEnterForNewlines,
            StartDelayMs = startDelayMs,
            SwitchDelayMs = 200,
            ChunkSize = 40,
            ChunkPauseMs = 30,
        };

    private async Task PlayPlanAsync(
        IReadOnlyList<TypeAction> plan,
        OverlaySettings settings,
        LayoutSwitchChord chord,
        CancellationToken ct,
        bool clearFieldFirst = false,
        bool selectionOnly = false)
    {
        var sink = new SendInputSink();
        if (clearFieldFirst)
        {
            // Warm layout before clearing so the first typed chars are not eaten by a switch.
            if (!settings.CitrixMode)
            {
                sink.ActivateOsLayout(settings.FieldsStartHebrew
                    ? KeyboardLayoutKind.Hebrew
                    : KeyboardLayoutKind.English);
                sink.Sleep(40);
            }

            // A marked stretch is already selected. Select-all would replace the whole note.
            if (!selectionOnly)
            {
                sink.SelectAll();
                sink.Sleep(100);
            }
            // Delete selection — more reliable than typing over a selection when
            // Citrix/layout chords would otherwise drop the start of the new text.
            sink.SendVirtualKey(0x2E); // VK_DELETE
            sink.Sleep(100);
        }

        // Local (Notepad): activate OS layout + Unicode Hebrew.
        // Citrix: only Alt/Ctrl+Shift toggle — local ActivateKeyboardLayout does not reach Clicks.
        _player = new TypePlanPlayer(
            sink,
            chord,
            useOsLayoutActivation: !settings.CitrixMode,
            useToggleChord: settings.CitrixMode,
            useWmChar: false);

        _escWatch = CancellationTokenSource.CreateLinkedTokenSource(ct);
        _ = Task.Run(() => WatchEsc(_player, _escWatch.Token), _escWatch.Token);

        var ok = await Task.Run(() => _player.Play(plan), ct).ConfigureAwait(false);
        if (!ok)
            throw new OperationCanceledException();
    }

    private void CleanupPlayer()
    {
        try { _escWatch?.Cancel(); } catch { /* ignore */ }
        _escWatch?.Dispose();
        _escWatch = null;
        _player = null;
    }

    private static void WatchEsc(TypePlanPlayer player, CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            if ((Native.Win32.GetAsyncKeyState(0x1B) & 0x8000) != 0)
            {
                player.Abort();
                break;
            }
            Thread.Sleep(15);
        }
    }
}
