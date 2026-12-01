import { Activity, CheckCircle2, ChevronDown, Loader2, XCircle } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useChatStore } from "../../store/chatStore";
import { cn, formatTimestamp24 } from "../../utils/helpers";
import { Badge } from "../ui/Badge";
import { Progress } from "../ui/Progress";

/**
 * UX-11: Inline AgentTimeline rendered inside the chat conversation column during
 * active execution or when progress steps exist in the current session.
 */
export function AgentTimeline() {
  const { t } = useTranslation();
  const activity = useChatStore((s) => s.activity);
  const streamStatus = useChatStore((s) => s.streamStatus);
  const [expandedRow, setExpandedRow] = useState<string | null>(null);

  if (activity.length === 0 && streamStatus !== "streaming" && streamStatus !== "connecting") {
    return null;
  }

  return (
    <div
      className="w-full rounded-xl border border-brand-500/30 bg-[var(--bg-elevated)] p-3 space-y-2.5"
      data-testid="inline-agent-timeline"
      role="region"
      aria-label={t("chat.timelineTitle", "Agent Execution Timeline")}
    >
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
          {streamStatus === "streaming" || streamStatus === "connecting" ? (
            <Loader2 className="w-4 h-4 animate-spin text-brand-400 shrink-0" />
          ) : (
            <Activity className="w-4 h-4 text-brand-400 shrink-0" />
          )}
          <span>{t("chat.timelineTitle", "Agent Execution Timeline")}</span>
        </span>
        <Badge
          variant={
            streamStatus === "streaming" || streamStatus === "connecting"
              ? "info"
              : activity.some((a) => a.phase === "failed")
                ? "danger"
                : "success"
          }
          dot
        >
          {streamStatus === "streaming" || streamStatus === "connecting"
            ? t("chat.timelineLive", "Active")
            : activity.some((a) => a.phase === "failed")
              ? t("chat.timelineFailed", "Failed")
              : t("chat.timelineCompleted", "Completed")}
        </Badge>
      </div>

      {activity.length > 0 && (
        <div className="space-y-2">
          {activity.map((step, idx) => {
            const key = step.execution_id ?? `${step.phase}-${step.ts ?? idx}`;
            const isFailed = step.phase === "failed";
            const isCompleted = step.phase === "completed";
            const isExpanded = expandedRow === key;
            const hasTrace = Boolean(step.trace && step.trace.length > 0);

            return (
              <div
                key={key}
                className="rounded-lg bg-[var(--bg-card)] border border-[var(--border-primary)] p-2.5 space-y-1.5 text-xs"
                data-testid={`timeline-step-${key}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    {isFailed ? (
                      <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
                    ) : isCompleted ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                    ) : (
                      <Loader2 className="w-3.5 h-3.5 animate-spin text-brand-400 shrink-0" />
                    )}
                    <span className="font-semibold text-[var(--text-primary)] truncate">
                      {step.agent_key ?? step.tool ?? step.phase}
                    </span>
                    <span className="text-[var(--text-tertiary)] truncate">
                      · {step.phase}
                    </span>
                  </div>

                  <div className="flex items-center gap-2 shrink-0 font-mono">
                    <bdi dir="ltr" className="text-[var(--text-primary)] font-semibold">
                      {Math.round(step.pct)}%
                    </bdi>
                    {step.ts && (
                      <bdi dir="ltr" className="hidden sm:inline text-[var(--text-tertiary)]">
                        {formatTimestamp24(step.ts).slice(11)}
                      </bdi>
                    )}
                  </div>
                </div>

                {step.message && (
                  <p className="text-xs text-[var(--text-secondary)] truncate">
                    {step.message}
                  </p>
                )}

                <Progress
                  value={step.pct}
                  variant={isFailed ? "danger" : isCompleted ? "success" : "default"}
                  size="sm"
                />

                {hasTrace && (
                  <div>
                    <button
                      type="button"
                      onClick={() => setExpandedRow(isExpanded ? null : key)}
                      className="min-h-[44px] inline-flex items-center gap-1 text-xs text-brand-400 hover:text-brand-300 cursor-pointer"
                    >
                      <span>{step.trace!.length}</span>
                      <ChevronDown
                        className={cn(
                          "w-3.5 h-3.5 transition-transform",
                          isExpanded && "rotate-180",
                        )}
                      />
                    </button>
                    {isExpanded && (
                      <div className="mt-1 p-2 rounded bg-[var(--bg-input)] border border-[var(--border-primary)] font-mono text-xs text-[var(--text-tertiary)] space-y-0.5 max-h-32 overflow-y-auto">
                        {step.trace!.map((line, lIdx) => (
                          <div key={lIdx} className="truncate">
                            <bdi dir="ltr">{line}</bdi>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
