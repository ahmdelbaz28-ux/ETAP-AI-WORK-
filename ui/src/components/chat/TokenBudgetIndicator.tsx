import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Zap, AlertTriangle, ShieldCheck, Info, X } from "lucide-react";
import { useChatStore } from "../../store/chatStore";
import { cn } from "../../utils/helpers";
import { Button } from "../ui/Button";

interface TokenBudgetIndicatorProps {
  readonly className?: string;
}

export function TokenBudgetIndicator({ className }: TokenBudgetIndicatorProps) {
  const { t } = useTranslation();
  const tokenBudget = useChatStore((state) => state.tokenBudget);
  const messages = useChatStore((state) => state.messages);
  const [isOpen, setIsOpen] = useState(false);

  const {
    totalBudget,
    tokensUsed,
    tokensRemaining,
    percentUsed,
    isExceeded,
    isWarning,
  } = tokenBudget;

  const formattedTokens = tokensUsed > 1000 ? `${ (tokensUsed / 1000).toFixed(1) }k` : `${ tokensUsed }`;
  const formattedLimit = totalBudget > 1000 ? `${ (totalBudget / 1000).toFixed(0) }k` : `${ totalBudget }`;

  const isCritical = !isExceeded && percentUsed >= 95;
  let budgetTier: "exceeded" | "critical" | "warning" | "optimal" = "optimal";
  let statusColor = "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/30";
  let progressBarColor = "bg-emerald-500";
  let statusTextColor = "text-emerald-500";
  let statusLabel = t("chat.tokenOptimal", "Optimal");

  if (isExceeded) {
    budgetTier = "exceeded";
    statusColor = "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/30";
    progressBarColor = "bg-rose-500";
    statusTextColor = "text-rose-500";
    statusLabel = t("chat.tokenExceeded", "Exceeded");
  } else if (isCritical) {
    budgetTier = "critical";
    statusColor = "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/30";
    progressBarColor = "bg-rose-500";
    statusTextColor = "text-rose-500";
    statusLabel = t("chat.tokenCritical", "Critical (95%+)");
  } else if (isWarning) {
    budgetTier = "warning";
    statusColor = "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30";
    progressBarColor = "bg-amber-500";
    statusTextColor = "text-amber-500";
    statusLabel = t("chat.tokenWarning", "Warning");
  }

  return (
    <div className={cn("relative inline-flex items-center", className)}>
      <button
        type="button"
        onClick={() => setIsOpen(!isOpen)}
        data-testid="token-budget-pill"
        data-budget-tier={budgetTier}
        className={cn(
          "flex items-center gap-1.5 px-2.5 py-1.5 min-h-[44px] min-w-[44px] text-xs font-medium rounded-full border transition-all duration-150 hover:opacity-85 focus:outline-none focus:ring-2 focus:ring-offset-1 focus:ring-primary-500 whitespace-nowrap cursor-pointer",
          statusColor,
        )}
        title={t("chat.tokenGovernance", "Token Governance")}
      >
        {isExceeded || isCritical ? (
          <AlertTriangle className="w-3.5 h-3.5 text-rose-500 animate-pulse shrink-0" />
        ) : (
          <Zap className="w-3.5 h-3.5 text-amber-400 shrink-0" />
        )}
        <bdi dir="ltr">
          {formattedTokens} / {formattedLimit}
        </bdi>
        <bdi dir="ltr" className="opacity-80 font-semibold">
          ({percentUsed}%)
        </bdi>
      </button>

      {isOpen && (
        <div className="absolute end-0 top-full mt-2 w-72 max-w-[calc(100vw-2rem)] rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-xl p-3 z-[var(--z-dropdown)] text-slate-800 dark:text-slate-200">
          <div className="flex items-center justify-between pb-2 border-b border-slate-100 dark:border-slate-800 mb-2.5">
            <div className="flex items-center gap-1.5">
              <ShieldCheck className="w-4 h-4 text-brand-500" />
              <span className="text-xs font-semibold">{t("chat.tokenGovernance", "Token Governance")}</span>
            </div>
            <Button
              variant="ghost"
              size="sm"
              className="min-h-[44px] min-w-[44px] p-0 text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
              aria-label={t("common.cancel", "Close")}
              onClick={() => setIsOpen(false)}
            >
              <X className="w-4 h-4" />
            </Button>
          </div>

          <div className="space-y-2 text-xs">
            {/* Progress bar */}
            <div>
              <div className="flex justify-between text-xs mb-1 text-slate-500 dark:text-slate-400">
                <span>{t("chat.tokenBudgetUsage", "Session Budget Usage")}</span>
                <bdi dir="ltr" className="font-semibold text-slate-700 dark:text-slate-300">
                  {percentUsed}%
                </bdi>
              </div>
              <div className="w-full bg-slate-100 dark:bg-slate-800 rounded-full h-1.5 overflow-hidden">
                <div
                  className={cn(
                    "h-full transition-all duration-300",
                    progressBarColor,
                  )}
                  style={{ width: `${ Math.min(100, percentUsed) }%` }}
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2 pt-1 border-t border-slate-100 dark:border-slate-800 text-xs">
              <div>
                <span className="text-slate-500 dark:text-slate-400 block">
                  {t("chat.tokensUsed", "Tokens Used")}
                </span>
                <bdi dir="ltr" className="font-medium text-slate-800 dark:text-slate-200">
                  {tokensUsed.toLocaleString()}
                </bdi>
              </div>
              <div>
                <span className="text-slate-500 dark:text-slate-400 block">
                  {t("chat.sessionLimit", "Session Limit")}
                </span>
                <bdi dir="ltr" className="font-medium text-slate-800 dark:text-slate-200">
                  {totalBudget.toLocaleString()}
                </bdi>
              </div>
              <div>
                <span className="text-slate-500 dark:text-slate-400 block">
                  {t("chat.tokensRemaining", "Tokens Remaining")}
                </span>
                <bdi dir="ltr" className="font-medium text-slate-800 dark:text-slate-200">
                  {tokensRemaining.toLocaleString()}
                </bdi>
              </div>
              <div>
                <span className="text-slate-500 dark:text-slate-400 block">
                  {t("chat.tokenStatus", "Status")}
                </span>
                <span className={cn("font-medium", statusTextColor)}>
                  {statusLabel}
                </span>
              </div>
            </div>

            <div className="pt-2 border-t border-slate-100 dark:border-slate-800 flex items-center justify-between text-xs">
              <div className="flex items-center gap-1 text-slate-500 dark:text-slate-400">
                <Info className="w-3.5 h-3.5 text-brand-500" />
                <span>{t("chat.activeMessages", "Active Messages")}</span>
              </div>
              <span className="font-medium text-slate-700 dark:text-slate-300">
                {t("chat.messagesInContext", "{{count}} in context", { count: messages.length })}
              </span>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
