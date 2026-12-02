// Quick probe: connect + emit medical_transcribe_start against local siteapp.
#r "nuget: SocketIOClient, 3.1.2"
using SocketIOClient;
using SocketIOClient.Transport;

var baseUrl = args.Length > 0 ? args[0] : "http://127.0.0.1:8000";
var token = args.Length > 1 ? args[1] : "";
Console.WriteLine($"connecting to {baseUrl} ...");

var socket = new SocketIO(baseUrl, new SocketIOOptions
{
    Transport = TransportProtocol.Polling,
    Reconnection = false,
    ConnectionTimeout = TimeSpan.FromSeconds(8),
});

socket.OnAny((name, resp) =>
{
    Console.WriteLine($"event {name}: {resp}");
});
socket.OnConnected += (_, _) => Console.WriteLine("OnConnected id=" + socket.Id);
socket.OnDisconnected += (_, reason) => Console.WriteLine("OnDisconnected " + reason);

try
{
    await socket.ConnectAsync();
    Console.WriteLine($"connected id={socket.Id}");
    var payload = new Dictionary<string, object?>
    {
        ["action"] = "start",
        ["client"] = "windows_helper",
        ["access_token"] = token,
        ["sample_rate_hz"] = 16000,
        ["language_code"] = "he-IL",
    };
    Console.WriteLine("emitting medical_transcribe_start ...");
    await socket.EmitAsync("medical_transcribe_start", payload);
    Console.WriteLine("emit done, waiting 8s for events...");
    await Task.Delay(8000);
}
catch (Exception ex)
{
    Console.WriteLine("FAIL: " + ex);
}
finally
{
    try { await socket.DisconnectAsync(); } catch { }
}
Console.WriteLine("done");
