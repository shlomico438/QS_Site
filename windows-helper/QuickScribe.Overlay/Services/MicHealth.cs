using NAudio.CoreAudioApi;
using NAudio.CoreAudioApi.Interfaces;
using NAudio.Wave;

namespace QuickScribe.Overlay.Services;

/// <summary>Microphone could not be opened. Message is the Hebrew text shown to the doctor.</summary>
internal sealed class MicAccessException : InvalidOperationException
{
    public string Cause { get; }

    public MicAccessException(string cause, string message)
        : base(message)
    {
        Cause = cause;
    }

    public static MicAccessException FromOpen(Exception ex)
    {
        var text = ex.ToString();
        if (Has(text, "NoDriver", "BadDeviceId", "NODRIVER", "BADDEVICEID", "device not found", "No recording device"))
            return new MicAccessException("no_mic", MicMessages.NoDevice);
        if (Has(text, "AlreadyAllocated", "ALLOCATED", "in use", "busy"))
            return new MicAccessException("busy", MicMessages.Busy);
        if (Has(text, "Access is denied", "denied by system", "privacy", "Unauthorized", "0x80070005"))
            return new MicAccessException("os_block", MicMessages.OsBlock);
        return new MicAccessException("", MicMessages.DeviceFailed);
    }

    private static bool Has(string text, params string[] parts)
    {
        foreach (var part in parts)
        {
            if (text.Contains(part, StringComparison.OrdinalIgnoreCase))
                return true;
        }
        return false;
    }
}

internal static class MicMessages
{
    public const string NoDevice = "לא נמצא מיקרופון. חברו או הפעילו מיקרופון ונסו שוב.";
    public const string OsBlock = "Windows חוסם את המיקרופון. פתחו הגדרות ← פרטיות ואבטחה ← מיקרופון, ואפשרו גישה וגם ליישומי שולחן העבודה.";
    public const string Busy = "המיקרופון תפוס. סגרו Zoom, Teams או תוכנה אחרת שמשתמשת בו, ואז נסו שוב.";
    public const string DeviceFailed = "לא ניתן לפתוח את המיקרופון. בדקו שהוא מחובר ונסו שוב.";
    public const string HardwareMute = "המיקרופון מושתק במערכת או בכפתור השתקה. בטלו את ההשתקה במקש המיקרופון או בהגדרות הקול.";
    public const string DeadDevice = "אין שמע מהמיקרופון. בדקו שהוא מחובר ושאינו מושתק.";
    public const string Cutoff = "הקול נקטע באמצע ההקלטה. בדקו שהמיקרופון לא מושתק.";
    public const string LowLevel = "עוצמת המיקרופון נמוכה מאוד כבר חצי דקה. התקרבו למיקרופון או הגבירו את עוצמת הקלט.";
}

/// <summary>
/// Same silence, mute, and dropout checks as the medical site.
/// Samples arrive from the mic thread; the timer decides when to warn.
/// </summary>
internal sealed class MicSilenceWatch : IDisposable
{
    private const double SilenceLevel = 0.0001;
    private const double QuietRms = 0.008;
    private const double SpeechRms = 0.02;
    private const int StartupZeroMs = 8000;
    private const int StartupMinSamples = 40;
    private const int WaitMeterMs = 8000;
    private const int CutoffZeroMs = 8000;
    private const int CutoffMinSamples = 40;
    private const int MeterFreezeMs = 12000;
    private const int DeviceGoneMs = 2000;
    private const int HwMuteMs = 8000;
    private const int LowMs = 30000;

    private readonly object _gate = new();
    private readonly Timer _timer;
    private readonly Action<string, string, string> _onProblem;
    private readonly Action _onRecovered;
    private readonly Action? _onDeviceBack;
    private MMDeviceEnumerator? _devices;
    private MMDevice? _endpoint;
    private bool _running;
    private bool _startup = true;
    private bool _cutoffNotified;
    private bool _lowNotified;
    private bool _problemShown;
    private long _startedAt;
    private long _mutedSince;
    private long _startupZeroSince;
    private int _startupZeroSamples;
    private long _zeroSince;
    private int _zeroSamples;
    private long _lowSince;
    private int _ticks;
    private int _lastTicks;
    private long _lastTickChangeAt;
    private float _rms;
    private float _peak;
    private bool _sampleValid;
    private bool _deviceMissing;
    private long _deviceGoneSince;
    private bool _captureDead;
    private bool _sawGap;
    private long _faultAt;
    private long _arrivedAt;
    private long _backSince;
    private long _lastReopenRequest;
    private EndpointNotifications? _notes;

    public MicSilenceWatch(
        Action<string, string, string> onProblem,
        Action onRecovered,
        Action? onDeviceBack = null)
    {
        _onProblem = onProblem;
        _onRecovered = onRecovered;
        _onDeviceBack = onDeviceBack;
        _timer = new Timer(_ => Tick(), null, Timeout.Infinite, Timeout.Infinite);
    }

    public void Start()
    {
        lock (_gate)
        {
            _running = true;
            _startup = true;
            _cutoffNotified = false;
            _lowNotified = false;
            _problemShown = false;
            _startedAt = Environment.TickCount64;
            _mutedSince = 0;
            _startupZeroSince = 0;
            _startupZeroSamples = 0;
            _zeroSince = 0;
            _zeroSamples = 0;
            _lowSince = 0;
            _ticks = 0;
            _lastTicks = 0;
            _lastTickChangeAt = _startedAt;
            _sampleValid = false;
            _sawGap = false;
            _faultAt = 0;
            _arrivedAt = 0;
            _backSince = 0;
        }
        try
        {
            _devices ??= new MMDeviceEnumerator();
            _notes ??= new EndpointNotifications(NoteDeviceArrived);
            _devices.RegisterEndpointNotificationCallback(_notes);
        }
        catch
        {
            // Polling still notices the microphone leaving and coming back.
        }
        _timer.Change(100, 100);
    }

    public void NoteSample(float peak, float rms)
    {
        lock (_gate)
        {
            if (!_running)
                return;
            _peak = peak;
            _rms = rms;
            _sampleValid = true;
            _ticks++;
        }
    }

    public void NoteDeviceFault()
    {
        lock (_gate)
        {
            if (!_running || _cutoffNotified)
                return;
            _cutoffNotified = true;
            _problemShown = true;
            _startup = false;
            _captureDead = true;
            _faultAt = Environment.TickCount64;
            _arrivedAt = 0;
            _backSince = 0;
            _sawGap = false;
        }
        _onProblem("device_lost", "recording", MicMessages.Cutoff);
    }

    /// <summary>The capture device is open again. Drop the warning the way the site does.</summary>
    public void NoteReopened()
    {
        var recovered = false;
        lock (_gate)
        {
            var now = Environment.TickCount64;
            _deviceMissing = false;
            _deviceGoneSince = 0;
            _captureDead = false;
            _startup = false;
            _sampleValid = false;
            _ticks = 0;
            _lastTicks = 0;
            _lastTickChangeAt = now;
            _zeroSince = 0;
            _zeroSamples = 0;
            _lowSince = 0;
            _mutedSince = 0;
            _cutoffNotified = false;
            _lowNotified = false;
            if (_problemShown)
            {
                _problemShown = false;
                recovered = true;
            }
        }
        if (recovered)
            _onRecovered();
    }

    public void Stop()
    {
        _timer.Change(Timeout.Infinite, Timeout.Infinite);
        lock (_gate)
            _running = false;
    }

    public void Dispose()
    {
        Stop();
        _timer.Dispose();
        try
        {
            if (_devices is not null && _notes is not null)
                _devices.UnregisterEndpointNotificationCallback(_notes);
        }
        catch { /* ignore */ }
        _notes = null;
        try { _endpoint?.Dispose(); } catch { /* ignore */ }
        try { _devices?.Dispose(); } catch { /* ignore */ }
        _endpoint = null;
        _devices = null;
    }

    private void NoteDeviceArrived()
    {
        lock (_gate)
        {
            if (!_running || _faultAt == 0)
                return;
            if (Environment.TickCount64 - _faultAt < 700)
                return;
            _arrivedAt = Environment.TickCount64;
            _sawGap = true;
        }
    }

    private void Tick()
    {
        string? cause = null;
        string? phase = null;
        string? message = null;
        var recovered = false;
        var requestReopen = false;
        var muted = ReadHardwareMute();
        var deviceGone = CaptureEndpointMissing();
        try { if (WaveIn.DeviceCount <= 0) deviceGone = true; } catch { /* keep watching */ }

        lock (_gate)
        {
            if (!_running)
                return;
            var now = Environment.TickCount64;
            if (deviceGone)
            {
                if (_deviceGoneSince == 0)
                    _deviceGoneSince = now;
                if (now - _deviceGoneSince >= DeviceGoneMs)
                    _sawGap = true;
                _deviceMissing = true;
                _backSince = 0;
            }
            else
            {
                _deviceGoneSince = 0;
                var cameBack = _captureDead && _sawGap;
                if (cameBack)
                {
                    if (_backSince == 0)
                        _backSince = now;
                    if (now - _backSince >= 600 && now - _lastReopenRequest >= 1000)
                    {
                        _lastReopenRequest = now;
                        requestReopen = true;
                    }
                }
                else
                {
                    _backSince = 0;
                }
            }

            var deviceLost = _deviceGoneSince != 0 && now - _deviceGoneSince >= DeviceGoneMs;
            if (deviceLost && _ticks > 0)
            {
                if (!_cutoffNotified)
                {
                    _cutoffNotified = true;
                    _problemShown = true;
                    _captureDead = true;
                    if (_faultAt == 0)
                        _faultAt = now;
                    _startup = false;
                    cause = "device_lost";
                    phase = "recording";
                    message = MicMessages.Cutoff;
                }
            }
            else if (_startup)
            {
                var audible = _sampleValid && Math.Max(_peak, _rms) >= SilenceLevel;
                if (muted && !audible)
                {
                    if (_mutedSince == 0)
                        _mutedSince = now;
                    if (now - _mutedSince >= HwMuteMs)
                    {
                        _cutoffNotified = true;
                        _problemShown = true;
                        EnterHealth(now);
                        cause = "hw_mute";
                        phase = "start";
                        message = MicMessages.HardwareMute;
                    }
                }
                else
                {
                    _mutedSince = 0;
                    if (!_sampleValid)
                    {
                        if (now - _startedAt > WaitMeterMs)
                            EnterHealth(now);
                    }
                    else if (Math.Max(_peak, _rms) >= SilenceLevel)
                    {
                        EnterHealth(now);
                    }
                    else
                    {
                        if (_startupZeroSince == 0)
                            _startupZeroSince = now;
                        _startupZeroSamples++;
                        if (_startupZeroSamples >= StartupMinSamples && now - _startupZeroSince >= StartupZeroMs)
                        {
                            _cutoffNotified = true;
                            _problemShown = true;
                            EnterHealth(now);
                            cause = "dead_device";
                            phase = "start";
                            message = MicMessages.DeadDevice;
                        }
                    }
                }
            }
            else
            {
                var fresh = _sampleValid && _ticks != _lastTicks;
                if (_ticks < _lastTicks)
                {
                    _lastTicks = _ticks;
                    _lastTickChangeAt = now;
                }
                else if (_ticks > _lastTicks)
                {
                    _lastTicks = _ticks;
                    _lastTickChangeAt = now;
                }
                else if (
                    _lastTicks > 0
                    && _sampleValid
                    && now - _lastTickChangeAt >= MeterFreezeMs
                    && !_cutoffNotified)
                {
                    _cutoffNotified = true;
                    _problemShown = true;
                    _captureDead = true;
                    if (_faultAt == 0)
                        _faultAt = now;
                    _lowSince = 0;
                    cause = "dead_device";
                    phase = "recording";
                    message = MicMessages.Cutoff;
                }

                if (message is null && muted && !(_sampleValid && Math.Max(_peak, _rms) >= SilenceLevel))
                {
                    if (_mutedSince == 0)
                        _mutedSince = now;
                    if (now - _mutedSince >= HwMuteMs && !_cutoffNotified)
                    {
                        _cutoffNotified = true;
                        _problemShown = true;
                        _lowSince = 0;
                        cause = "hw_mute";
                        phase = "recording";
                        message = MicMessages.Cutoff;
                    }
                }
                else if (message is null && !muted)
                {
                    _mutedSince = 0;
                    if (fresh)
                    {
                        if (_rms >= SpeechRms && !_captureDead && !_deviceMissing)
                        {
                            _zeroSince = 0;
                            _zeroSamples = 0;
                            _lowSince = 0;
                            _cutoffNotified = false;
                            _lowNotified = false;
                            if (_problemShown)
                            {
                                _problemShown = false;
                                recovered = true;
                            }
                        }
                        else if (_rms < SilenceLevel)
                        {
                            _lowSince = 0;
                            _lowNotified = false;
                            if (_zeroSince == 0)
                                _zeroSince = now;
                            _zeroSamples++;
                            if (!_cutoffNotified && _zeroSamples >= CutoffMinSamples && now - _zeroSince >= CutoffZeroMs)
                            {
                                _cutoffNotified = true;
                                _problemShown = true;
                                _captureDead = true;
                                if (_faultAt == 0)
                                    _faultAt = now;
                                cause = "dead_device";
                                phase = "recording";
                                message = MicMessages.Cutoff;
                            }
                        }
                        else
                        {
                            _zeroSince = 0;
                            _zeroSamples = 0;
                            if (_rms < QuietRms)
                            {
                                if (_lowSince == 0)
                                    _lowSince = now;
                                if (!_lowNotified && !_cutoffNotified && now - _lowSince >= LowMs)
                                {
                                    _lowNotified = true;
                                    _problemShown = true;
                                    cause = "too_quiet";
                                    phase = "recording";
                                    message = MicMessages.LowLevel;
                                }
                            }
                            else
                            {
                                _lowSince = 0;
                                _lowNotified = false;
                            }
                        }
                    }
                }
            }
        }

        if (message is not null && cause is not null && phase is not null)
            _onProblem(cause, phase, message);
        else if (recovered)
            _onRecovered();
        if (requestReopen)
            _onDeviceBack?.Invoke();
    }

    private void EnterHealth(long now)
    {
        _startup = false;
        _lastTickChangeAt = now;
        _lastTicks = _ticks;
        _zeroSince = 0;
        _zeroSamples = 0;
        _lowSince = 0;
        _mutedSince = 0;
        _startupZeroSince = 0;
        _startupZeroSamples = 0;
    }

    private bool CaptureEndpointMissing()
    {
        try
        {
            _devices ??= new MMDeviceEnumerator();
            if (_endpoint is null || _endpoint.State != DeviceState.Active)
            {
                try { _endpoint?.Dispose(); } catch { /* ignore */ }
                _endpoint = _devices.GetDefaultAudioEndpoint(DataFlow.Capture, Role.Console);
            }
            return _endpoint.State != DeviceState.Active;
        }
        catch
        {
            try { _endpoint?.Dispose(); } catch { /* ignore */ }
            _endpoint = null;
            return true;
        }
    }

    private bool ReadHardwareMute()
    {
        try
        {
            _devices ??= new MMDeviceEnumerator();
            if (_endpoint is null || _endpoint.State != DeviceState.Active)
            {
                try { _endpoint?.Dispose(); } catch { /* ignore */ }
                _endpoint = _devices.GetDefaultAudioEndpoint(DataFlow.Capture, Role.Console);
            }
            return _endpoint.AudioEndpointVolume.Mute;
        }
        catch
        {
            try { _endpoint?.Dispose(); } catch { /* ignore */ }
            _endpoint = null;
            return false;
        }
    }

    private sealed class EndpointNotifications : IMMNotificationClient
    {
        private readonly Action _arrived;

        public EndpointNotifications(Action arrived) => _arrived = arrived;

        public void OnDeviceStateChanged(string deviceId, DeviceState newState)
        {
            if (newState == DeviceState.Active)
                _arrived();
        }

        public void OnDeviceAdded(string pwstrDeviceId) => _arrived();

        public void OnDeviceRemoved(string deviceId)
        {
        }

        public void OnDefaultDeviceChanged(DataFlow flow, Role role, string defaultDeviceId)
        {
        }

        public void OnPropertyValueChanged(string pwstrDeviceId, PropertyKey key)
        {
        }
    }
}

/// <summary>Posts the same mic-event rows the site records, without blocking the recording.</summary>
internal sealed class MicEventReporter
{
    private static readonly string SessionId = Guid.NewGuid().ToString("N");
    private static readonly HashSet<string> Allowed = new(StringComparer.Ordinal)
    {
        "no_mic", "os_block", "busy", "hw_mute", "dead_device", "device_lost", "too_quiet",
    };

    private readonly MedicalApiClient _api;
    private readonly object _gate = new();
    private readonly Dictionary<string, Episode> _open = new();
    private string? _deviceLabel;

    public MicEventReporter(MedicalApiClient api) => _api = api;

    public void SetDevice(string? label) => _deviceLabel = string.IsNullOrWhiteSpace(label) ? null : label.Trim();

    public void Report(string cause, string phase)
    {
        if (!Allowed.Contains(cause) || phase is not ("start" or "recording"))
            return;
        var now = Environment.TickCount64;
        lock (_gate)
        {
            if (Open(cause, now) is not null)
                return;
            if (phase == "recording" && cause is "hw_mute" or "dead_device" or "too_quiet")
            {
                if (Open("device_lost", now) is not null)
                    return;
                _ = Task.Run(async () =>
                {
                    await Task.Delay(1200).ConfigureAwait(false);
                    lock (_gate)
                    {
                        if (Open("device_lost", Environment.TickCount64) is not null)
                            return;
                        if (Open(cause, Environment.TickCount64) is not null)
                            return;
                        Commit(cause, phase);
                    }
                });
                return;
            }
            Commit(cause, phase);
        }
    }

    public void MarkRecovered()
    {
        List<Episode>? done = null;
        lock (_gate)
        {
            var now = Environment.TickCount64;
            foreach (var episode in _open.Values)
            {
                if (episode.Recovered || episode.Phase != "recording")
                    continue;
                episode.Recovered = true;
                episode.RecoverySeconds = Math.Max(0, (int)((now - episode.StartedAt) / 1000));
                (done ??= new List<Episode>()).Add(episode);
            }
        }
        if (done is null)
            return;
        foreach (var episode in done)
            PostRecovery(episode);
    }

    private Episode? Open(string cause, long now)
    {
        if (!_open.TryGetValue(cause, out var episode) || episode.Recovered)
            return null;
        if (now - episode.StartedAt >= 5 * 60 * 1000)
            return null;
        return episode;
    }

    private void Commit(string cause, string phase)
    {
        var episode = new Episode(phase, Environment.TickCount64);
        _open[cause] = episode;
        var label = _deviceLabel;
        _ = Task.Run(async () =>
        {
            var id = await _api.ReportMicEventAsync(cause, phase, label, SessionId).ConfigureAwait(false);
            if (string.IsNullOrEmpty(id))
                return;
            lock (_gate)
            {
                if (!ReferenceEquals(_open.GetValueOrDefault(cause), episode))
                    return;
                episode.Id = id;
                if (episode.Recovered)
                    PostRecovery(episode);
            }
        });
    }

    private void PostRecovery(Episode episode)
    {
        if (string.IsNullOrEmpty(episode.Id) || episode.RecoverySent)
            return;
        episode.RecoverySent = true;
        var id = episode.Id;
        var seconds = episode.RecoverySeconds;
        _ = _api.ReportMicRecoveryAsync(id, seconds);
    }

    private sealed class Episode
    {
        public Episode(string phase, long startedAt)
        {
            Phase = phase;
            StartedAt = startedAt;
        }

        public string Phase { get; }
        public long StartedAt { get; }
        public string Id { get; set; } = "";
        public bool Recovered { get; set; }
        public bool RecoverySent { get; set; }
        public int RecoverySeconds { get; set; }
    }
}
