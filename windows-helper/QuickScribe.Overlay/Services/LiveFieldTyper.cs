namespace QuickScribe.Overlay.Services;

internal readonly record struct LiveCatchUp(string Text, bool ReplaceAll);

/// <summary>
/// Types growing live ASR text into the focused field as deltas arrive.
/// When AWS revises a partial (common on Citrix lag / HE↔EN), requests a field
/// resync so Clicks stays caught up without waiting for השהיה.
/// </summary>
internal sealed class LiveFieldTyper
{
    private readonly TypingService _typing;
    private readonly object _gate = new();
    private string _typed = "";
    private string _latest = "";
    private bool _diverged;
    private bool _pendingSeparator;
    private bool _separatorTyped;
    private int _generation;
    private int _pumpRunning;
    private long _lastResyncTicks;

    public LiveFieldTyper(TypingService typing) => _typing = typing;

    public string TypedSoFar
    {
        get { lock (_gate) return _typed; }
    }

    public bool Diverged
    {
        get { lock (_gate) return _diverged; }
    }

    /// <summary>Raised when live append can no longer match the field — UI should Ctrl+A replace.</summary>
    public event Action<string>? ResyncNeeded;

    public void Reset()
    {
        Interlocked.Increment(ref _generation);
        lock (_gate)
        {
            _typed = "";
            _latest = "";
            _diverged = false;
            _pendingSeparator = false;
            _separatorTyped = false;
        }
        _typing.Abort();
    }

    /// <summary>
    /// The field already holds an earlier visit. The first new characters need a space
    /// in front so they append instead of gluing onto the previous sentence.
    /// </summary>
    public void ContinueAfterExistingField()
    {
        lock (_gate)
            _pendingSeparator = true;
    }

    /// <summary>
    /// How to correct the current sentence without selecting the whole field.
    /// Earlier lines and Enter keys the user pressed stay put.
    /// </summary>
    public (int DeleteCount, string TypeText, bool SeparatorTyped) PlanTailRewrite(string sessionText)
    {
        var session = sessionText ?? "";
        lock (_gate)
        {
            var typed = _typed;
            var common = 0;
            var limit = Math.Min(typed.Length, session.Length);
            while (common < limit && typed[common] == session[common])
                common++;

            var deleteCount = typed.Length - common;
            var typeText = common < session.Length ? session[common..] : "";
            if (common == 0 && (_separatorTyped || _pendingSeparator))
            {
                if (_separatorTyped)
                    deleteCount += 1;
                if (typeText.Length > 0 && !typeText.StartsWith(' '))
                    typeText = " " + typeText;
            }

            var separatorTyped = common > 0
                ? _separatorTyped
                : typeText.StartsWith(' ');
            return (deleteCount, typeText, separatorTyped);
        }
    }

    public void MarkTailRewritten(string sessionText, bool leadingSpace)
    {
        var session = sessionText ?? "";
        lock (_gate)
        {
            _typed = session;
            _latest = session;
            _diverged = false;
            _separatorTyped = leadingSpace;
            _pendingSeparator = false;
        }
    }

    public void OnTranscript(string fullText, OverlaySettings settings)
    {
        if (string.IsNullOrEmpty(fullText))
            return;

        bool needResync;
        string resyncText;
        lock (_gate)
        {
            _latest = fullText;
            needResync = _diverged;
            resyncText = _latest;
        }

        if (needResync)
            RequestResync(resyncText);
        else
            _ = PumpAsync(settings);
    }

    /// <summary>What to type after השהיה — append remainder, or replace the whole field.</summary>
    public LiveCatchUp CatchUp(string? fullTranscript)
    {
        var full = fullTranscript ?? "";
        string typed;
        bool diverged;
        lock (_gate)
        {
            typed = _typed;
            diverged = _diverged;
        }

        if (string.IsNullOrEmpty(full))
            return new LiveCatchUp("", ReplaceAll: false);

        if (!diverged && full.StartsWith(typed, StringComparison.Ordinal))
            return new LiveCatchUp(full[typed.Length..], ReplaceAll: false);

        // Partial revision / language-switch drift — field content no longer matches ASR.
        if (string.IsNullOrEmpty(typed))
            return new LiveCatchUp(full, ReplaceAll: false);

        return new LiveCatchUp(full, ReplaceAll: true);
    }

    private void RequestResync(string text)
    {
        if (string.IsNullOrEmpty(text))
            return;
        var now = Environment.TickCount64;
        var last = Interlocked.Read(ref _lastResyncTicks);
        // Throttle so Citrix is not flooded with Ctrl+A replaces mid-sentence.
        if (last != 0 && now - last < 600)
            return;
        if (Interlocked.CompareExchange(ref _lastResyncTicks, now, last) != last
            && last != 0 && now - last < 600)
            return;
        ResyncNeeded?.Invoke(text);
    }

    private async Task PumpAsync(OverlaySettings settings)
    {
        if (Interlocked.CompareExchange(ref _pumpRunning, 1, 0) != 0)
            return;

        var gen = Volatile.Read(ref _generation);
        try
        {
            while (gen == Volatile.Read(ref _generation))
            {
                string typed;
                string target;
                bool diverged;
                lock (_gate)
                {
                    typed = _typed;
                    target = _latest;
                    diverged = _diverged;
                }

                if (string.IsNullOrEmpty(target) || diverged)
                    break;

                if (target.StartsWith(typed, StringComparison.Ordinal))
                {
                    var delta = target[typed.Length..];
                    if (delta.Length == 0)
                        break;

                    var leadingSpace = false;
                    if (typed.Length == 0 && _pendingSeparator)
                    {
                        leadingSpace = true;
                        delta = " " + delta;
                    }

                    if (settings.CitrixMode && delta.Length > 48)
                        delta = delta[..48];

                    OverlayDebugLog.Write($"type delta chars={delta.Length} {OverlayDebugLog.Preview(delta, 80)}");

                    var typedOk = false;
                    for (var attempt = 0; attempt < 2 && !typedOk; attempt++)
                    {
                        try
                        {
                            await _typing.TypeDeltaAsync(delta, settings).ConfigureAwait(false);
                            typedOk = true;
                        }
                        catch (OperationCanceledException)
                        {
                            return;
                        }
                        catch
                        {
                            if (attempt == 0)
                                await Task.Delay(80).ConfigureAwait(false);
                        }
                    }

                    if (!typedOk)
                    {
                        lock (_gate)
                            _diverged = true;
                        RequestResync(target);
                        break;
                    }

                    if (gen != Volatile.Read(ref _generation))
                        return;

                    lock (_gate)
                    {
                        if (_typed == typed)
                        {
                            var stored = delta;
                            if (leadingSpace && stored.StartsWith(' '))
                                stored = stored[1..];
                            _typed = typed + stored;
                            if (leadingSpace)
                            {
                                _pendingSeparator = false;
                                _separatorTyped = true;
                            }
                        }
                    }
                    continue;
                }

                if (typed.StartsWith(target, StringComparison.Ordinal))
                {
                    OverlayDebugLog.Write("type wait: partial got shorter than what was already typed");
                    break;
                }

                OverlayDebugLog.Write(
                    $"type stopped: partial no longer continues the field. typed={OverlayDebugLog.Preview(typed, 80)} latest={OverlayDebugLog.Preview(target, 80)}");
                lock (_gate)
                    _diverged = true;
                RequestResync(target);
                break;
            }
        }
        finally
        {
            Volatile.Write(ref _pumpRunning, 0);

            if (gen == Volatile.Read(ref _generation))
            {
                string typed;
                string latest;
                bool diverged;
                lock (_gate)
                {
                    typed = _typed;
                    latest = _latest;
                    diverged = _diverged;
                }

                if (diverged)
                {
                    RequestResync(latest);
                }
                else if (latest.StartsWith(typed, StringComparison.Ordinal)
                         && latest.Length > typed.Length)
                {
                    _ = PumpAsync(settings);
                }
            }
        }
    }
}
