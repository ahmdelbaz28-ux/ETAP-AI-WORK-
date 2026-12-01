import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Database,
  Download,
  ExternalLink,
  FileBarChart,
  Upload,
} from "lucide-react";
import { Suspense, lazy, useState } from "react";
import { useTranslation } from "react-i18next";
import { API_BASE_URL } from "../../lib/api-config";
import { getAuthToken } from "../../lib/tokenStorage";
import { type ResultEntry, useChatStore } from "../../store/chatStore";
import { formatTimestamp24 } from "../../utils/helpers";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card, CardHeader, CardSection } from "../ui/Card";
import {
  extractArcFlashSummary,
  extractLoadingProfile,
  extractTccCurves,
  extractVoltageProfile,
  resolveStudyStandard,
} from "../viewer/payload";

const LazyResultsCharts = lazy(() => import("../viewer/ResultsCharts"));

export interface ResultCardProps {
  readonly result: ResultEntry;
  readonly testIdPrefix?: string;
}

const EXPORT_FORMATS = ["pdf", "excel", "csv", "json"] as const;
type ExportFormat = (typeof EXPORT_FORMATS)[number];

/**
 * ResultCard — Secure card component for displaying study, import, or export results.
 *
 * Security Guarantees:
 * - Loads payloads strictly through ResultStore (`GET /api/v1/results/{result_id}`)
 * - Zero direct disk path access
 * - Zero `dangerouslySetInnerHTML` — all fields escaped via standard React JSX
 * - Sanitizes displayed filenames and metadata
 * - Provides verified exports via `POST /api/v1/export/{project_id}/{format}` with X-Result-ID tracking
 */
export function ResultCard({ result, testIdPrefix = "" }: ResultCardProps) {
  const { t } = useTranslation();
  const selectResult = useChatStore((s) => s.selectResult);
  const loadResult = useChatStore((s) => s.loadResult);
  const addResult = useChatStore((s) => s.addResult);

  const [exportingFormat, setExportingFormat] = useState<ExportFormat | null>(null);
  const [exportedResultId, setExportedResultId] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [showCharts, setShowCharts] = useState(true);

  const open = () => {
    selectResult(result.resultId);
    if (!result.loading && !result.loaded) void loadResult(result.resultId);
  };

  const isImport = result.tool === "data_import" || result.tool === "import";
  const isExport = result.tool === "data_export" || result.tool === "export";

  let cardTitle = result.tool ?? t("chat.studyResultFallback", "Study result");
  if (isImport) {
    cardTitle = t("chat.dataImportResult", "Data Import Result");
  } else if (isExport) {
    cardTitle = t("chat.dataExportResult", "Data Export Result");
  }

  let icon = <FileBarChart className="w-4 h-4 text-indigo-400" />;
  if (isImport) {
    icon = <Upload className="w-4 h-4 text-emerald-400" />;
  } else if (isExport) {
    icon = <Download className="w-4 h-4 text-sky-400" />;
  }

  const summary = result.summary ?? {};
  const hasChartData =
    extractVoltageProfile(summary).length > 0 ||
    extractLoadingProfile(summary).length > 0 ||
    extractTccCurves(summary).length > 0 ||
    extractArcFlashSummary(summary) !== null;
  let fileName: string | null = null;
  if (typeof summary.filename === "string") {
    fileName = summary.filename;
  } else if (typeof summary.file_name === "string") {
    fileName = summary.file_name;
  }

  let format: string | null = null;
  if (typeof summary.format === "string") {
    format = summary.format;
  } else if (typeof summary.export_type === "string") {
    format = summary.export_type;
  }
  const busesCount = typeof summary.buses_count === "number" ? summary.buses_count : null;
  const branchesCount = typeof summary.branches_count === "number" ? summary.branches_count : null;
  const recordsImported =
    typeof summary.records_imported === "number" ? summary.records_imported : null;

  const projectId =
    (typeof summary.project_id === "string" && summary.project_id) ||
    (typeof result.project_id === "string" && result.project_id) ||
    (typeof summary.project_name === "string" && summary.project_name) ||
    result.resultId ||
    "default";

  const handleExport = async (fmt: ExportFormat) => {
    setExportingFormat(fmt);
    setExportError(null);

    try {
      const token = getAuthToken();
      const res = await fetch(
        `${ API_BASE_URL }/api/v1/export/${ encodeURIComponent(projectId) }/${ encodeURIComponent(fmt) }`,
        {
          method: "POST",
          headers: {
            ...(token ? { Authorization: `Bearer ${ token }` } : {}),
          },
        },
      );

      const xResultId =
        res.headers.get("x-result-id") ||
        res.headers.get("X-Result-ID") ||
        (
          await res
            .clone()
            .json()
            .catch(() => null)
        )?.result_id ||
        null;

      if (xResultId) {
        setExportedResultId(xResultId);
        addResult({
          resultId: xResultId,
          project_id: projectId,
          tool: "data_export",
          summary: {
            file_name: `${ projectId }_results.${ fmt === "excel" ? "xlsx" : fmt }`,
            export_type: fmt,
            project_id: projectId,
            source_result_id: result.resultId,
          },
          loaded: true,
          loading: false,
        });
      }

      if (!res.ok) {
        const errorText = await res.text().catch(() => "");
        throw new Error(`Export failed (${ res.status }): ${ errorText || res.statusText }`);
      }

      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${ projectId }_results.${ fmt === "excel" ? "xlsx" : fmt }`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(err instanceof Error ? err.message : "Export failed");
    } finally {
      setExportingFormat(null);
    }
  };

  const standard = resolveStudyStandard(result.tool, result.summary);
  const isValidated = Boolean(standard);

  const summaryMetrics: Array<{ label: string; value: string }> = [];
  if (typeof summary.total_load_mw === "number") {
    summaryMetrics.push({ label: t("chat.totalLoad", "Total Load"), value: `${ summary.total_load_mw } MW` });
  }
  if (typeof summary.total_losses_mw === "number") {
    summaryMetrics.push({ label: t("chat.totalLosses", "Total Losses"), value: `${ summary.total_losses_mw } MW` });
  }
  if (typeof summary.min_voltage_pu === "number") {
    summaryMetrics.push({ label: t("chat.minVoltage", "Min Voltage"), value: `${ summary.min_voltage_pu } p.u.` });
  }
  if (typeof summary.max_voltage_pu === "number") {
    summaryMetrics.push({ label: t("chat.maxVoltage", "Max Voltage"), value: `${ summary.max_voltage_pu } p.u.` });
  }
  if (typeof summary.fault_current_ka === "number") {
    summaryMetrics.push({ label: t("chat.faultCurrent", "Fault Current"), value: `${ summary.fault_current_ka } kA` });
  }
  if (typeof summary.incident_energy_cal_cm2 === "number") {
    summaryMetrics.push({ label: t("chat.incidentEnergy", "Incident Energy"), value: `${ summary.incident_energy_cal_cm2 } cal/cm²` });
  }
  if (typeof summary.converged === "boolean") {
    summaryMetrics.push({
      label: t("chat.convergedLabel", "Converged"),
      value: summary.converged ? "✓" : "✕",
    });
  }

  return (
    <Card padding="sm" data-testid={`${ testIdPrefix }result-card-${ result.resultId }`}>
      <CardHeader
        title={cardTitle}
        subtitle={
          <span className="inline-flex items-center gap-2 font-mono">
            <bdi dir="ltr">{result.resultId.slice(0, 16)}…</bdi>
            {result.ts && (
              <bdi dir="ltr" className="text-[var(--text-tertiary)]">
                {formatTimestamp24(result.ts).slice(11)}
              </bdi>
            )}
          </span>
        }
        icon={icon}
        action={
          <Badge variant={isValidated ? "success" : "warning"} dot>
            {isValidated ? t("chat.validated", "Validated") : t("chat.unverified", "Unverified")}
          </Badge>
        }
      />
      <CardSection>
        {/* Verification & Standards Banner */}
        <div
          className={`mb-3 p-2 rounded text-xs flex items-center justify-between border ${ isValidated
            ? "bg-emerald-950/20 border-emerald-800/40 text-emerald-300"
            : "bg-amber-950/20 border-amber-800/40 text-amber-300"
            }`}
          data-testid={`${ testIdPrefix }validation-banner-${ result.resultId }`}
        >
          <div className="flex items-center gap-1.5 truncate">
            {isValidated ? (
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
            ) : (
              <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" />
            )}
            <span className="font-medium truncate">
              {isValidated
                ? `${ standard } • ${ t("chat.verifiableVia", "Verifiable via claims_audit") }`
                : t("chat.unverifiedCalc", "Unverified Engine Calculation")}
            </span>
          </div>
          <a
            href="/docs/VALIDATION_REPORT.md"
            target="_blank"
            rel="noreferrer"
            className="flex items-center gap-0.5 text-xs underline opacity-80 hover:opacity-100 shrink-0 ms-2 min-h-[44px]"
            title="View Scientific Validation Report"
          >
            <span>{t("chat.report", "Report")}</span>
            <ExternalLink className="w-3 h-3" />
          </a>
        </div>

        {summaryMetrics.length > 0 && (
          <div
            className="grid grid-cols-2 sm:grid-cols-3 gap-2 mb-3 text-xs"
            data-testid={`${ testIdPrefix }result-card-summary-${ result.resultId }`}
          >
            {summaryMetrics.slice(0, 6).map((m) => (
              <div
                key={m.label}
                className="p-2 rounded bg-[var(--bg-muted)] border border-[var(--border-primary)]"
              >
                <div className="text-[var(--text-tertiary)] truncate">{m.label}</div>
                <div className="font-mono font-semibold text-[var(--text-primary)] mt-0.5">
                  <bdi dir="ltr">{m.value}</bdi>
                </div>
              </div>
            ))}
          </div>
        )}

        {fileName && (
          <div className="mb-2 text-xs text-[var(--text-secondary)] truncate flex items-center gap-1">
            <Database className="w-3.5 h-3.5 opacity-70" />
            <span className="font-medium truncate"><bdi dir="ltr">{fileName}</bdi></span>
            {format && (
              <span className="uppercase text-xs px-1.5 py-0.5 rounded bg-[var(--bg-muted)]">
                <bdi dir="ltr">{format}</bdi>
              </span>
            )}
          </div>
        )}

        {(busesCount !== null || branchesCount !== null || recordsImported !== null) && (
          <div className="grid grid-cols-2 gap-2 my-2 text-xs bg-[var(--bg-muted)] p-2 rounded">
            {recordsImported !== null && (
              <div>
                <span className="text-[var(--text-tertiary)]">{t("chat.recordsLabel", "Records")}: </span>
                <span className="font-semibold text-[var(--text-primary)]"><bdi dir="ltr">{recordsImported}</bdi></span>
              </div>
            )}
            {busesCount !== null && (
              <div>
                <span className="text-[var(--text-tertiary)]">{t("chat.busesLabel", "Buses")}: </span>
                <span className="font-semibold text-[var(--text-primary)]"><bdi dir="ltr">{busesCount}</bdi></span>
              </div>
            )}
            {branchesCount !== null && (
              <div>
                <span className="text-[var(--text-tertiary)]">{t("chat.branchesLabel", "Branches")}: </span>
                <span className="font-semibold text-[var(--text-primary)]"><bdi dir="ltr">{branchesCount}</bdi></span>
              </div>
            )}
          </div>
        )}

        {result.error && <div className="text-xs text-rose-500 mb-2">{result.error}</div>}

        <div className="flex items-center justify-end gap-2 mb-3">
          {hasChartData && (
            <Button
              size="sm"
              variant="ghost"
              icon={BarChart3}
              onClick={() => setShowCharts((prev) => !prev)}
              className="min-h-[44px]"
              data-testid={`${ testIdPrefix }result-card-charts-toggle-${ result.resultId }`}
            >
              {showCharts ? t("chat.hideCharts", "Hide Charts") : t("chat.showCharts", "Charts")}
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            onClick={open}
            className="min-h-[44px]"
            data-testid={`${ testIdPrefix }open-result-${ result.resultId }`}
          >
            {t("chat.viewDetails", "View Details")}
          </Button>
        </div>

        {showCharts && hasChartData && (
          <div
            className="mb-3 pt-2 border-t border-[var(--border-primary)] max-h-[220px] overflow-hidden"
            data-testid={`${ testIdPrefix }result-card-inline-charts`}
          >
            <Suspense fallback={<div className="text-xs text-[var(--text-muted)] py-2">...</div>}>
              <LazyResultsCharts summary={summary} compact />
            </Suspense>
          </div>
        )}

        {/* Export Formats with X-Result-ID tracking */}
        <div
          className="pt-2 border-t border-[var(--border-primary)]"
          data-testid={`${ testIdPrefix }export-section-${ result.resultId }`}
        >
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-xs font-medium text-[var(--text-tertiary)] flex items-center gap-1">
              <Download className="w-3.5 h-3.5" />
              <span>{t("chat.exportResults", "Export results")}</span>
            </span>
          </div>
          <div
            className="flex flex-wrap items-center gap-1.5"
            data-testid={`${ testIdPrefix }export-buttons-${ result.resultId }`}
          >
            {EXPORT_FORMATS.map((fmt) => (
              <Button
                key={fmt}
                size="sm"
                variant="outline"
                loading={exportingFormat === fmt}
                disabled={exportingFormat !== null}
                onClick={() => void handleExport(fmt)}
                className="min-h-[44px]"
                data-testid={`${ testIdPrefix }export-${ fmt }-btn`}
              >
                {fmt === "excel" ? "Excel" : fmt.toUpperCase()}
              </Button>
            ))}
          </div>

          {exportedResultId && (
            <div
              className="mt-2 text-xs flex items-center justify-between p-2 rounded bg-[var(--bg-muted)] border border-[var(--border-primary)]"
              data-testid={`${ testIdPrefix }x-result-id-display`}
            >
              <span className="text-[var(--text-tertiary)] font-mono">X-Result-ID:</span>
              <span
                className="font-mono text-xs font-semibold text-brand-400"
                data-testid={`${ testIdPrefix }exported-result-id`}
              >
                {exportedResultId}
              </span>
            </div>
          )}

          {exportError && (
            <div className="mt-1.5 text-xs text-rose-500" data-testid={`${ testIdPrefix }export-error`}>
              {exportError}
            </div>
          )}
        </div>
      </CardSection>
    </Card>
  );
}
