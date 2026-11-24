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
} from "lucide-react";
import { API_BASE_URL } from "../lib/api-base-url";

interface CadArtifact {
  id: string;
  study_run_id: string;
  artifact_type: string;
  file_key: string;
  file_size: number;
  created_at: string;
  download_url: string;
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

  useEffect(() => {
    fetchArtifacts();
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
      fetchArtifacts();
    } catch (err: any) {
      setError(err.message || "An unexpected error occurred.");
    } finally {
      setLoading(false);
    }
  };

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
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
            <ShieldCheck className="w-3.5 h-3.5" />
            {t("cadStudio.status", "Standard IEC 60364 & IEEE 3002.7")}
          </span>
        </div>
      </div>

      {/* Main Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Controls Column */}
        <div className="bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded-xl p-5 space-y-4">
          <h2 className="text-base font-semibold text-[var(--text-primary)] flex items-center gap-2">
            <FileText className="w-5 h-5 text-brand-500" />
            {t("cadStudio.drawingParameters", "Drawing & Project Parameters")}
          </h2>

          <div className="space-y-3 text-sm">
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                {t("cadStudio.projectName", "Project Name")}
              </label>
              <input
                type="text"
                value={projectName}
                onChange={(e) => setProjectName(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                {t("cadStudio.clientName", "Client / Facility Name")}
              </label>
              <input
                type="text"
                value={clientName}
                onChange={(e) => setClientName(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                {t("cadStudio.studyRunId", "Verified Study Run ID")}
              </label>
              <input
                type="text"
                value={studyRunId}
                onChange={(e) => setStudyRunId(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[var(--bg-base)] border border-[var(--border-subtle)] text-[var(--text-primary)] font-mono text-xs focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
            </div>
          </div>

          <div className="pt-2">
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
