using System.IO;
using NAudio.CoreAudioApi;
using NAudio.Wave;

namespace QuickScribe.Overlay.Services;

/// <summary>Records 16 kHz mono PCM WAV and optionally streams raw PCM chunks.</summary>
internal sealed class WavRecorder : IDisposable
{
    private WaveInEvent? _waveIn;
    private WaveFileWriter? _writer;
    private string? _path;
    private DateTime _startedUtc;
    private bool _recording;
    private int _generation;
    private int _stoppedGeneration = -1;

    public bool IsRecording => _recording;
    public string? Path => _path;
    public double DurationSec => _recording
        ? (DateTime.UtcNow - _startedUtc).TotalSeconds
        : 0;

    public event Action<MicLevel>? LevelChanged;
    public event Action<byte[], int, int>? PcmAvailable;
    public event Action<Exception>? DeviceFault;
    public string DeviceLabel { get; private set; } = "";

    public void Start(int sampleRateHz = 16000)
    {
        if (_recording)
            return;

        if (WaveIn.DeviceCount <= 0)
            throw new MicAccessException("no_mic", MicMessages.NoDevice);

        _path = System.IO.Path.Combine(
            System.IO.Path.GetTempPath(),
            $"qs_medical_{DateTime.UtcNow:yyyyMMdd_HHmmss}_{Guid.NewGuid():N}.wav");

        var format = new WaveFormat(sampleRateHz, 16, 1);
        _waveIn = new WaveInEvent
        {
            WaveFormat = format,
            BufferMilliseconds = 50,
        };
        _writer = new WaveFileWriter(_path, format);
        _generation++;
        _waveIn.DataAvailable += OnData;
        _waveIn.RecordingStopped += (_, e) => OnStopped(_generation, e);
        try
        {
            _waveIn.StartRecording();
        }
        catch (Exception ex)
        {
            CleanupCapture();
            throw ex is MicAccessException ? ex : MicAccessException.FromOpen(ex);
        }
        _startedUtc = DateTime.UtcNow;
        _recording = true;
        DeviceLabel = DescribeInputDevice();
        OverlayDebugLog.Write(
            $"mic open device={DeviceLabel} rate={sampleRateHz} bufferMs=50 channels=1");
    }

    /// <summary>
    /// Open the default microphone again after it was unplugged. The wav file stays open.
    /// The old device is dropped without waiting: StopRecording can hang once the driver is gone.
    /// </summary>
    public bool TryReopen()
    {
        if (!_recording || _writer is null)
            return false;

        var generation = ++_generation;
        var old = _waveIn;
        _waveIn = null;
        if (old is not null)
        {
            old.DataAvailable -= OnData;
            Abandon(old);
        }

        if (!TryPickDevice(out var deviceNumber))
        {
            OverlayDebugLog.Write("mic reopen waiting: no capture device yet");
            return false;
        }

        try
        {
            var next = new WaveInEvent
            {
                DeviceNumber = deviceNumber,
                WaveFormat = _writer.WaveFormat,
                BufferMilliseconds = 50,
            };
            next.DataAvailable += OnData;
            next.RecordingStopped += (_, e) => OnStopped(generation, e);
            next.StartRecording();
            if (_stoppedGeneration == generation)
            {
                Abandon(next);
                return false;
            }
            _waveIn = next;
            DeviceLabel = DescribeInputDevice(deviceNumber);
            OverlayDebugLog.Write($"mic reopen device={DeviceLabel} number={deviceNumber}");
            return true;
        }
        catch (Exception ex)
        {
            OverlayDebugLog.Write($"mic reopen failed: {ex.GetType().Name}: {ex.Message}");
            return false;
        }
    }

    private static void Abandon(WaveInEvent old)
    {
        _ = Task.Run(() =>
        {
            try { old.StopRecording(); } catch { /* the driver is already gone */ }
            try { old.Dispose(); } catch { /* ignore */ }
        });
    }

    private static bool TryPickDevice(out int deviceNumber)
    {
        deviceNumber = 0;
        var count = 0;
        try { count = WaveIn.DeviceCount; } catch { return false; }
        if (count <= 0)
            return false;

        string? friendly = null;
        try
        {
            using var devices = new MMDeviceEnumerator();
            using var endpoint = devices.GetDefaultAudioEndpoint(DataFlow.Capture, Role.Console);
            if (endpoint.State == DeviceState.Active)
                friendly = endpoint.FriendlyName;
        }
        catch
        {
            friendly = null;
        }

        if (!string.IsNullOrWhiteSpace(friendly))
        {
            for (var i = 0; i < count; i++)
            {
                string name;
                try { name = WaveIn.GetCapabilities(i).ProductName ?? ""; }
                catch { continue; }
                if (NamesMatch(friendly, name))
                {
                    deviceNumber = i;
                    return true;
                }
            }
        }

        deviceNumber = 0;
        return true;
    }

    private static bool NamesMatch(string friendly, string product)
    {
        friendly = friendly.Trim();
        product = product.Trim();
        if (friendly.Length == 0 || product.Length == 0)
            return false;
        return friendly.StartsWith(product, StringComparison.OrdinalIgnoreCase)
            || product.StartsWith(friendly, StringComparison.OrdinalIgnoreCase)
            || friendly.Contains(product, StringComparison.OrdinalIgnoreCase);
    }

    public string Stop()
    {
        if (!_recording)
            throw new InvalidOperationException("not_recording");

        _recording = false;
        try
        {
            _waveIn?.StopRecording();
        }
        catch
        {
            // ignore stop races
        }

        CleanupCapture();

        return _path ?? throw new InvalidOperationException("missing_path");
    }

    private void OnStopped(int generation, StoppedEventArgs e)
    {
        if (generation != _generation || !_recording)
            return;
        _stoppedGeneration = generation;
        _waveIn = null;
        var error = e.Exception ?? new InvalidOperationException("capture_stopped");
        try { DeviceFault?.Invoke(error); }
        catch { /* the visit decides what to show */ }
    }

    private void CleanupCapture()
    {
        _waveIn?.Dispose();
        _waveIn = null;
        _writer?.Dispose();
        _writer = null;
    }

    private static string DescribeInputDevice(int deviceNumber = 0)
    {
        try
        {
            if (WaveIn.DeviceCount <= 0)
                return "none";
            var index = deviceNumber >= 0 && deviceNumber < WaveIn.DeviceCount ? deviceNumber : 0;
            var name = WaveIn.GetCapabilities(index).ProductName;
            return string.IsNullOrWhiteSpace(name) ? "default" : name.Trim();
        }
        catch
        {
            return "default";
        }
    }

    public void Dispose()
    {
        try
        {
            if (_recording)
                Stop();
        }
        catch
        {
            // ignore
        }

        _waveIn?.Dispose();
        _writer?.Dispose();
        if (!string.IsNullOrEmpty(_path) && File.Exists(_path))
        {
            try { File.Delete(_path); } catch { /* ignore */ }
        }
    }

    private void OnData(object? sender, WaveInEventArgs e)
    {
        if (e.BytesRecorded <= 0)
            return;

        Measure(e.Buffer, e.BytesRecorded, out var rawPeak, out var rawRms);
        SpeechGain.Apply(e.Buffer, 0, e.BytesRecorded, rawRms, rawPeak);

        if (_writer is not null)
            _writer.Write(e.Buffer, 0, e.BytesRecorded);

        try
        {
            PcmAvailable?.Invoke(e.Buffer, 0, e.BytesRecorded);
        }
        catch
        {
            // ignore stream consumer errors
        }

        Measure(e.Buffer, e.BytesRecorded, out var peak, out var rms);
        LevelChanged?.Invoke(new MicLevel(peak, rms));
    }

    private static void Measure(byte[] buffer, int count, out float peak, out float rms)
    {
        short peakAbs = 0;
        double sum = 0;
        var samples = 0;
        for (var i = 0; i + 1 < count; i += 2)
        {
            var sample = (short)(buffer[i] | (buffer[i + 1] << 8));
            var abs = sample == short.MinValue ? short.MaxValue : Math.Abs(sample);
            if (abs > peakAbs)
                peakAbs = (short)abs;
            sum += sample * (double)sample;
            samples++;
        }
        peak = samples == 0 ? 0f : peakAbs / 32768f;
        rms = samples == 0 ? 0f : (float)(Math.Sqrt(sum / samples) / 32768d);
    }
}

internal readonly record struct MicLevel(float Peak, float Rms);
