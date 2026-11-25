using System;
using System.Text.Json;
using System.Threading;

namespace BazSparkRevitBridge
{
    /// <summary>
    /// Thread-safe command DTO enqueued from background pipe/IPC thread to Revit Main Thread.
    /// </summary>
    public sealed class BazSparkCommand
    {
        public string CommandId { get; set; } = Guid.NewGuid().ToString();
        public string Action { get; set; } = "";
        public JsonElement Params { get; set; }
        public string? ResultJson { get; set; }
        public ManualResetEventSlim Done { get; } = new(false);
    }
}
