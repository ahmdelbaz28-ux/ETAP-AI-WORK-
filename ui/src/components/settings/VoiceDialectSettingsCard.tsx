import { Mic } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  SUPPORTED_VOICE_DIALECTS,
  type VoiceDialectPreference,
  getSavedVoiceDialect,
  resolveVoiceLocaleWithFallback,
  setSavedVoiceDialect,
} from "../../lib/voicePreferences";
import { Card, CardHeader } from "../ui";

/**
 * Settings card allowing users to choose preferred Arabic/English voice recognition dialect (VG-04).
 */
export function VoiceDialectSettingsCard() {
  const { t, i18n } = useTranslation();
  const [dialect, setDialect] = useState<VoiceDialectPreference>(() => getSavedVoiceDialect());
  const currentLang = i18n?.language ?? "";
  const resolved = resolveVoiceLocaleWithFallback(currentLang, dialect);

  const handleChange = (next: VoiceDialectPreference) => {
    setDialect(next);
    setSavedVoiceDialect(next);
  };

  return (
    <Card padding="md" data-testid="voice-dialect-settings-card">
      <CardHeader
        title={t("voiceInput.settingsTitle", "Voice Input & Gulf Arabic Dialect")}
        subtitle={t(
          "voiceInput.settingsSubtitle",
          "Choose the preferred speech recognition dialect and automatic fallback order.",
        )}
        icon={<Mic className="w-4 h-4 text-brand-400" />}
      />
      <div className="space-y-3 text-sm">
        <div>
          <label
            htmlFor="voice-dialect-select"
            className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5"
          >
            {t("voiceInput.dialectLabel", "Speech Recognition Dialect")}
          </label>
          <select
            id="voice-dialect-select"
            data-testid="voice-dialect-select"
            value={dialect}
            onChange={(e) => handleChange(e.target.value as VoiceDialectPreference)}
            className="w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-elevated)] px-3 py-2 text-sm text-[var(--text-primary)] outline-none focus:border-brand-500"
          >
            {SUPPORTED_VOICE_DIALECTS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {currentLang.startsWith("ar") ? opt.labelAr : opt.labelEn}
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
          <span>{t("voiceInput.activeLocaleLabel", "Active Locale:")}</span>
          <code className="px-1.5 py-0.5 rounded bg-[var(--bg-elevated)] font-mono text-[var(--text-primary)]">
            {resolved.primary}
          </code>
          <span>•</span>
          <span>
            {t("voiceInput.fallbackChainLabel", "Fallback:")} {resolved.fallbackChain.join(" → ")}
          </span>
        </div>
      </div>
    </Card>
  );
}
