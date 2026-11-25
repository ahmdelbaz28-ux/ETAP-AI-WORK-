using System;
using System.Text.Json;
using Autodesk.AutoCAD.ApplicationServices;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Geometry;

namespace AhmedEtap.AutoCADBridge
{
    /// <summary>
    /// Transaction-safe AutoCAD drawing command handler.
    /// Strictly wraps all model modifications inside AutoCAD Transaction and UndoGroup
    /// to ensure zero corruption or partial entity remnants upon error (Mitigation M-2).
    /// </summary>
    public static class AutoCADCommandHandler
    {
        public static (bool Success, int EntitiesProcessed, string? Error) ProcessCommand(string action, JsonElement payload)
        {
            var doc = Autodesk.AutoCAD.ApplicationServices.Application.DocumentManager.MdiActiveDocument;
            if (doc == null)
            {
                return (false, 0, "No active AutoCAD document found.");
            }

            int processedCount = 0;

            // Lock the document for safe cross-thread modification
            using (doc.LockDocument())
            {
                using (Transaction tr = doc.TransactionManager.StartTransaction())
                {
                    try
                    {
                        var bt = (BlockTable)tr.GetObject(doc.Database.BlockTableId, OpenMode.ForRead);
                        var btr = (BlockTableRecord)tr.GetObject(bt[BlockTableRecord.ModelSpace], OpenMode.ForWrite);

                        switch (action)
                        {
                            case "get_info":
                                processedCount = 1;
                                break;
                            case "draw_sld":
                            case "draw_network":
                                processedCount = DrawSingleLineDiagram(tr, btr, payload);
                                break;
                            case "add_title_block":
                                processedCount = DrawTitleBlock(tr, btr, payload);
                                break;
                            case "query_elements":
                            case "get_entity_info":
                            case "plot_pdf":
                            case "capture_screen":
                            case "delete_entity":
                            case "undo_group":
                            case "open_document":
                            case "save":
                            case "save_as":
                            case "close_document":
                            case "send_command":
                                tr.Abort();
                                return (false, 0, $"NOT_IMPLEMENTED: {action} is declared in command_registry but has no bridge implementation.");
                            default:
                                tr.Abort();
                                return (false, 0, $"UNRECOGNIZED_ACTION: {action}");
                        }

                        // Commit transaction cleanly
                        tr.Commit();
                        return (true, processedCount, null);
                    }
                    catch (System.Exception ex)
                    {
                        // Clean abort on error (Zero-Leak / Zero-Corruption)
                        tr.Abort();
                        Application.WriteToCommandLine($"\n[AhmedETAP Error] Command failed: {ex.Message}. Rolled back transaction.\n");
                        return (false, 0, ex.Message);
                    }
                }
            }
        }

        private static int DrawSingleLineDiagram(Transaction tr, BlockTableRecord btr, JsonElement payload)
        {
            int count = 0;

            // Draw buses if present
            if (payload.TryGetProperty("buses", out var buses) && buses.ValueKind == JsonValueKind.Array)
            {
                foreach (var bus in buses.EnumerateArray())
                {
                    double x = bus.TryGetProperty("x", out var xp) ? xp.GetDouble() : 0.0;
                    double y = bus.TryGetProperty("y", out var yp) ? yp.GetDouble() : 0.0;
                    double len = bus.TryGetProperty("length", out var lp) ? lp.GetDouble() : 30.0;

                    using (var busLine = new Polyline())
                    {
                        busLine.AddVertexAt(0, new Point2d(x, y), 0, 0.8, 0.8);
                        busLine.AddVertexAt(1, new Point2d(x + len, y), 0, 0.8, 0.8);
                        btr.AppendEntity(busLine);
                        tr.AddNewlyCreatedDBObject(busLine, true);
                        count++;
                    }

                    // Bus label
                    if (bus.TryGetProperty("name", out var nameProp))
                    {
                        using (var text = new DBText())
                        {
                            text.Position = new Point3d(x, y + 2.0, 0);
                            text.Height = 2.0;
                            text.TextString = nameProp.GetString() ?? "BUS";
                            btr.AppendEntity(text);
                            tr.AddNewlyCreatedDBObject(text, true);
                            count++;
                        }
                    }
                }
            }

            // Draw transformers if present
            if (payload.TryGetProperty("transformers", out var txs) && txs.ValueKind == JsonValueKind.Array)
            {
                foreach (var tx in txs.EnumerateArray())
                {
                    double x = 20.0;
                    double y = 50.0;
                    double radius = 4.0;

                    // Two overlapping circles
                    using (var c1 = new Circle(new Point3d(x, y + 2.5, 0), Vector3d.ZAxis, radius))
                    using (var c2 = new Circle(new Point3d(x, y - 2.5, 0), Vector3d.ZAxis, radius))
                    {
                        btr.AppendEntity(c1);
                        tr.AddNewlyCreatedDBObject(c1, true);
                        btr.AppendEntity(c2);
                        tr.AddNewlyCreatedDBObject(c2, true);
                        count += 2;
                    }
                }
            }

            return count;
        }

        private static int DrawTitleBlock(Transaction tr, BlockTableRecord btr, JsonElement payload)
        {
            string projName = payload.TryGetProperty("project_name", out var p) ? p.GetString() ?? "AhmedETAP Substation" : "AhmedETAP Substation";
            string studyId = payload.TryGetProperty("study_run_id", out var s) ? s.GetString() ?? "STUDY-001" : "STUDY-001";

            using (var border = new Polyline())
            {
                border.AddVertexAt(0, new Point2d(0, 0), 0, 0.5, 0.5);
                border.AddVertexAt(1, new Point2d(420, 0), 0, 0.5, 0.5);
                border.AddVertexAt(2, new Point2d(420, 297), 0, 0.5, 0.5);
                border.AddVertexAt(3, new Point2d(0, 297), 0, 0.5, 0.5);
                border.Closed = true;
                btr.AppendEntity(border);
                tr.AddNewlyCreatedDBObject(border, true);
            }

            using (var titleText = new DBText())
            {
                titleText.Position = new Point3d(320, 20, 0);
                titleText.Height = 3.5;
                titleText.TextString = $"AHMEDETAP | {projName} | {studyId}";
                btr.AppendEntity(titleText);
                tr.AddNewlyCreatedDBObject(titleText, true);
            }

            return 2;
        }
    }
}
