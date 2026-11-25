using System;
using System.IO;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace AhmedEtap.RevitBridge
{
    /// <summary>
    /// Outbound WebSocket client connecting the desktop Revit environment
    /// to the AhmedETAP cloud platform across corporate firewalls/NAT.
    /// Queues inbound 3D routing commands onto the Revit main thread.
    /// </summary>
    public class DesktopWssClient : IDisposable
    {
        private readonly string _serverUrl;
        private readonly string _token;
        private readonly RevitExternalEventHandler _eventHandler;
        private ClientWebSocket? _webSocket;
        private bool _disposed;

        public bool IsConnected => _webSocket != null && _webSocket.State == WebSocketState.Open;

        public DesktopWssClient(string serverUrl, string token, RevitExternalEventHandler eventHandler)
        {
            _serverUrl = serverUrl;
            _token = token;
            _eventHandler = eventHandler;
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
                    builder.Query = "software=Revit";

                    await _webSocket.ConnectAsync(builder.Uri, cancellationToken);

                    // Background ping
                    _ = Task.Run(() => HeartbeatLoopAsync(cancellationToken), cancellationToken);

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
                            HandleIncomingMessage(jsonText, cancellationToken);
                        }
                    }
                }
                catch (OperationCanceledException)
                {
                    break;
                }
                catch (System.Exception)
                {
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

        private void HandleIncomingMessage(string jsonText, CancellationToken cancellationToken)
        {
            try
            {
                using var doc = JsonDocument.Parse(jsonText);
                var root = doc.RootElement;

                if (root.TryGetProperty("action", out var actProp))
                {
                    string action = actProp.GetString() ?? "";
                    if (action == "pong") return;

                    string cmdId = root.TryGetProperty("command_id", out var idProp) ? idProp.GetString() ?? "" : "";
                    var payload = root.TryGetProperty("payload", out var p) ? p : default;

                    // Enqueue onto Revit UI thread via ExternalEvent — emit COMPLETED only when success == true
                    _eventHandler.Enqueue(action, payload, async (success, count, err) =>
                    {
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
                    });
                }
            }
            catch
            {
                // Message parse error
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
