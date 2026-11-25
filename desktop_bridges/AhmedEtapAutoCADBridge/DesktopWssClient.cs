using System;
using System.IO;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace AhmedEtap.AutoCADBridge
{
    /// <summary>
    /// Outbound WebSocket client connecting the desktop AutoCAD environment
    /// to the AhmedETAP cloud platform across corporate firewalls/NAT (Mitigation B-1).
    /// Handles heartbeats, command execution dispatch, and acknowledgement envelopes.
    /// </summary>
    public class DesktopWssClient : IDisposable
    {
        private readonly string _serverUrl;
        private readonly string _token;
        private readonly string _software;
        private ClientWebSocket? _webSocket;
        private bool _disposed;

        public bool IsConnected => _webSocket != null && _webSocket.State == WebSocketState.Open;

        public DesktopWssClient(string serverUrl, string token, string software = "AutoCAD")
        {
            _serverUrl = serverUrl;
            _token = token;
            _software = software;
        }

        public async Task StartAsync(CancellationToken cancellationToken)
        {
            while (!cancellationToken.IsCancellationRequested && !_disposed)
            {
                try
                {
                    _webSocket = new ClientWebSocket();
                    _webSocket.Options.KeepAliveInterval = TimeSpan.FromSeconds(30);
                    // Gate N2.1: pass pairing token via header instead of URI query string
                    _webSocket.Options.SetRequestHeader("X-Pairing-Token", _token);

                    var builder = new UriBuilder(_serverUrl);
                    builder.Query = $"software={Uri.EscapeDataString(_software)}";

                    Application.WriteToCommandLine($"\n[AhmedETAP WSS] Connecting to {builder.Uri}...\n");
                    await _webSocket.ConnectAsync(builder.Uri, cancellationToken);
                    Application.WriteToCommandLine("\n[AhmedETAP WSS] ✅ Connected to platform successfully.\n");

                    // Start background ping loop
                    _ = Task.Run(() => HeartbeatLoopAsync(cancellationToken), cancellationToken);

                    // Receive loop
                    var buffer = new byte[8192];
                    while (_webSocket.State == WebSocketState.Open && !cancellationToken.IsCancellationRequested)
                    {
                        using var ms = new MemoryStream();
                        WebSocketReceiveResult result;
                        do
                        {
                            result = await _webSocket.ReceiveAsync(new ArraySegment<byte>(buffer), cancellationToken);
                            if (result.MessageType == WebSocketMessageType.Close)
                            {
                                await _webSocket.CloseAsync(WebSocketCloseStatus.NormalClosure, "Closing", cancellationToken);
                                break;
                            }
                            ms.Write(buffer, 0, result.Count);
                        } while (!result.EndOfMessage);

                        if (result.MessageType == WebSocketMessageType.Text)
                        {
                            string jsonText = Encoding.UTF8.GetString(ms.ToArray());
                            await HandleIncomingMessageAsync(jsonText, cancellationToken);
                        }
                    }
                }
                catch (OperationCanceledException)
                {
                    break;
                }
                catch (System.Exception ex)
                {
                    Application.WriteToCommandLine($"\n[AhmedETAP WSS] Connection dropped: {ex.Message}. Reconnecting in 5s...\n");
                    try
                    {
                        await Task.Delay(5000, cancellationToken);
                    }
                    catch (OperationCanceledException)
                    {
                        break;
                    }
                }
            }
        }

        private async Task HandleIncomingMessageAsync(string jsonText, CancellationToken cancellationToken)
        {
            try
            {
                using var doc = JsonDocument.Parse(jsonText);
                var root = doc.RootElement;

                if (root.TryGetProperty("action", out var actProp))
                {
                    string action = actProp.GetString() ?? "";
                    if (action == "pong") return; // Heartbeat response

                    string cmdId = root.TryGetProperty("command_id", out var idProp) ? idProp.GetString() ?? "" : "";
                    var payload = root.TryGetProperty("payload", out var p) ? p : default;

                    Application.WriteToCommandLine($"\n[AhmedETAP WSS] Executing command '{action}' (ID: {cmdId})...\n");
                    var (success, count, err) = AutoCADCommandHandler.ProcessCommand(action, payload);

                    // Send response ACK — strictly emit COMPLETED only when success == true and err is null
                    bool isCompleted = success && string.IsNullOrEmpty(err);
                    var responseObj = new
                    {
                        command_id = cmdId,
                        status = isCompleted ? "COMPLETED" : "FAILED",
                        entities_processed = isCompleted ? count : 0,
                        error = err,
                        timestamp = DateTime.UtcNow.ToString("o")
                    };

                    string responseJson = JsonSerializer.Serialize(responseObj);
                    await SendTextAsync(responseJson, cancellationToken);
                }
            }
            catch (System.Exception ex)
            {
                Application.WriteToCommandLine($"\n[AhmedETAP WSS] Message handling error: {ex.Message}\n");
            }
        }

        private async Task HeartbeatLoopAsync(CancellationToken cancellationToken)
        {
            while (IsConnected && !cancellationToken.IsCancellationRequested)
            {
                try
                {
                    await Task.Delay(30000, cancellationToken);
                    if (IsConnected)
                    {
                        await SendTextAsync("{\"action\":\"ping\"}", cancellationToken);
                    }
                }
                catch
                {
                    break;
                }
            }
        }

        private async Task SendTextAsync(string text, CancellationToken cancellationToken)
        {
            if (!IsConnected || _webSocket == null) return;
            byte[] bytes = Encoding.UTF8.GetBytes(text);
            await _webSocket.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, cancellationToken);
        }

        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            _webSocket?.Dispose();
        }
    }
}
