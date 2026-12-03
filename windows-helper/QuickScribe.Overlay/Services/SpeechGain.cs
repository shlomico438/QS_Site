namespace QuickScribe.Overlay.Services;

/// <summary>
/// Same speech boost as the medical site (qsSpeechGainAmount): lift quiet speech
/// toward rms 0.03, never above 3x, and never boost near-silence.
/// </summary>
internal static class SpeechGain
{
    public static float Last { get; private set; } = 1f;

    public static float Amount(float rms, float peak)
    {
        if (rms <= 0.002f)
        {
            Last = 1f;
            return 1f;
        }
        var peakSafe = Math.Max(0.001f, peak);
        var gain = Math.Clamp(Math.Min(0.03f / rms, 0.92f / peakSafe), 1f, 3f);
        if (gain <= 1.05f)
            gain = 1f;
        Last = gain;
        return gain;
    }

    public static float Apply(byte[] buffer, int offset, int count, float rms, float peak)
    {
        var gain = Amount(rms, peak);
        if (gain <= 1.05f || count < 2)
            return 1f;
        var end = offset + count;
        for (var i = offset; i + 1 < end; i += 2)
        {
            var sample = (short)(buffer[i] | (buffer[i + 1] << 8));
            var scaled = (int)Math.Round(sample * gain);
            if (scaled > short.MaxValue)
                scaled = short.MaxValue;
            else if (scaled < short.MinValue)
                scaled = short.MinValue;
            buffer[i] = (byte)(scaled & 0xFF);
            buffer[i + 1] = (byte)((scaled >> 8) & 0xFF);
        }
        return gain;
    }
}
