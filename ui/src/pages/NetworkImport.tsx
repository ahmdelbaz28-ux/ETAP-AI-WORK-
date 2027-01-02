import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Download,
  FileJson,
  FileSpreadsheet,
  Loader2,
  Upload,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router";
import { Badge, Button, Card, CardSection } from "../components/ui";
import { useNotify } from "../context/NotificationContext";
import {
  commitNetworkImport,
  getProject,
  type NetworkImportFormat,
  type NetworkImportPreview,
  previewNetworkImport,
} from "../lib/api";

type ImportIssue = NetworkImportPreview["errors"][number];

const MAX_FILE_BYTES = 2_000_000;

/** The format of a chosen file comes from its extension; anything else is not accepted silently. */
export function formatFromFileName(name: string): NetworkImportFormat | null {
  const lower = name.toLowerCase();
  if (lower.endsWith(".json")) return "json";
  if (lower.endsWith(".csv")) return "csv";
  return null;
}

async function readExample(path: string): Promise<string> {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.text();
}

export default function NetworkImport() {
  const { projectId = "" } = useParams<{ projectId: string }>();
  const { t } = useTranslation();
  const { notify } = useNotify();

  const [projectName, setProjectName] = useState<string>("");
  const [existingBusCount, setExistingBusCount] = useState<number | null>(null);
  const [content, setContent] = useState("");
  const [format, setFormat] = useState<NetworkImportFormat | "">("");
  const [fileName, setFileName] = useState("");
  const [preview, setPreview] = useState<NetworkImportPreview | null>(null);
  const [previewedContent, setPreviewedContent] = useState<string | null>(null);
  const [previewedFormat, setPreviewedFormat] = useState<NetworkImportFormat | "">("");
  const [previewing, setPreviewing] = useState(false);
  const [approved, setApproved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    if (!projectId) return;
    getProject(projectId)
      .then((project) => {
        setProjectName(project.name);
        const buses = (project.system_config?.buses as unknown[] | undefined) ?? null;
        setExistingBusCount(Array.isArray(buses) ? buses.length : null);
      })
      .catch(() => setProjectName(""));
  }, [projectId]);

  const contentChangedSincePreview =
    preview !== null && (previewedContent !== content || previewedFormat !== format);
  const canSave =
    preview?.valid === true &&
    preview.import_hash !== null &&
    approved &&
    !contentChangedSincePreview &&
    !saving;

  const loadText = useCallback((text: string, nextFormat: NetworkImportFormat, name: string) => {
    setContent(text);
    setFormat(nextFormat);
    setFileName(name);
    setPreview(null);
    setPreviewedContent(null);
    setPreviewedFormat("");
    setApproved(false);
    setSaved(false);
  }, []);

  const onFile = useCallback(
    async (file: File | undefined) => {
      if (!file) return;
      const fromName = formatFromFileName(file.name);
      if (!fromName) {
        notify("error", t("networkImport.errors.unsupportedFile"));
        return;
      }
      if (file.size > MAX_FILE_BYTES) {
        notify("error", t("networkImport.errors.fileTooLarge"));
        return;
      }
      loadText(await file.text(), fromName, file.name);
    },
    [loadText, notify, t],
  );

  const runPreview = useCallback(async () => {
    if (!format || !content.trim()) {
      notify("error", t("networkImport.errors.nothingToPreview"));
      return;
    }
    setPreviewing(true);
    setApproved(false);
    try {
      const result = await previewNetworkImport(projectId, format, content);
      setPreview(result);
      setPreviewedContent(content);
      setPreviewedFormat(format);
      setSaved(false);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      notify("error", t("networkImport.errors.previewFailed", { message: msg }));
    } finally {
      setPreviewing(false);
    }
  }, [content, format, notify, projectId, t]);

  const save = useCallback(async () => {
    if (!preview?.import_hash || !format) return;
    setSaving(true);
    try {
      await commitNetworkImport(projectId, format, content, preview.import_hash);
      setSaved(true);
      notify("success", t("networkImport.saved.title"));
    } catch (e) {
      const status = typeof e === "object" && e !== null && "status" in e ? Number(e.status) : 0;
      if (status === 409) {
        setPreview(null);
        setPreviewedContent(null);
        setPreviewedFormat("");
        setApproved(false);
        notify("error", t("networkImport.errors.changedAfterPreview"));
      } else if (status === 428) {
        notify("error", t("networkImport.errors.approvalRequired"));
      } else if (status === 422) {
        setPreview(null);
        setPreviewedContent(null);
        setPreviewedFormat("");
        setApproved(false);
        notify("error", t("networkImport.errors.invalidOnSave"));
      } else {
        const msg = e instanceof Error ? e.message : String(e);
        notify("error", t("networkImport.errors.saveFailed", { message: msg }));
      }
    } finally {
      setSaving(false);
    }
  }, [content, format, notify, preview, projectId, t]);

  const summary = preview?.valid ? preview.summary : null;
  const issueList = useMemo(() => preview?.errors ?? [], [preview]);
  const warningList = useMemo(() => preview?.warnings ?? [], [preview]);

  return (
    <div className="space-y-6" data-testid="network-import-page">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <Link
            to="/advanced/projects"
            className="p-2.5 rounded-xl bg-brand-500/10 border border-brand-500/20 hover:bg-brand-500/20"
            aria-label={t("networkImport.backToProjects")}
            data-testid="network-import-back"
          >
            <ArrowLeft className="w-5 h-5 text-brand-400 rtl:rotate-180" />
          </Link>
          <div className="min-w-0">
            <h2 className="text-2xl font-bold text-[var(--text-primary)]">
              {t("networkImport.title")}
            </h2>
            <p
              className="text-sm text-[var(--text-tertiary)] truncate"
              data-testid="network-import-project-name"
            >
              {projectName || projectId}
            </p>
          </div>
        </div>
      </div>

      <Card padding="md" variant="bordered">
        <CardSection>
          <h3 className="text-sm font-semibold text-[var(--text-primary)] mb-3">
            {t("networkImport.source.title")}
          </h3>
          <p className="text-xs text-[var(--text-muted)] mb-4">{t("networkImport.source.help")}</p>
          <div className="flex flex-wrap items-center gap-2 mb-4">
            <label className="inline-flex items-center gap-2 px-3 py-2 rounded-lg bg-[var(--bg-input)] border border-[var(--border-primary)] text-sm text-[var(--text-primary)] cursor-pointer hover:border-brand-500">
              <Upload className="w-4 h-4" />
              <span>{t("networkImport.source.chooseFile")}</span>
              <input
                type="file"
                accept=".json,.csv,application/json,text/csv"
                className="hidden"
                data-testid="network-import-file"
                onChange={(e) => void onFile(e.target.files?.[0])}
              />
            </label>
            <Button
              variant="ghost"
              size="sm"
              icon={FileJson}
              data-testid="network-import-example-json"
              onClick={() =>
                void readExample("/templates/ieee9_bus.json").then(
                  (text) => loadText(text, "json", "ieee9_bus.json"),
                  (e) => notify("error", String(e)),
                )
              }
            >
              {t("networkImport.source.loadExample", { format: "JSON" })}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              icon={FileSpreadsheet}
              data-testid="network-import-example-csv"
              onClick={() =>
                void readExample("/templates/ieee9_bus.csv").then(
                  (text) => loadText(text, "csv", "ieee9_bus.csv"),
                  (e) => notify("error", String(e)),
                )
              }
            >
              {t("networkImport.source.loadExample", { format: "CSV" })}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              icon={Download}
              data-testid="network-import-template-json"
              onClick={() =>
                void readExample("/templates/network_template.json").then(
                  (text) => loadText(text, "json", "network_template.json"),
                  (e) => notify("error", String(e)),
                )
              }
            >
              {t("networkImport.source.loadTemplate", { format: "JSON" })}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              icon={Download}
              data-testid="network-import-template-csv"
              onClick={() =>
                void readExample("/templates/network_template.csv").then(
                  (text) => loadText(text, "csv", "network_template.csv"),
                  (e) => notify("error", String(e)),
                )
              }
            >
              {t("networkImport.source.loadTemplate", { format: "CSV" })}
            </Button>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-6 gap-3">
            <div className="lg:col-span-1">
              <label
                htmlFor="network-import-format"
                className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5"
              >
                {t("networkImport.source.format")}
              </label>
              <select
                id="network-import-format"
                data-testid="network-import-format"
                value={format}
                onChange={(e) => {
                  setFormat(e.target.value as NetworkImportFormat | "");
                  setSaved(false);
                }}
                className="w-full px-2 py-2 bg-[var(--bg-input)] border border-[var(--border-primary)] rounded-lg text-sm text-[var(--text-primary)]"
              >
                <option value="">{t("networkImport.source.formatUnset")}</option>
                <option value="json">JSON</option>
                <option value="csv">CSV</option>
              </select>
            </div>
            <div className="lg:col-span-5">
              <label
                htmlFor="network-import-content"
                className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5"
              >
                {t("networkImport.source.content")}
              </label>
              <textarea
                id="network-import-content"
                data-testid="network-import-content"
                value={content}
                spellCheck={false}
                rows={12}
                placeholder={fileName || t("networkImport.source.placeholder")}
                onChange={(e) => {
                  setContent(e.target.value);
                  setFileName("");
                  setSaved(false);
                }}
                className="w-full px-3 py-2 bg-[var(--bg-input)] border border-[var(--border-primary)] rounded-lg text-xs font-mono text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20 outline-none resize-y"
              />
            </div>
          </div>
          <div className="flex items-center gap-3 mt-4">
            <Button
              variant="secondary"
              size="sm"
              icon={previewing ? Loader2 : undefined}
              data-testid="network-import-preview"
              onClick={() => void runPreview()}
              disabled={previewing || !content.trim() || !format}
              className={previewing ? "animate-pulse" : ""}
            >
              {previewing ? t("networkImport.preview.running") : t("networkImport.preview.button")}
            </Button>
            {existingBusCount !== null && (
              <span
                className="text-xs text-amber-400 inline-flex items-center gap-1"
                data-testid="network-import-existing"
              >
                <AlertTriangle className="w-3.5 h-3.5" />
                {t("networkImport.source.existingNetwork", { count: existingBusCount })}
              </span>
            )}
          </div>
        </CardSection>
      </Card>

      {preview && (
        <Card padding="md" variant="bordered" data-testid="network-import-preview-result">
          <CardSection>
            <div className="flex items-center gap-2 mb-3">
              {preview.valid ? (
                <CheckCircle2 className="w-5 h-5 text-emerald-400" />
              ) : (
                <XCircle className="w-5 h-5 text-red-400" />
              )}
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                {preview.valid
                  ? t("networkImport.preview.validTitle")
                  : t("networkImport.preview.invalidTitle")}
              </h3>
              <Badge variant={preview.valid ? "success" : "danger"} size="sm">
                {preview.valid
                  ? t("networkImport.preview.valid")
                  : t("networkImport.preview.invalid")}
              </Badge>
            </div>

            {issueList.length > 0 && (
              <ul className="space-y-1.5 mb-4" data-testid="network-import-errors">
                {issueList.map((issue: ImportIssue) => (
                  <li
                    key={`${issue.where}-${issue.message}`}
                    className="text-xs text-red-400 flex flex-wrap gap-x-2"
                  >
                    <span className="font-mono">{issue.where}</span>
                    <span>{issue.message}</span>
                    {issue.suggestion && (
                      <span className="text-[var(--text-secondary)]">
                        {t("networkImport.preview.didYouMean", { field: issue.suggestion })}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )}

            {warningList.length > 0 && (
              <details className="mb-4" data-testid="network-import-warnings">
                <summary className="text-xs text-amber-400 cursor-pointer inline-flex items-center gap-1">
                  <AlertTriangle className="w-3.5 h-3.5" />
                  {t("networkImport.preview.warningsTitle", { count: warningList.length })}
                </summary>
                <ul className="mt-2 space-y-1">
                  {warningList.map((warning: ImportIssue) => (
                    <li
                      key={`${warning.where}-${warning.message}`}
                      className="text-xs text-[var(--text-secondary)] flex flex-wrap gap-x-2"
                    >
                      <span className="font-mono">{warning.where}</span>
                      <span>{warning.message}</span>
                      {warning.suggestion && (
                        <span>
                          {t("networkImport.preview.didYouMean", { field: warning.suggestion })}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </details>
            )}

            {summary && (
              <>
                <div
                  className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs mb-4"
                  data-testid="network-import-summary"
                >
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.buses")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.bus_count}
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.lines")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.line_count}
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.transformers")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.transformer_count}
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.baseMva")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.base_mva}
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.slack")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.slack_bus_ids.join(", ") || "—"}
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.totalLoad")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.total_load_mw} MW
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.totalGeneration")}
                    </div>
                    <div className="text-base font-semibold text-[var(--text-primary)]">
                      {summary.total_generation_mw} MW
                    </div>
                  </div>
                  <div className="p-2 rounded bg-[var(--bg-input)]">
                    <div className="text-[var(--text-muted)]">
                      {t("networkImport.summary.voltageLevels")}
                    </div>
                    <div className="text-xs text-[var(--text-primary)]">
                      {summary.voltage_levels_kv.join(" / ")} kV
                    </div>
                  </div>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-xs" data-testid="network-import-bus-table">
                    <thead>
                      <tr className="text-left text-[var(--text-muted)]">
                        <th className="py-1 pr-3">{t("networkImport.summary.busId")}</th>
                        <th className="py-1 pr-3">{t("networkImport.summary.busName")}</th>
                        <th className="py-1 pr-3">kV</th>
                        <th className="py-1 pr-3">{t("networkImport.summary.busType")}</th>
                        <th className="py-1 pr-3">V (pu)</th>
                        <th className="py-1 pr-3">P (MW)</th>
                        <th className="py-1 pr-3">Q (Mvar)</th>
                        <th className="py-1 pr-3">{t("networkImport.summary.generation")} (MW)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {summary.buses.map((bus) => (
                        <tr
                          key={bus.bus_id}
                          className="border-t border-[var(--border-primary)] text-[var(--text-primary)]"
                        >
                          <td className="py-1 pr-3 font-mono">{bus.bus_id}</td>
                          <td className="py-1 pr-3">{bus.name}</td>
                          <td className="py-1 pr-3">{bus.base_kv}</td>
                          <td className="py-1 pr-3">{bus.bus_type}</td>
                          <td className="py-1 pr-3">{bus.voltage_magnitude}</td>
                          <td className="py-1 pr-3">{bus.load_mw}</td>
                          <td className="py-1 pr-3">{bus.load_mvar}</td>
                          <td className="py-1 pr-3">{bus.generation_mw}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p
                  className="text-[10px] font-mono text-[var(--text-muted)] mt-3"
                  data-testid="network-import-hash"
                >
                  {t("networkImport.preview.fingerprint")}: {preview.import_hash}
                </p>
              </>
            )}
          </CardSection>
        </Card>
      )}

      {contentChangedSincePreview && (
        <p className="text-xs text-amber-400" data-testid="network-import-changed">
          {t("networkImport.preview.changedSincePreview")}
        </p>
      )}

      <Card padding="md" variant="bordered" data-testid="network-import-approval">
        <CardSection>
          <h3 className="text-sm font-semibold text-[var(--text-primary)] mb-3">
            {t("networkImport.approval.title")}
          </h3>
          <label className="flex items-start gap-2 text-sm text-[var(--text-secondary)] cursor-pointer">
            <input
              type="checkbox"
              data-testid="network-import-approve"
              checked={approved}
              disabled={!preview?.valid || saved}
              onChange={(e) => setApproved(e.target.checked)}
              className="mt-0.5"
            />
            <span>{t("networkImport.approval.label", { project: projectName || projectId })}</span>
          </label>
          <div className="flex items-center gap-3 mt-4">
            <Button
              variant="primary"
              size="sm"
              icon={saving ? Loader2 : CheckCircle2}
              data-testid="network-import-save"
              onClick={() => void save()}
              disabled={!canSave || saved}
              className={saving ? "animate-pulse" : ""}
            >
              {saved
                ? t("networkImport.saved.title")
                : saving
                  ? t("networkImport.approval.saving")
                  : t("networkImport.approval.save")}
            </Button>
            {saved && (
              <Link
                to="/assistant"
                className="text-xs text-brand-400 underline"
                data-testid="network-import-open-chat"
              >
                {t("networkImport.saved.openChat")}
              </Link>
            )}
          </div>
          {!preview?.valid && (
            <p className="text-xs text-[var(--text-muted)] mt-2">
              {t("networkImport.approval.needsValidPreview")}
            </p>
          )}
        </CardSection>
      </Card>
    </div>
  );
}
