using System;
using System.Reflection;
using Autodesk.Revit.UI;

namespace AhmedEtap.RevitBridge
{
    /// <summary>
    /// Entry point for AhmedETAP Revit Bridge Add-in.
    /// Implements IExternalApplication to create the 'AhmedETAP' Ribbon Tab,
    /// panels, and buttons for cloud BIM synchronization and conduit routing.
    /// </summary>
    public class Application : IExternalApplication
    {
        public static ExternalEvent? ExternalEventInstance { get; private set; }
        public static RevitExternalEventHandler? EventHandlerInstance { get; private set; }

        public Result OnStartup(UIControlledApplication application)
        {
            try
            {
                // 1. Initialize External Event Handler for thread-safe Revit API calls
                EventHandlerInstance = new RevitExternalEventHandler();
                ExternalEventInstance = ExternalEvent.Create(EventHandlerInstance);

                // 2. Create AhmedETAP Ribbon Tab
                string tabName = "AhmedETAP";
                try
                {
                    application.CreateRibbonTab(tabName);
                }
                catch
                {
                    // Tab may already exist
                }

                // 3. Create Ribbon Panel
                RibbonPanel panel = application.CreateRibbonPanel(tabName, "BIM Electrical Sync");
                string assemblyPath = Assembly.GetExecutingAssembly().Location;

                // Connect Button
                var connectBtnData = new PushButtonData(
                    "AhmedEtapConnect",
                    "Connect\nCloud Agent",
                    assemblyPath,
                    "AhmedEtap.RevitBridge.ConnectCommand");
                connectBtnData.ToolTip = "Connect to AhmedETAP platform via outbound WebSocket";
                panel.AddItem(connectBtnData);

                // Sync 3D Model Button
                var syncBtnData = new PushButtonData(
                    "AhmedEtapSync",
                    "Sync 3D\nConduits",
                    assemblyPath,
                    "AhmedEtap.RevitBridge.SyncCommand");
                syncBtnData.ToolTip = "Synchronize conduits and switchgears per IEC 60364-5-52";
                panel.AddItem(syncBtnData);

                return Result.Succeeded;
            }
            catch (System.Exception ex)
            {
                TaskDialog.Show("AhmedETAP Startup", $"Failed to load AhmedETAP Ribbon: {ex.Message}");
                return Result.Failed;
            }
        }

        public Result OnShutdown(UIControlledApplication application)
        {
            return Result.Succeeded;
        }
    }
}
