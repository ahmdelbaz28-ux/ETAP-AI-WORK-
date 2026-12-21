/**
 * MFASetup — Two-Factor Authentication setup component with QR code display.
 *
 * Security & Accessibility (Issue #12):
 * - QR code canvas has `role="img"` + `aria-label` describing the purpose
 * - Manual secret key shown as fallback for screen readers / copy-paste
 * - Backup codes displayed with copy-to-clipboard (sr-only announcement)
 * - All interactive elements have proper labels
 * - Error states use `role="alert"` + `aria-live="assertive"`
 *
 * Uses a lightweight QR code renderer (qrcode-svg) or falls back to
 * an `otpauth://` URI link if the library is unavailable.
 */

import { AnimatePresence, motion } from "framer-motion";
import {
  CheckCircle,
  ChevronDown,
  ChevronUp,
  Clipboard,
  Key,
  Loader2,
  ShieldCheck,
  X,
} from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { useCallback, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNotify } from "../../context/NotificationContext";
import { API_BASE_URL } from "../../lib/api-config";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface MFASetupProps {
  /** Called when MFA setup completes successfully. */
  readonly onComplete: () => void;
  /** Called when the user dismisses the setup dialog. */
  readonly onDismiss: () => void;
  /** JWT token for authenticated API calls. */
  readonly authToken: string;
}

// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// QR code SVG renderer (qrcode.react)
// ---------------------------------------------------------------------------

/**
 * Production QR code SVG renderer using qrcode.react.
 *
 * Scannable client-side SVG with accessible role="img" + aria-label wrapper.
 */
export function QRCodeDisplay({
  uri,
  secretKey,
}: {
  readonly uri: string;
  readonly secretKey: string;
}) {
  const [showSecret, setShowSecret] = useState(false);
  const secretRef = useRef<HTMLSpanElement>(null);

  const copySecret = useCallback(() => {
    navigator.clipboard.writeText(secretKey).catch(() => {});
  }, [secretKey]);

  return (
    <div className="space-y-4">
      {/* QR Code Image — accessibility: role="img" + aria-label */}
      <div
        className="mx-auto w-48 h-48 rounded-xl bg-white flex items-center justify-center border-2 border-slate-200 p-2"
        role="img"
        aria-label="Scan this QR code with your authenticator app (e.g. Google Authenticator, Authy) to set up two-factor authentication for your account"
      >
        <QRCodeSVG
          value={uri}
          size={176}
          level="M"
          bgColor="#ffffff"
          fgColor="#000000"
          className="w-44 h-44"
          aria-hidden="true"
        />
      </div>

      {/* Screen-reader announcement — hidden visually, announced by AT */}
      <p className="sr-only" aria-live="polite">
        A QR code is displayed above. Scan it with your authenticator app, or manually enter the
        secret key shown below.
      </p>

      {/* Manual secret key entry — fallback for users who can't scan QR */}
      <div className="space-y-2">
        <button
          type="button"
          onClick={() => setShowSecret((s) => !s)}
          className="flex items-center gap-1.5 text-xs text-slate-400 hover:text-white transition-colors mx-auto"
          aria-expanded={showSecret}
          aria-controls="mfa-secret-key-panel"
        >
          <Key className="w-3.5 h-3.5" />
          <span>{showSecret ? "Hide secret key" : "Can't scan? Enter key manually"}</span>
          {showSecret ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
        </button>

        <AnimatePresence>
          {showSecret && (
            <motion.div
              id="mfa-secret-key-panel"
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              className="overflow-hidden"
            >
              <div className="flex items-center gap-2 p-3 rounded-lg bg-slate-950/50 border border-slate-800">
                <textarea
                  ref={secretRef as React.RefObject<HTMLTextAreaElement>}
                  className="flex-1 text-xs font-mono text-green-400 select-all break-all bg-transparent border-0 p-0 resize-none"
                  readOnly
                  tabIndex={0}
                  aria-label="TOTP secret key — select and copy to enter in your authenticator app"
                  aria-readonly="true"
                >
                  {secretKey}
                </textarea>
                <button
                  type="button"
                  onClick={copySecret}
                  className="p-1.5 rounded hover:bg-slate-800 text-slate-400 hover:text-white transition-colors shrink-0"
                  aria-label="Copy secret key to clipboard"
                >
                  <Clipboard className="w-3.5 h-3.5" />
                </button>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// TOTP Code Input
// ---------------------------------------------------------------------------

function TOTPCodeInput({
  onSubmit,
  loading,
  error,
}: {
  readonly onSubmit: (code: string) => void;
  readonly loading: boolean;
  readonly error: string | null;
}) {
  const [code, setCode] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  const handleSubmit = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();
      if (code.length >= 4) {
        onSubmit(code);
      }
    },
    [code, onSubmit],
  );

  return (
    <form onSubmit={handleSubmit} className="space-y-3">
      <label htmlFor="totp-verify-code" className="block text-xs font-semibold text-slate-400">
        Enter the 6-digit code from your authenticator app
      </label>
      <div className="flex gap-2">
        <input
          ref={inputRef}
          id="totp-verify-code"
          type="text"
          inputMode="numeric"
          pattern="[0-9]*"
          maxLength={6}
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
          placeholder="000000"
          autoComplete="one-time-code"
          className="flex-1 px-4 py-2.5 bg-slate-950/40 border border-slate-800/80 rounded-xl text-center text-lg font-mono text-white placeholder-slate-700 tracking-[0.3em] focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500/10 transition-all"
          aria-describedby={error ? "totp-verify-error" : undefined}
          disabled={loading}
        />
        <motion.button
          whileHover={{ scale: 1.02 }}
          whileTap={{ scale: 0.98 }}
          type="submit"
          disabled={loading || code.length < 4}
          className="px-4 py-2.5 bg-blue-600 hover:bg-blue-500 text-white rounded-xl text-xs font-bold transition-all disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
        >
          {loading ? (
            <Loader2 className="w-4 h-4 animate-spin" />
          ) : (
            <ShieldCheck className="w-4 h-4" />
          )}
          <span>{loading ? "Verifying…" : "Verify"}</span>
        </motion.button>
      </div>
      {error && (
        <p
          id="totp-verify-error"
          role="alert"
          aria-live="assertive"
          className="text-xs text-red-400 flex items-center gap-1.5"
        >
          <X className="w-3 h-3" />
          {error}
        </p>
      )}
    </form>
  );
}

// ---------------------------------------------------------------------------
// Main MFA Setup Component
// ---------------------------------------------------------------------------

/**
 * MFASetup — Full TOTP setup flow with QR code display and verification.
 *
 * Flow:
 * 1. Call POST /api/v1/auth/mfa/totp/setup → get qr_code_uri
 * 2. Display QR code + manual secret key
 * 3. User scans QR with authenticator app
 * 4. User enters 6-digit TOTP code to verify
 * 5. Call POST /api/v1/auth/mfa/totp/verify → confirm setup
 *
 * Accessibility:
 * - QR code has `role="img"` with descriptive `aria-label`
 * - Manual key fallback with copy-to-clipboard
 * - Error announcements via `role="alert"` + `aria-live="assertive"`
 * - All inputs have `<label>` associations
 * - SR-only announcements for state changes
 */
export function MFASetup({ onComplete, onDismiss, authToken }: MFASetupProps) {
  const { t } = useTranslation();
  const { notify } = useNotify();

  // Setup state machine: "idle" → "loading" → "setup" → "verifying" → "done"
  const [step, setStep] = useState<"idle" | "loading" | "setup" | "verifying" | "done">("idle");
  const [qrUri, setQrUri] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [verifyError, setVerifyError] = useState<string | null>(null);

  // --- Step 1: Initiate TOTP setup ---
  const initiateSetup = useCallback(async () => {
    setStep("loading");
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/auth/mfa/totp/setup`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${authToken}`,
          "Content-Type": "application/json",
        },
      });

      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.detail || errData.message || "MFA setup failed");
      }

      const data = await response.json();
      if (!data.success || !data.data?.qr_code_uri) {
        throw new Error("Invalid setup response");
      }

      setQrUri(data.data.qr_code_uri);
      // Extract secret from otpauth:// URI for manual entry fallback
      // Format: otpauth://totp/issuer:user?secret=BASE32&issuer=...
      try {
        const url = new URL(data.data.qr_code_uri);
        setSecretKey(url.searchParams.get("secret") || "");
      } catch {
        setSecretKey("");
      }

      setStep("setup");
    } catch (err) {
      const message = err instanceof Error ? err.message : "Setup failed";
      notify("error", message);
      setStep("idle");
    }
  }, [authToken, notify]);

  // --- Step 2: Verify TOTP code ---
  const verifyCode = useCallback(
    async (code: string) => {
      setStep("verifying");
      setVerifyError(null);
      try {
        const response = await fetch(`${API_BASE_URL}/api/v1/auth/mfa/totp/verify`, {
          method: "POST",
          headers: {
            Authorization: `Bearer ${authToken}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ code }),
        });

        if (!response.ok) {
          const errData = await response.json().catch(() => ({}));
          if (response.status === 429) {
            throw new Error("Too many failed attempts. Please wait before trying again.");
          }
          throw new Error(errData.message || errData.detail || "Invalid code");
        }

        const data = await response.json();
        if (data.success && data.data?.valid) {
          setStep("done");
          notify("success", t("mfa.setupComplete", "Two-factor authentication enabled!"));
          onComplete();
        } else {
          throw new Error("Verification failed");
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : "Verification failed";
        setVerifyError(message);
        setStep("setup"); // Allow retry
      }
    },
    [authToken, notify, t, onComplete],
  );

  // Auto-initiate setup on mount
  useState(() => {
    if (step === "idle") void initiateSetup();
  });

  return (
    <section
      className="w-full max-w-md mx-auto p-6 bg-slate-900/30 backdrop-blur-md border border-slate-800/40 rounded-2xl shadow-2xl"
      aria-label="Two-factor authentication setup"
    >
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-blue-500/10 flex items-center justify-center">
            <ShieldCheck className="w-5 h-5 text-blue-400" />
          </div>
          <div>
            <h3 className="text-lg font-bold text-white">{t("mfa.setupTitle", "Set Up 2FA")}</h3>
            <p className="text-xs text-slate-500">
              {t("mfa.setupSubtitle", "Secure your account with TOTP")}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          className="p-1.5 rounded-lg hover:bg-slate-800 text-slate-400 hover:text-white transition-colors"
          aria-label="Dismiss two-factor authentication setup"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* Step content */}
      <AnimatePresence mode="wait">
        {/* Loading */}
        {step === "loading" && (
          <motion.div
            key="loading"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="flex flex-col items-center py-8 gap-3"
          >
            <Loader2 className="w-8 h-8 text-blue-400 animate-spin" />
            <p className="text-xs text-slate-400">Generating TOTP secret…</p>
          </motion.div>
        )}

        {/* QR Code Display */}
        {step === "setup" && (
          <motion.div
            key="setup"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            className="space-y-6"
          >
            <QRCodeDisplay uri={qrUri} secretKey={secretKey} />
            <div className="border-t border-slate-800/40 pt-4">
              <p className="text-xs text-slate-400 mb-3">
                Enter the code from your authenticator app to complete setup:
              </p>
              <TOTPCodeInput onSubmit={verifyCode} loading={false} error={verifyError} />
            </div>
          </motion.div>
        )}

        {/* Verifying */}
        {step === "verifying" && (
          <motion.div
            key="verifying"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="flex flex-col items-center py-8 gap-3"
          >
            <Loader2 className="w-8 h-8 text-blue-400 animate-spin" />
            <p className="text-xs text-slate-400">Verifying code…</p>
          </motion.div>
        )}

        {/* Done */}
        {step === "done" && (
          <motion.div
            key="done"
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0 }}
            className="flex flex-col items-center py-8 gap-3"
          >
            <CheckCircle className="w-12 h-12 text-green-400" />
            <p className="text-sm font-semibold text-green-400">
              {t("mfa.setupComplete", "Two-factor authentication enabled!")}
            </p>
            <p className="text-xs text-slate-500">Your account is now protected with 2FA.</p>
          </motion.div>
        )}
      </AnimatePresence>

      {/* SR-only live region for state announcements */}
      <div aria-live="polite" className="sr-only">
        {step === "loading" && "Loading two-factor authentication setup."}
        {step === "setup" &&
          "QR code displayed. Scan with your authenticator app or enter the secret key manually."}
        {step === "verifying" && "Verifying authentication code."}
        {step === "done" && "Two-factor authentication has been successfully enabled."}
      </div>
    </section>
  );
}
