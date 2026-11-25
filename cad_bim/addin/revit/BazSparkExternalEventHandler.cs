using System;
using System.Collections.Concurrent;
using System.Text.Json;
using Autodesk.Revit.DB;
using Autodesk.Revit.UI;

namespace BazSparkRevitBridge
{
    /// <summary>
    /// Minimal Revit IExternalEventHandler dispatcher.
    /// Executes queued requests strictly on Revit's main UI thread inside guarded Transactions.
    /// </summary>
    public sealed class BazSparkExternalEventHandler : IExternalEventHandler
    {
        private readonly ConcurrentQueue<BazSparkCommand> _queue = new();

        public void Enqueue(BazSparkCommand cmd)
        {
            _queue.Enqueue(cmd);
            Application.BazSparkEvent?.Raise();
        }

        public string GetName() => "BazSparkExternalEventHandler";

        public void Execute(UIApplication uiApp)
        {
            while (_queue.TryDequeue(out var cmd))
            {
                try
                {
                    var doc = uiApp.ActiveUIDocument?.Document
                        ?? throw new InvalidOperationException("No active Revit document.");

                    object result;
                    if (string.Equals(cmd.Action, "get_info", StringComparison.OrdinalIgnoreCase))
                    {
                        result = new
                        {
                            title = doc.Title,
                            path = doc.PathName,
                            is_workshared = doc.IsWorkshared,
                            main_thread_id = Environment.CurrentManagedThreadId
                        };
                    }
                    else
                    {
                        using var tr = new Transaction(doc, $"AhmedETAP:{cmd.Action}");
                        tr.Start();
                        try
                        {
                            result = DispatchPythonBridgeCommand(uiApp, cmd);
                            tr.Commit();
                        }
                        catch
                        {
                            tr.RollBack();
                            throw;
                        }
                    }

                    cmd.ResultJson = JsonSerializer.Serialize(new { success = true, data = result });
                }
                catch (Exception ex)
                {
                    cmd.ResultJson = JsonSerializer.Serialize(new { success = false, error = ex.Message });
                }
                finally
                {
                    cmd.Done.Set();
                }
            }
        }

        private static object DispatchPythonBridgeCommand(UIApplication uiApp, BazSparkCommand cmd)
        {
            var doc = uiApp.ActiveUIDocument?.Document;
            return new
            {
                dispatched = true,
                action = cmd.Action,
                document = doc?.Title ?? "",
                main_thread = true
            };
        }
    }
}
