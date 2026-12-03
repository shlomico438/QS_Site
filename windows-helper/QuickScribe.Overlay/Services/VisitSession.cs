using System.IO;

namespace QuickScribe.Overlay.Services;

internal sealed class VisitSession
{
    private readonly MedicalApiClient _api;
    private readonly Func<string> _tokenProvider;
    private readonly Func<string> _apiBaseProvider;
    private readonly Func<string> _languageProvider;
    private WavRecorder? _recorder;
    private MedicalLiveStream? _stream;
    private UploadSession? _upload;
    private DateTime _startedUtc;
    private MicSilenceWatch? _micWatch;
    private readonly MicEventReporter _micEvents;
    private string? _micHold;
    private Action<string>? _status;
    private int _resumeBusy;

    public bool IsRecording => _recorder?.IsRecording == true;
    public VisitResult? LastResult { get; private set; }
    public event Action<float>? LevelChanged;
    public event Action<string>? LiveTranscriptChanged;

    public VisitSession(
        MedicalApiClient api,
        Func<string> tokenProvider,
        Func<string> apiBaseProvider,
        Func<string>? languageProvider = null)
    {
        _api = api;
        _tokenProvider = tokenProvider;
        _apiBaseProvider = apiBaseProvider;
        _languageProvider = languageProvider ?? (() => "he-IL");
        _micEvents = new MicEventReporter(api);
    }

    private void ShowStatus(Action<string> status, string text)
    {
        if (_micHold is not null)
            return;
        status(text);
    }

    private void StopMicWatch()
    {
        try { _micWatch?.Stop(); } catch { /* ignore */ }
        try { _micWatch?.Dispose(); } catch { /* ignore */ }
        _micWatch = null;
    }

    public async Task StartAsync(Action<string> status, CancellationToken ct = default)
    {
        if (IsRecording)
            return;

        // Mic first — doctor can speak immediately. Live Socket.IO + S3 sign run in parallel.
        _status = status;
        ShowStatus(status, "מקליט…");
        var stream = new MedicalLiveStream(_tokenProvider, _apiBaseProvider);
        WireStream(stream);
        _stream = stream;

        _micWatch = new MicSilenceWatch(
            (cause, phase, message) =>
            {
                _micHold = message;
                OverlayDebugLog.Write($"mic problem cause={cause} phase={phase}");
                status(message);
                _micEvents.Report(cause, phase);
            },
            () =>
            {
                if (_micHold is null)
                    return;
                _micHold = null;
                _micEvents.MarkRecovered();
                if (IsRecording)
                    status("מקליט · תמלול חי");
            },
            () =>
            {
                var opened = false;
                try { opened = _recorder?.TryReopen() == true; }
                catch (Exception ex)
                {
                    OverlayDebugLog.Write($"mic reopen threw: {ex.GetType().Name}: {ex.Message}");
                }
                if (opened)
                {
                    _micWatch?.NoteReopened();
                    RequestLiveResume();
                }
            });

        _recorder = new WavRecorder();
        _recorder.LevelChanged += level =>
        {
            LevelChanged?.Invoke(level.Peak);
            if (level.Peak >= 0.04f || level.Rms >= 0.02f)
                _stream?.NoteSpeech();
            _micWatch?.NoteSample(level.Peak, level.Rms);
        };
        _recorder.DeviceFault += ex =>
        {
            OverlayDebugLog.Write($"mic fault: {ex.GetType().Name}: {ex.Message}");
            _micWatch?.NoteDeviceFault();
        };
        _recorder.PcmAvailable += (buf, offset, count) =>
        {
            // Stream buffers PCM until AWS ready, then flushes — keeps opening words.
            _stream?.SendPcm(buf, offset, count);
        };
        try
        {
            _recorder.Start(16000);
        }
        catch (MicAccessException ex)
        {
            OverlayDebugLog.Write($"mic open failed cause={ex.Cause}: {ex.Message}");
            _micEvents.SetDevice(_recorder.DeviceLabel);
            if (!string.IsNullOrEmpty(ex.Cause))
                _micEvents.Report(ex.Cause, "start");
            try { _recorder.Dispose(); } catch { /* ignore */ }
            _recorder = null;
            try { stream.Dispose(); } catch { /* ignore */ }
            _stream = null;
            StopMicWatch();
            throw;
        }
        _micEvents.SetDevice(_recorder.DeviceLabel);
        _micWatch.Start();
        _startedUtc = DateTime.UtcNow;

        // Backup upload sign (for archive fallback) — do not block the mic.
        _ = Task.Run(async () =>
        {
            try
            {
                await _api.EnsureConfigAsync(ct).ConfigureAwait(false);
                _upload = await _api.SignUploadAsync(
                        $"medical_win_{DateTime.UtcNow:yyyyMMdd_HHmmss}.wav",
                        "audio/wav",
                        ct)
                    .ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                OverlayDebugLog.Write($"upload sign failed: {ex.GetType().Name}: {ex.Message}");
            }
        }, ct);

        // Live ASR connect in background; PCM is already buffering into the stream.
        _ = Task.Run(async () =>
        {
            try
            {
                ShowStatus(status, "מקליט · מתחבר לתמלול חי…");
                var language = OverlaySettings.NormalizeLanguage(_languageProvider());
                OverlayDebugLog.Write($"live start language={language} identify_multiple=false");
                await stream.StartAsync(16000, language, ct).ConfigureAwait(false);
                if (ReferenceEquals(_stream, stream))
                    ShowStatus(status, "מקליט · תמלול חי");
            }
            catch (Exception ex)
            {
                OverlayDebugLog.Write($"live start failed: {ex.Message}");
                if (ReferenceEquals(_stream, stream))
                {
                    try { stream.Dispose(); } catch { /* ignore */ }
                    _stream = null;
                    ShowStatus(status, "מקליט · תמלול אחרי השהיה");
                }
                System.Diagnostics.Debug.WriteLine($"live stream skipped: {ex.Message}");
            }
        }, ct);

        // Return as soon as the mic is open so the UI flips to «השהיה» immediately.
        await Task.CompletedTask.ConfigureAwait(false);
    }

    private void WireStream(MedicalLiveStream stream)
    {
        stream.PartialChanged += text =>
        {
            if (!ReferenceEquals(_stream, stream))
                return;
            LiveTranscriptChanged?.Invoke(text);
        };
        stream.StatusChanged += s =>
        {
            if (!ReferenceEquals(_stream, stream) || _status is null)
                return;
            if (s.StartsWith("error:", StringComparison.OrdinalIgnoreCase))
                ShowStatus(_status, $"תמלול חי נכשל ({s[6..]}) — ממשיכים מההקלטה");
            else if (s is "ready" or "מקליט (תמלול חי)")
                ShowStatus(_status, "מקליט · תמלול חי");
        };
    }

    /// <summary>
    /// The microphone is back. The AWS session from before the unplug does not
    /// resume on its own, so start a new one that keeps the text already heard.
    /// </summary>
    private void RequestLiveResume()
    {
        if (Interlocked.Exchange(ref _resumeBusy, 1) == 1)
            return;
        _ = Task.Run(async () =>
        {
            try
            {
                await ResumeLiveAsync().ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                OverlayDebugLog.Write($"live resume failed: {ex.GetType().Name}: {ex.Message}");
                if (_status is not null)
                    ShowStatus(_status, "מקליט · תמלול אחרי השהיה");
            }
            finally
            {
                Interlocked.Exchange(ref _resumeBusy, 0);
            }
        });
    }

    private async Task ResumeLiveAsync()
    {
        if (!IsRecording || _status is null)
            return;
        var previous = _stream;
        var prefix = (previous?.Transcript ?? "").Trim();
        var stream = new MedicalLiveStream(_tokenProvider, _apiBaseProvider);
        WireStream(stream);
        stream.BeginBuffering();
        _stream = stream;
        try { previous?.Dispose(); } catch { /* the old socket is done */ }
        OverlayDebugLog.Write($"live resume prefixChars={prefix.Length}");
        ShowStatus(_status, "מקליט · מתחבר לתמלול חי…");
        try
        {
            var language = OverlaySettings.NormalizeLanguage(_languageProvider());
            await stream.StartAsync(16000, language, CancellationToken.None, prefix).ConfigureAwait(false);
            if (ReferenceEquals(_stream, stream))
                ShowStatus(_status, "מקליט · תמלול חי");
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"live resume start failed: {ex.Message}");
            if (ReferenceEquals(_stream, stream))
            {
                try { stream.Dispose(); } catch { /* ignore */ }
                _stream = null;
                ShowStatus(_status, "מקליט · תמלול אחרי השהיה");
            }
        }
    }

    /// <summary>Stop mic; prefer live transcript, else archive + gaps fallback.</summary>
    public async Task<string> StopAndTranscribeAsync(Action<string> status, CancellationToken ct = default)
    {
        if (_recorder is null)
            throw new InvalidOperationException("אין הקלטה פעילה");

        _micHold = null;
        StopMicWatch();
        status("עוצר הקלטה…");
        var path = _recorder.Stop();
        var durationSec = Math.Max(0.25, (DateTime.UtcNow - _startedUtc).TotalSeconds);
        var durationMs = (int)Math.Round(durationSec * 1000);

        // Give a brief moment if live / upload sign was still connecting.
        if (_stream is null || _upload is null)
            await Task.Delay(400, ct).ConfigureAwait(false);

        string transcript = "";
        var usedLive = false;
        long wavBytes = 0;
        try { wavBytes = new FileInfo(path).Length; } catch { /* ignore */ }
        OverlayDebugLog.Write($"pause file bytes={wavBytes} durationMs={durationMs} stream={( _stream is null ? "none" : "open")}");
        try
        {
            var stream = _stream;
            if (stream is not null)
            {
                status("סוגר תמלול חי…");
                try
                {
                    var (liveText, failed) = await stream.StopAsync(ct).ConfigureAwait(false);
                    transcript = (liveText ?? "").Trim();
                    var stale = stream.LiveTextStale;
                    usedLive = !failed && !string.IsNullOrWhiteSpace(transcript) && !stale;
                    OverlayDebugLog.Write(
                        $"pause live failed={failed} stale={stale} chars={transcript.Length} " +
                        (usedLive ? "kept live text, skipped recording transcribe. " : "will upload recording. ") +
                        stream.MicTrace() + " " +
                        OverlayDebugLog.Preview(transcript));
                }
                catch (Exception ex)
                {
                    usedLive = false;
                    OverlayDebugLog.Write($"pause live threw: {ex.GetType().Name}: {ex.Message}");
                }
            }

            if (!usedLive)
            {
                OverlayDebugLog.Write("pause fallback: uploading the recording for a full transcript");
                var upload = _upload;
                if (upload is null)
                {
                    status("מכין העלאה…");
                    try
                    {
                        await _api.EnsureConfigAsync(ct).ConfigureAwait(false);
                        upload = await _api.SignUploadAsync(
                                $"medical_win_{DateTime.UtcNow:yyyyMMdd_HHmmss}.wav",
                                "audio/wav",
                                ct)
                            .ConfigureAwait(false);
                        _upload = upload;
                    }
                    catch (Exception ex)
                    {
                        throw new InvalidOperationException($"אין גיבוי הקלטה: {ex.Message}", ex);
                    }
                }

                status("מעלה הקלטה…");
                await _api.ArchiveRecordingAsync(upload, path, "audio/wav", ct).ConfigureAwait(false);
                status("מתמלל מההקלטה…");
                transcript = await _api.RecoverFullTranscriptAsync(
                        upload,
                        durationMs,
                        _languageProvider(),
                        ct)
                    .ConfigureAwait(false);
            }

            transcript = (transcript ?? "").Trim();
            LastResult = new VisitResult { CorrectedTranscript = transcript };
            var stampUpload = _upload;
            if (stampUpload is null)
            {
                for (var i = 0; i < 6 && _upload is null; i++)
                    await Task.Delay(250, ct).ConfigureAwait(false);
                stampUpload = _upload;
            }
            if (stampUpload is not null)
                _ = _api.StampJobAccountAsync(stampUpload, durationSec);
            else
                OverlayDebugLog.Write("job stamp skipped: no job id yet");
            status(usedLive ? "מוכן · תמלול חי" : "מוכן");
            return transcript;
        }
        finally
        {
            try { _stream?.Dispose(); } catch { /* ignore */ }
            _stream = null;
            try
            {
                if (File.Exists(path))
                    File.Delete(path);
            }
            catch
            {
                // ignore
            }
            _recorder.Dispose();
            _recorder = null;
            _upload = null;
        }
    }

    public void CancelSoft()
    {
        _micHold = null;
        StopMicWatch();
        try { _stream?.Dispose(); } catch { /* ignore */ }
        _stream = null;
        try { _recorder?.Dispose(); } catch { /* ignore */ }
        _recorder = null;
        _upload = null;
    }
}
