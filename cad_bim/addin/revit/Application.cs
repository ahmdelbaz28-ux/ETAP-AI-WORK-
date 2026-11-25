using System;
using Autodesk.Revit.Attributes;
using Autodesk.Revit.UI;

namespace BazSparkRevitBridge
{
    /// <summary>
    /// Minimal Revit IExternalApplication registering BazSparkEvent on startup.
    /// </summary>
    [Transaction(TransactionMode.Manual)]
    public sealed class Application : IExternalApplication
    {
        internal static ExternalEvent? BazSparkEvent { get; private set; }
        internal static BazSparkExternalEventHandler? EventHandler { get; private set; }

        public Result OnStartup(UIControlledApplication application)
        {
            try
            {
                EventHandler = new BazSparkExternalEventHandler();
                BazSparkEvent = ExternalEvent.Create(EventHandler);
                return Result.Succeeded;
            }
            catch
            {
                return Result.Failed;
            }
        }

        public Result OnShutdown(UIControlledApplication application)
        {
            try
            {
                BazSparkEvent?.Dispose();
            }
            catch
            {
                // Best-effort cleanup
            }
            return Result.Succeeded;
        }
    }
}
