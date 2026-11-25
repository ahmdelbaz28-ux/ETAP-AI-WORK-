using System;
using System.Threading;
using System.Threading.Tasks;
using Autodesk.AutoCAD.Runtime;
using Autodesk.AutoCAD.ApplicationServices;
using Autodesk.AutoCAD.EditorInput;

[assembly: ExtensionApplication(typeof(AhmedEtap.AutoCADBridge.Application))]

namespace AhmedEtap.AutoCADBridge
{
    /// <summary>
    /// Entry point for the AhmedETAP AutoCAD Bridge Add-in.
    /// Implements IExtensionApplication to handle AutoCAD startup and shutdown.
    /// Manages the outbound WebSocket client connecting to the AhmedETAP cloud platform.
    /// </summary>
    public class Application : IExtensionApplication
    {
        private static DesktopWssClient? _wssClient;
        private static CancellationTokenSource? _cts;

        public void Initialize()
        {
            try
            {
                WriteToCommandLine("\n======================================================\n" +
                                   "  AhmedETAP AutoCAD Live Bridge (v1.1)\n" +
                                   "  Type AHMEDETAP_CONNECT to link with cloud platform.\n" +
                                   "  Type AHMEDETAP_STATUS to view bridge connection info.\n" +
                                   "======================================================\n");
            }
            catch (System.Exception ex)
            {
                WriteToCommandLine($"\n[AhmedETAP] Initialization error: {ex.Message}\n");
            }
        }

        public void Terminate()
        {
            try
            {
                _cts?.Cancel();
                _wssClient?.Dispose();
            }
            catch
            {
                // Clean shutdown
            }
        }

        [CommandMethod("AHMEDETAP_CONNECT")]
        public static void ConnectToCloud()
        {
            var doc = Autodesk.AutoCAD.ApplicationServices.Application.DocumentManager.MdiActiveDocument;
            if (doc == null) return;
            var ed = doc.Editor;

            var promptResult = ed.GetString("\nEnter AhmedETAP Pairing Token (or press Enter for default): ");
            if (promptResult.Status != PromptStatus.OK) return;

            string token = string.IsNullOrWhiteSpace(promptResult.StringResult) 
                ? "aet_default_local_token" 
                : promptResult.StringResult.Trim();

            _cts?.Cancel();
            _cts = new CancellationTokenSource();

            string serverUrl = "wss://cloud.ahmedetap.com/api/v1/cad-bim/agent-channel";
            _wssClient = new DesktopWssClient(serverUrl, token, "AutoCAD");
            
            Task.Run(async () =>
            {
                await _wssClient.StartAsync(_cts.Token);
            });

            ed.WriteMessage($"\n[AhmedETAP] Outbound connection initiated to {serverUrl}...\n");
        }

        [CommandMethod("AHMEDETAP_STATUS")]
        public static void ShowStatus()
        {
            var doc = Autodesk.AutoCAD.ApplicationServices.Application.DocumentManager.MdiActiveDocument;
            if (doc == null) return;

            bool isConnected = _wssClient != null && _wssClient.IsConnected;
            doc.Editor.WriteMessage($"\n[AhmedETAP Bridge Status]: {(isConnected ? "CONNECTED (Active)" : "DISCONNECTED")}\n");
        }

        [CommandMethod("AHMEDETAP_DISCONNECT")]
        public static void DisconnectCloud()
        {
            var doc = Autodesk.AutoCAD.ApplicationServices.Application.DocumentManager.MdiActiveDocument;
            _cts?.Cancel();
            _wssClient?.Dispose();
            _wssClient = null;
            doc?.Editor.WriteMessage("\n[AhmedETAP] Disconnected from cloud gateway.\n");
        }

        public static void WriteToCommandLine(string message)
        {
            try
            {
                var doc = Autodesk.AutoCAD.ApplicationServices.Application.DocumentManager.MdiActiveDocument;
                doc?.Editor.WriteMessage(message);
            }
            catch
            {
                // Fallback to console
                Console.WriteLine(message);
            }
        }
    }
}
