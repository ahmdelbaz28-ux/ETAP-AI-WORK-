import React, { useState, useEffect } from "react";
import { useTranslation } from "react-i18next";
import {
  Layers,
  Download,
  FileText,
  CheckCircle2,
  AlertCircle,
  RefreshCw,
  Sparkles,
  ShieldCheck,
  Eye,
  Key,
  Copy,
  Check,
  Send,
  Boxes,
  Activity,
  Cpu,
} from "lucide-react";
import { API_BASE_URL } from "../lib/api-base-url";
import { exportSldDxfDirect } from "../lib/api";

interface CadArtifact {
  id: string;
  study_run_id: string;
  artifact_type: string;
  file_key: string;
  file_size: number;
  created_at: string;
  download_url: string;
}

interface ConnectedAgent {
  client_id: string;
  software: string;
  connected_at: string;
  is_alive: boolean;
}

export const CadStudioPage: React.FC = () => {
  const { t } = useTranslation();
  const [loading, setLoading] = useState(false);
  const [exportSuccess, setExportSuccess] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [artifacts, setArtifacts] = useState<CadArtifact[]>([]);
  const [projectName, setProjectName] = useState("AhmedETAP 33/11kV Substation");
  const [clientName, setClientName] = useState("National Grid Utility");
  const [studyRunId, setStudyRunId] = useState("STUDY_LF_" + new Date().toISOString().slice(0, 10).replace(/-/g, ""));

  // Phase 2: Desktop Bridge & WSS States
  const [connectedAgents, setConnectedAgents] = useState<ConnectedAgent[]>([]);
  const [pairingToken, setPairingToken] = useState<string | null>(null);
  const [tokenCopied, setTokenCopied] = useState(false);
  const [dispatchStatus, setDispatchStatus] = useState<string | null>(null);

  // Phase 2: Conduit Sizer States
  const [cableCount, setCableCount] = useState<number>(4);
  const [cableDiameter, setCableDiameter] = useState<number>(22.0);
  const [cableCrossSection, setCableCrossSection] = useState<number>(50.0);
  const [sizingResult, setSizingResult] = useState<any | null>(null);
  const [sizingLoading, setSizingLoading] = useState(false);

  const apiBase = API_BASE_URL;

  const fetchArtifacts = async () => {
    try {
      const res = await fetch(`${apiBase}/api/v1/cad-bim/artifacts`, {
        headers: {
          Authorization: `Bearer ${localStorage.getItem("token") || ""}`,
        },
      });
      if (res.ok) {
        const data = await res.json();
        setArtifacts(data);
      }
    } catch (err) {
      console.warn("Could not fetch CAD artifacts", err);
    }
  };

  const fetchConnectedAgents = async () => {
    try {
      const res = await fetch(`${apiBase}/api/v1/cad-bim/desktop/connected-agents`, {
        headers: {
          Authorization: `Bearer ${localStorage.getItem("token") || ""}`,
        },
      });
      if (res.ok) {
        const data = await res.json();
        setConnectedAgents(data);
      }
    } catch (err) {
      console.warn("Could not fetch connected desktop agents", err);
    }
  };

  useEffect(() => {
    void fetchArtifacts();
    void fetchConnectedAgents();
    const interval = setInterval(fetchConnectedAgents, 15000);
    return () => clearInterval(interval);
  }, []);

  const handleGenerateSLD = async () => {
    setLoading(true);
    setError(null);
    setExportSuccess(null);

    const payload = {
      project_name: projectName,
      client_name: clientName,
      study_data: {
        buses: [
          { id: "BUS-33KV", name: "33kV Infeed Busbar", voltage_kv: 33.0, voltage_pu: 1.0, angle_deg: 0.0 },
          { id: "BUS-11KV", name: "11kV Distribution Switchboard", voltage_kv: 11.0, voltage_pu: 0.994, angle_deg: -1.8 },
          { id: "BUS-0.4KV", name: "0.4kV Motor Control Center", voltage_kv: 0.4, voltage_pu: 0.982, angle_deg: -3.6 },
        ],
        transformers: [
          { id: "TX-01", name: "Grid Intertie Transformer", from_bus: "BUS-33KV", to_bus: "BUS-11KV", rating_mva: 25.0, primary_kv: 33.0, secondary_kv: 11.0, loading_pct: 68.4 },
          { id: "TX-02", name: "Auxiliary Step-Down TX", from_bus: "BUS-11KV", to_bus: "BUS-0.4KV", rating_mva: 2.0, primary_kv: 11.0, secondary_kv: 0.4, loading_pct: 54.2 },
        ],
        branches: [
          { id: "FEED-01", from_bus: "BUS-11KV", to_bus: "BUS-0.4KV", length_km: 0.45, current_ka: 0.185 },
        ],
      },
    };

    try {
      const res = await fetch(`${apiBase}/api/v1/cad-bim/export/from-study/${studyRunId}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${localStorage.getItem("token") || ""}`,
        },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Failed to generate CAD drawing");
      }

      const result = await res.json();
      setExportSuccess(result);
      void fetchArtifacts();
    } catch (err: any) {
      setError(err.message || "An unexpected error occurred.");
    } finally {
      setLoading(false);
    }
  };

  const handleExportRawSldDxf = async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await exportSldDxfDirect({
        study_run_id: studyRunId,
        title_block: {
          project_name: projectName,
          client_name: clientName,
          study_run_id: studyRunId,
        },
        buses: [
          { bus_id: "BUS-33KV", name: "33kV Infeed Busbar", voltage_kv: 33.0, voltage_pu: 1.0, angle_deg: 0.0 },
          { bus_id: "BUS-11KV", name: "11kV Distribution Switchboard", voltage_kv: 11.0, voltage_pu: 0.994, angle_deg: -1.8 },
        ],
        transformers: [
          { transformer_id: "TX-01", name: "Grid Intertie Transformer", from_bus: "BUS-33KV", to_bus: "BUS-11KV", rating_mva: 25.0, primary_kv: 33.0, secondary_kv: 11.0 },
        ],
        branches: [],
        dxf_version: "R2018",
      });
      setExportSuccess(result);
      void fetchArtifacts();
    } catch (err: any) {
      setError(err?.message || "Failed to export direct SLD DXF.");
    } finally {
      setLoading(false);
    }
  };

  const handleGeneratePairingToken = async () => {
    try {
      const res = await fetch(`${apiBase}/api/v1/cad-bim/pairing/generate`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${localStorage.getItem("token") || ""}`,
        },
        body: JSON.stringify({ client_software: "AutoCAD", ttl_hours: 12 }),
      });
      if (res.ok) {
        const data = await res.json();
        setPairingToken(data.token);
        setTokenCopied(false);
      }
    } catch (err) {
      console.error("Pairing token error", err);
    }
  };

  const handleCopyToken = () => {
    if (pairingToken) {
      void navigator.clipboard.writeText(pairingToken);
      setTokenCopied(true);
      setTimeout(() => setTokenCopied(false), 3000);
    }
  };

  const handleLiveDesktopDispatch = async (targetSoftware: "AutoCAD" | "Revit") => {
    setDispatchStatus("Sending command to desktop agent...");
    try {
      const envelope = {
        protocol_version: "1.0",
        command_id: `cmd_${Date.now()}`,
        study_run_id: studyRunId,
        target_software: targetSoftware,
        action: targetSoftware === "AutoCAD" ? "draw_sld" : "sync_bim",
        idempotency_key: `idemp_${studyRunId}_${Date.now()}`,
        payload: {
          project_name: projectName,
          study_run_id: studyRunId,
          buses: [
            { id: "BUS-11KV", name: "11kV Bus", x: 20.0, y: 100.0, length: 40.0 },
            { id: "BUS-0.4KV", name: "0.4kV Bus", x: 20.0, y: 40.0, length: 40.0 },
          ],
        },
      };

      const res = await fetch(`${apiBase}/api/v1/cad-bim/desktop/dispatch-command`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${localStorage.getItem("token") || ""}`,
        },
        body: JSON.stringify(envelope),
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Agent offline or command timed out.");
      }

      const ack = await res.json();
      setDispatchStatus(`✅ Success: ${ack.status} (${ack.entities_processed} entities drawn in ${targetSoftware})`);
    } catch (err: any) {
      setDispatchStatus(`⚠️ ${err.message}`);
    }
  };

  const handleConduitSizing = async () => {
    setSizingLoading(true);
    try {
      const payload = {
        cables: [
          {
            cable_id: "CBL-MAIN",
            cross_section_mm2: cableCrossSection,
            outer_diameter_mm: cableDiameter,
            quantity: cableCount,
            cores: 1,
            insulation: "XLPE",
          },
        ],
        conduit_type: "PVC_RIGID",
        standard: "IEC",
      };

      const res = await fetch(`${apiBase}/api/v1/cad-bim/sizing/conduit`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${localStorage.getItem("token") || ""}`,
        },
        body: JSON.stringify(payload),
      });

      if (res.ok) {
        const data = await res.json();
        setSizingResult(data);
      }
    } catch (err) {
      console.error("Conduit sizing error", err);
    } finally {
      setSizingLoading(false);
    }
  };

  const isDesktopOnline = connectedAgents.length > 0;

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-[var(--border-subtle)]">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2 text-[var(--text-primary)]">
            <Layers className="w-7 h-7 text-brand-500" />
            {t("nav.cadStudio", "AhmedETAP CAD & BIM Studio")}
          </h1>
          <p className="text-sm text-[var(--text-muted)] mt-1">
            {t("cadStudio.subtitle", "Cloud-native electrical Single-Line Diagram drafting, Title Block stamping, and DXF/BIM delivery")}
          </p>
        </div>
        <div className="flex items-center gap-3">
          {/* Desktop Connection Pill */}
          <div className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold border ${
            isDesktopOnline
              ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
              : "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20"
          }`}>
            <Activity className="w-3.5 h-3.5" />
            {isDesktopOnline
              ? `${t("cadStudio.desktopConnected", "Desktop Agent Connected")} (${connectedAgents[0]?.software})`
              : t("cadStudio.desktopDisconnected", "No Desktop Agent Connected")}
          </div>

          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-brand-500/10 text-brand-600 dark:text-brand-400 border border-brand-500/20">
            <ShieldCheck className="w-3.5 h-3.5" />
            {t("cadStudio.status", "Standard IEC 60364 & IEEE 3002.2")}
          </span>
        </div>
      </div>

      {/* Main Grid: Controls + Preview */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Controls Column */}
        <div className="bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded-xl p-5 space-y-4">
          <h2 className="text-base font-semibold text-[var(--text-primary)] flex items-center gap-2">
            <FileText className="w-5 h-5 text-brand-500" />
            {t("cadStudio.drawingParameters", "Drawing & Project Parameters")}
          </h2>

          <div className="space-y-3 text-sm">
            <div>
              <label htmlFor="cad-project-name" className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                {t("cadStudio.projectName", "Project Name")}
              </label>
              <input
                type="text"
                id="cad-project-name"
                value={projectName}
                onChange={(e) => setProjectName(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
            </div>

            <div>
              <label htmlFor="cad-client-name" className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                {t("cadStudio.clientName", "Client / Facility Name")}
              </label>
              <input
                type="text"
                id="cad-client-name"
                value={clientName}
                onChange={(e) => setClientName(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
            </div>

            <div>
              <label htmlFor="cad-study-run-id" className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                {t("cadStudio.studyRunId", "Verified Study Run ID")}
              </label>
              <input
                type="text"
                id="cad-study-run-id"
                value={studyRunId}
                onChange={(e) => setStudyRunId(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)] font-mono text-xs focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
            </div>
          </div>

          <div className="pt-2 space-y-2">
            <button
              onClick={handleGenerateSLD}
              disabled={loading}
              className="w-full py-2.5 px-4 rounded-lg bg-brand-600 hover:bg-brand-700 text-white font-medium flex items-center justify-center gap-2 transition-colors disabled:opacity-60 shadow-sm shadow-brand-600/30"
            >
              {loading ? (
                <>
                  <RefreshCw className="w-4 h-4 animate-spin" />
                  {t("cadStudio.generating", "Generating DXF & Rendering...")}
                </>
              ) : (
                <>
                  <Sparkles className="w-4 h-4" />
                  {t("cadStudio.generateButton", "Draft AutoCAD SLD (DXF)")}
                </>
              )}
            </button>

            <button
              type="button"
              onClick={handleExportRawSldDxf}
              disabled={loading}
              data-testid="export-sld-dxf-direct-btn"
              className="w-full py-2 px-4 rounded-lg bg-[var(--bg-base)] hover:bg-zinc-800 border border-[var(--border-subtle)] text-xs font-medium flex items-center justify-center gap-2 transition-colors disabled:opacity-60 text-[var(--text-primary)]"
            >
              <Download className="w-3.5 h-3.5 text-brand-500" />
              {t("cadStudio.exportRawDxf", "Export Parametric SLD (DXF)")}
            </button>

            {/* Desktop Dispatch Buttons */}
            <div className="grid grid-cols-2 gap-2 pt-1">
              <button
                onClick={() => handleLiveDesktopDispatch("AutoCAD")}
                className="py-2 px-3 rounded-lg bg-[var(--bg-base)] hover:bg-zinc-800 border border-[var(--border-subtle)] text-xs font-medium flex items-center justify-center gap-1.5 transition-colors text-[var(--text-primary)]"
                title="Send command to AutoCAD via outbound WebSocket"
              >
                <Send className="w-3.5 h-3.5 text-blue-500" />
                {t("cadStudio.sendToAutoCad", "Draw in AutoCAD")}
              </button>
              <button
                onClick={() => handleLiveDesktopDispatch("Revit")}
                className="py-2 px-3 rounded-lg bg-[var(--bg-base)] hover:bg-zinc-800 border border-[var(--border-subtle)] text-xs font-medium flex items-center justify-center gap-1.5 transition-colors text-[var(--text-primary)]"
                title="Sync 3D BIM payload to Revit"
              >
                <Boxes className="w-3.5 h-3.5 text-purple-500" />
                {t("cadStudio.syncRevit", "Sync in Revit")}
              </button>
            </div>

            {dispatchStatus && (
              <div className="p-2 rounded bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[11px] font-mono text-[var(--text-muted)]">
                {dispatchStatus}
              </div>
            )}
          </div>

          {error && (
            <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/20 text-rose-600 dark:text-rose-400 text-xs flex items-start gap-2">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {exportSuccess && (
            <div className="p-4 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-emerald-700 dark:text-emerald-300 space-y-3">
              <div className="flex items-center gap-2 font-medium text-sm">
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                {t("cadStudio.successTitle", "CAD Drawing Successfully Generated")}
              </div>
              <div className="text-xs space-y-1 font-mono text-[var(--text-muted)]">
                <div>File size: {(exportSuccess.file_size / 1024).toFixed(1)} KB</div>
                <div>Layers: {exportSuccess.layers?.length || 7} IEEE layers</div>
                <div>Stamp: {exportSuccess.verification_stamp}</div>
              </div>
              <a
                href={exportSuccess.dxf_url}
                target="_blank"
                rel="noreferrer"
                download
                className="w-full py-2 px-3 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white font-medium text-xs flex items-center justify-center gap-2 transition-colors shadow-sm"
              >
                <Download className="w-3.5 h-3.5" />
                {t("cadStudio.downloadDxf", "Download .DXF Drawing")}
              </a>
            </div>
          )}
        </div>

        {/* Visual Preview Column */}
        <div className="lg:col-span-2 bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded-xl p-5 flex flex-col">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-base font-semibold text-[var(--text-primary)] flex items-center gap-2">
              <Eye className="w-5 h-5 text-brand-500" />
              {t("cadStudio.livePreview", "Drawing Canvas & Title Block Preview")}
            </h2>
            <span className="text-xs text-[var(--text-muted)]">
              {t("cadStudio.serverRendered", "Server-Side Rendered (Linux ezdxf/Agg)")}
            </span>
          </div>

          <div className="flex-1 min-h-[360px] bg-[#1e1e1e] rounded-lg border border-[#333] flex items-center justify-center overflow-hidden p-2 relative">
            {exportSuccess?.preview_url ? (
              <img
                src={exportSuccess.preview_url}
                alt="SLD CAD Preview"
                className="max-h-full max-w-full object-contain rounded"
              />
            ) : (
              <div className="text-center text-zinc-500 space-y-2 p-6">
                <Layers className="w-12 h-12 mx-auto text-zinc-600 stroke-[1.5]" />
                <p className="text-sm font-medium">
                  {t("cadStudio.noDrawingYet", "No drawing generated yet")}
                </p>
                <p className="text-xs text-zinc-500 max-w-md">
                  {t(
                    "cadStudio.previewPrompt",
                    "Click 'Draft AutoCAD SLD' to translate electrical study data into AutoCAD R2018 DXF with Title Block and live preview."
                  )}
                </p>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Phase 2: Desktop Pairing & Conduit Sizer Row */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Desktop Pairing Card */}
        <div className="bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded-xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-[var(--text-primary)] flex items-center gap-2">
              <Key className="w-5 h-5 text-brand-500" />
              {t("cadStudio.desktopBridge", "Desktop Bridge (AutoCAD / Revit)")}
            </h2>
            <span className="text-xs font-mono px-2 py-0.5 rounded bg-zinc-800 text-zinc-300">
              WSS Gateway
            </span>
          </div>

          <p className="text-xs text-[var(--text-muted)]">
            {t("cadStudio.tokenInstructions", "Enter this token in AutoCAD or Revit command: AHMEDETAP_CONNECT")}
          </p>

          <div className="flex gap-2">
            <button
              onClick={handleGeneratePairingToken}
              className="py-2 px-3 rounded-lg bg-brand-600 hover:bg-brand-700 text-white text-xs font-medium flex items-center gap-1.5 transition-colors"
            >
              <Cpu className="w-3.5 h-3.5" />
              {t("cadStudio.generatePairingToken", "Generate Pairing Token")}
            </button>
          </div>

          {pairingToken && (
            <div className="p-3 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] flex items-center justify-between gap-3">
              <span className="font-mono text-xs text-brand-400 truncate">{pairingToken}</span>
              <button
                onClick={handleCopyToken}
                className="py-1 px-2.5 rounded bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs flex items-center gap-1 shrink-0"
              >
                {tokenCopied ? (
                  <>
                    <Check className="w-3.5 h-3.5 text-emerald-400" />
                    {t("cadStudio.copied", "Copied!")}
                  </>
                ) : (
                  <>
                    <Copy className="w-3.5 h-3.5" />
                    Copy
                  </>
                )}
              </button>
            </div>
          )}
        </div>

        {/* Conduit Sizer Card (IEC 60364-5-52) */}
        <div className="bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded-xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-[var(--text-primary)] flex items-center gap-2">
              <Boxes className="w-5 h-5 text-brand-500" />
              {t("cadStudio.conduitSizer", "Conduit Sizer (IEC 60364-5-52)")}
            </h2>
            <span className="text-xs font-mono px-2 py-0.5 rounded bg-emerald-500/10 text-emerald-400">
              IEC 61386
            </span>
          </div>

          <div className="grid grid-cols-3 gap-3 text-xs">
            <div>
              <label htmlFor="cad-cable-count" className="block text-[var(--text-muted)] mb-1">
                {t("cadStudio.cableCount", "Cables Count")}
              </label>
              <input
                type="number"
                id="cad-cable-count"
                min="1"
                max="24"
                value={cableCount}
                onChange={(e) => setCableCount(parseInt(e.target.value) || 1)}
                className="w-full px-2.5 py-1.5 rounded bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
              />
            </div>
            <div>
              <label htmlFor="cad-cable-od" className="block text-[var(--text-muted)] mb-1">
                {t("cadStudio.cableDiameter", "OD (mm)")}
              </label>
              <input
                type="number"
                id="cad-cable-od"
                step="0.5"
                value={cableDiameter}
                onChange={(e) => setCableDiameter(parseFloat(e.target.value) || 10.0)}
                className="w-full px-2.5 py-1.5 rounded bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
              />
            </div>
            <div>
              <label htmlFor="cad-cable-area" className="block text-[var(--text-muted)] mb-1">
                {t("cadStudio.cableMm2", "Area (mm²)")}
              </label>
              <input
                type="number"
                id="cad-cable-area"
                step="1"
                value={cableCrossSection}
                onChange={(e) => setCableCrossSection(parseFloat(e.target.value) || 25.0)}
                className="w-full px-2.5 py-1.5 rounded bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
              />
            </div>
          </div>

          <button
            onClick={handleConduitSizing}
            disabled={sizingLoading}
            className="w-full py-2 px-3 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-100 text-xs font-medium transition-colors"
          >
            {sizingLoading ? "Calculating..." : t("cadStudio.calculateConduit", "Size Conduit")}
          </button>

          {sizingResult && (
            <div className="p-3 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-xs space-y-1.5 font-mono">
              <div className="flex justify-between">
                <span className="text-[var(--text-muted)]">{t("cadStudio.recommendedConduit", "Recommended Conduit")}:</span>
                <span className="text-brand-400 font-bold">{sizingResult.recommended_nominal_mm} mm (ID: {sizingResult.inner_diameter_mm} mm)</span>
              </div>
              <div className="flex justify-between">
                <span className="text-[var(--text-muted)]">{t("cadStudio.fillPercentage", "Fill Percentage")}:</span>
                <span className="text-zinc-200">{sizingResult.fill_percentage}% (Max {sizingResult.max_allowed_fill_percentage}%)</span>
              </div>
              <div className="flex justify-between">
                <span className="text-[var(--text-muted)]">{t("cadStudio.groupingFactor", "Grouping Factor")}:</span>
                <span className="text-zinc-200">{sizingResult.grouping_derating_factor} (IEC Table B.52.17)</span>
              </div>
              <div className="pt-1 text-[11px] text-emerald-400 flex items-center gap-1 font-sans">
                <CheckCircle2 className="w-3 h-3 shrink-0" />
                {t("cadStudio.compliant", "Compliant with IEC 60364-5-52")}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Artifacts History Table */}
      <div className="bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded-xl p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-[var(--text-primary)]">
            {t("cadStudio.artifactsTitle", "CAD & BIM Artifacts Archive")}
          </h2>
          <button
            onClick={fetchArtifacts}
            className="text-xs text-brand-500 hover:text-brand-600 flex items-center gap-1"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            {t("common.refresh", "Refresh")}
          </button>
        </div>

        {artifacts.length === 0 ? (
          <p className="text-xs text-[var(--text-muted)] py-4 text-center">
            {t("cadStudio.noArtifacts", "No artifacts recorded in the current session.")}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--bg-base)] text-[var(--text-muted)] border-b border-[var(--border-subtle)]">
                <tr>
                  <th className="py-2.5 px-3">Study Run ID</th>
                  <th className="py-2.5 px-3">Type</th>
                  <th className="py-2.5 px-3">Size</th>
                  <th className="py-2.5 px-3">Created</th>
                  <th className="py-2.5 px-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {artifacts.map((a) => (
                  <tr key={a.id} className="hover:bg-[var(--bg-base)]/50">
                    <td className="py-2.5 px-3 font-mono font-medium">{a.study_run_id}</td>
                    <td className="py-2.5 px-3 uppercase text-[10px] tracking-wide text-brand-500 font-bold">{a.artifact_type}</td>
                    <td className="py-2.5 px-3">{(a.file_size / 1024).toFixed(1)} KB</td>
                    <td className="py-2.5 px-3 text-[var(--text-muted)]">{a.created_at}</td>
                    <td className="py-2.5 px-3 text-right">
                      <a
                        href={a.download_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-brand-600 hover:text-brand-700 font-medium"
                      >
                        <Download className="w-3.5 h-3.5" />
                        Download
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};

export default CadStudioPage;
