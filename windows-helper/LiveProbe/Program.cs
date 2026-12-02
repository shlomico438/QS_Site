using System.Net.Http;
using System.Text.Json;
using SocketIOClient;
using SocketIOClient.Transport;

var baseUrl = args.ElementAtOrDefault(0) ?? "http://127.0.0.1:8000";
Console.WriteLine($"base={baseUrl}");

using (var http = new HttpClient { Timeout = TimeSpan.FromSeconds(5) })
{
    var url = $"{baseUrl.TrimEnd('/')}/socket.io/?EIO=4&transport=polling";
    Console.WriteLine($"HTTP GET {url}");
    var body = await http.GetStringAsync(url);
    Console.WriteLine($"handshake ok: {body[..Math.Min(120, body.Length)]}");
}

Console.WriteLine("creating SocketIO client...");
using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(12));

var socket = new SocketIOClient.SocketIO(baseUrl, new SocketIOOptions
{
    Transport = TransportProtocol.Polling,
    AutoUpgrade = false,
    Reconnection = false,
    ConnectionTimeout = TimeSpan.FromSeconds(8),
    EIO = SocketIO.Core.EngineIO.V4,
});

socket.OnAny((name, resp) => Console.WriteLine($"OnAny {name}: {resp}"));
socket.OnConnected += (_, _) => Console.WriteLine($"OnConnected id={socket.Id}");
socket.OnDisconnected += (_, reason) => Console.WriteLine($"OnDisconnected {reason}");
socket.OnError += (_, err) => Console.WriteLine($"OnError {err}");

try
{
    Console.WriteLine("ConnectAsync...");
    await socket.ConnectAsync().WaitAsync(cts.Token);
    Console.WriteLine($"connected id={socket.Id}");

    await socket.EmitAsync("medical_transcribe_start", new Dictionary<string, object?>
    {
        ["action"] = "start",
        ["client"] = "windows_helper",
        ["guest_try"] = true,
        ["sample_rate_hz"] = 16000,
        ["language_code"] = "he-IL",
    });
    Console.WriteLine("emit done, wait...");
    await Task.Delay(8000);
}
catch (Exception ex)
{
    Console.WriteLine("FAIL: " + ex.GetType().Name + ": " + ex.Message);
}
finally
{
    try { await socket.DisconnectAsync(); } catch { /* ignore */ }
    socket.Dispose();
}
Console.WriteLine("done");
