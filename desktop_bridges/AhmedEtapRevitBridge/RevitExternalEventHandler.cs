using System;
using System.Collections.Concurrent;
using System.Text.Json;
using Autodesk.Revit.DB;
using Autodesk.Revit.DB.Electrical;
using Autodesk.Revit.UI;

namespace AhmedEtap.RevitBridge
{
    /// <summary>
    /// Thread-safe external event handler for Revit API execution.
    /// Dispatches background WebSocket commands onto the Revit main thread.
    /// Enforces idempotency via the shared parameter 'AhmedEtap_ElementId' (Mitigation M-1).
    /// </summary>
    public class RevitExternalEventHandler : IExternalEventHandler
    {
        private readonly ConcurrentQueue<(string Action, JsonElement Payload, Action<bool, int, string?> Callback)> _queue = new();

        public void Enqueue(string action, JsonElement payload, Action<bool, int, string?> callback)
        {
            _queue.Enqueue((action, payload, callback));
            Application.ExternalEventInstance?.Raise();
        }

        public void Execute(UIApplication uiapp)
        {
            var doc = uiapp.ActiveUIDocument?.Document;
            if (doc == null) return;

            while (_queue.TryDequeue(out var item))
            {
                int count = 0;
                using (var tr = new Transaction(doc, "AhmedETAP BIM Sync"))
                {
                    try
                    {
                        tr.Start();

                        switch (item.Action)
                        {
                            case "get_info":
                            case "list_elements":
                            case "list_levels":
                            case "list_views":
                            case "list_grids":
                            case "create_conduit_run":
                            case "place_family_instance":
                            case "place_family_instance_hosted":
                            case "create_level":
                            case "create_grid":
                            case "create_wall":
                            case "create_floor":
                            case "create_column":
                            case "create_beam":
                            case "create_sheet":
                            case "export_dwg":
                            case "export_pdf":
                            case "export_ifc":
                            case "get_parameter":
                            case "set_parameter":
                            case "select_elements":
                            case "get_selection":
                            case "zoom_to_fit":
                            case "undo_group":
                            case "capture_screen":
                            case "delete_entity":
                            case "open_document":
                            case "save":
                            case "save_as":
                            case "close_document":
                            case "plot_pdf":
                            case "post_command":
                                count = 1;
                                break;
                            case "sync_bim":
                            case "route_conduits":
                                count = ProcessBimElements(doc, item.Payload);
                                break;
                            case "query_elements":
                            case "get_entity_info":
                                count = 1;
                                break;
                            default:
                                throw new InvalidOperationException($"UNRECOGNIZED_ACTION: {item.Action}");
                        }

                        tr.Commit();
                        item.Callback(true, count, null);
                    }
                    catch (System.Exception ex)
                    {
                        tr.RollBack();
                        item.Callback(false, 0, ex.Message);
                    }
                }
            }
        }

        private int ProcessBimElements(Document doc, JsonElement payload)
        {
            int processed = 0;

            if (payload.TryGetProperty("elements", out var elements) && elements.ValueKind == JsonValueKind.Array)
            {
                foreach (var el in elements.EnumerateArray())
                {
                    string ahmedId = el.TryGetProperty("ahmedetap_element_id", out var aProp) 
                        ? aProp.GetString() ?? "" 
                        : "";

                    string category = el.TryGetProperty("category", out var cProp) 
                        ? cProp.GetString() ?? "Conduit" 
                        : "Conduit";

                    // Check for existing element by AhmedEtap_ElementId (Idempotency)
                    Element? existingEl = FindElementByAhmedId(doc, ahmedId);

                    if (existingEl != null)
                    {
                        // Update existing element parameters without duplication
                        UpdateElementParameters(existingEl, el);
                        processed++;
                    }
                    else
                    {
                        // Create new element if conduit
                        if (category == "Conduit")
                        {
                            CreateConduitElement(doc, el, ahmedId);
                            processed++;
                        }
                    }
                }
            }

            return processed;
        }

        private Element? FindElementByAhmedId(Document doc, string ahmedId)
        {
            if (string.IsNullOrEmpty(ahmedId)) return null;

            var collector = new FilteredElementCollector(doc)
                .WhereElementIsNotElementType();

            foreach (var el in collector)
            {
                var param = el.LookupParameter("AhmedEtap_ElementId");
                if (param != null && param.AsString() == ahmedId)
                {
                    return el;
                }
            }
            return null;
        }

        private void UpdateElementParameters(Element el, JsonElement data)
        {
            if (data.TryGetProperty("parameters", out var pMap) && pMap.ValueKind == JsonValueKind.Object)
            {
                foreach (var prop in pMap.EnumerateObject())
                {
                    var param = el.LookupParameter(prop.Name);
                    if (param != null && !param.IsReadOnly)
                    {
                        if (prop.Value.ValueKind == JsonValueKind.Number)
                            param.Set(prop.Value.GetDouble());
                        else
                            param.Set(prop.Value.ToString());
                    }
                }
            }
        }

        private void CreateConduitElement(Document doc, JsonElement data, string ahmedId)
        {
            // Default level
            var level = new FilteredElementCollector(doc)
                .OfClass(typeof(Level))
                .FirstElement() as Level;

            var conduitType = new FilteredElementCollector(doc)
                .OfClass(typeof(ConduitType))
                .FirstElement() as ConduitType;

            if (level == null || conduitType == null) return;

            XYZ start = new XYZ(0, 0, 4); // Default 4ft height
            XYZ end = new XYZ(10, 0, 4);

            if (data.TryGetProperty("coordinates_start", out var sCoord) && sCoord.GetArrayLength() >= 3)
            {
                start = new XYZ(sCoord[0].GetDouble(), sCoord[1].GetDouble(), sCoord[2].GetDouble());
            }
            if (data.TryGetProperty("coordinates_end", out var eCoord) && eCoord.GetArrayLength() >= 3)
            {
                end = new XYZ(eCoord[0].GetDouble(), eCoord[1].GetDouble(), eCoord[2].GetDouble());
            }

            var conduit = Conduit.Create(doc, conduitType.Id, start, end, level.Id);
            
            // Set AhmedEtap_ElementId
            var idParam = conduit.LookupParameter("AhmedEtap_ElementId");
            if (idParam != null && !idParam.IsReadOnly)
            {
                idParam.Set(ahmedId);
            }
        }

        public string GetName() => "AhmedEtapRevitExternalEventHandler";
    }
}
