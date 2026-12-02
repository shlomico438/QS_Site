using System.IO;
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

    public bool IsRecording => _recording;
    public string? Path => _path;
    public double DurationSec => _recording
        ? (DateTime.UtcNow - _startedUtc).TotalSeconds
        : 0;

    public event Action<float>? LevelChanged;
    public event Action<byte[], int, int>? PcmAvailable;

    public void Start(int sampleRateHz = 16000)
    {
        if (_recording)
            return;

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
        _waveIn.DataAvailable += OnData;
        _waveIn.RecordingStopped += (_, _) => { };
        _waveIn.StartRecording();
        _startedUtc = DateTime.UtcNow;
        _recording = true;
        OverlayDebugLog.Write(
            $"mic open device={DescribeInputDevice()} rate={sampleRateHz} bufferMs=50 channels=1");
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

        _waveIn?.Dispose();
        _waveIn = null;
        _writer?.Dispose();
        _writer = null;

        return _path ?? throw new InvalidOperationException("missing_path");
    }

    private static string DescribeInputDevice()
    {
        try
        {
            if (WaveIn.DeviceCount <= 0)
                return "none";
            var name = WaveIn.GetCapabilities(0).ProductName;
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

        short peak = 0;
        for (var i = 0; i + 1 < e.BytesRecorded; i += 2)
        {
            var sample = (short)(e.Buffer[i] | (e.Buffer[i + 1] << 8));
            var abs = sample == short.MinValue ? short.MaxValue : Math.Abs(sample);
            if (abs > peak)
                peak = (short)abs;
        }
        LevelChanged?.Invoke(peak / 32768f);
    }
}
