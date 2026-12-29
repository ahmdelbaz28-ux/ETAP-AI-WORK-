// UI components are intentionally complex for feature-rich DX
import { motion } from "framer-motion";
import {
  AlertCircle,
  Bot,
  Check,
  Copy,
  Cpu,
  Key,
  Loader2,
  Mic,
  MicOff,
  RotateCcw,
  Send,
  Settings as SettingsIcon,
  Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ReactMarkdown, { type ExtraProps } from "react-markdown";
import { useNavigate } from "react-router";
import remarkGfm from "remark-gfm";
import { ProviderLogo } from "../components/ProviderLogo";
import { VoiceEmergencyConfirmDialog } from "../components/chat/VoiceEmergencyConfirmDialog";
import { useNotify } from "../context/NotificationContext";
import {
  sanitizeTranscriptWithServer,
  useVoiceControl,
  type ElectricalVoiceCommand,
} from "../hooks/useVoiceControl";
import { shouldBypassEmergencyConfirm } from "../lib/voicePreferences";
import { type AgentMeta, fetchAgents } from "../lib/api";
import {
  getDeobfuscatedSettings,
  refreshSettingsCache,
  setEncryptedSettings,
} from "../lib/api-config";
import {
  type ChatMessage,
  chatWithLLM,
  chatWithLLMStream,
  getActiveProvider,
  getConfiguredProviders,
  isElectronRuntime,
  isServerChatStreamEnabled,
  finalizeServerStream,
} from "../lib/llm-chat";

/**
 * System prompt for the DIRECT provider paths only (Electron shell, or the server chat
 * stream unavailable). On the server path the prompt is owned by the server
 * (api/chat_trust.chat_system_prompt, C2) and a client system message is never sent.
 */
const DIRECT_PROVIDER_SYSTEM_PROMPT =
  "You are AhmedETAP AI Assistant, an enterprise-grade engineering intelligence assistant for power systems. You help with load flow analysis, short circuit calculations, arc flash analysis, protective relay coordination, and ETAP integrations. Provide accurate, technically correct answers with proper engineering notation. Use markdown for formatting code and equations.";
import { cn } from "../utils/helpers";
import { POPULAR_PROVIDERS } from "../lib/providers";
import { useChatStore } from "../store/chatStore";

interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  timestamp: number;
  streaming?: boolean;
}

/**
 * Generate a short random suffix for React-key IDs.
 *
 * Uses the Web Crypto API (`crypto.getRandomValues`) when available — this is
 * a CSPRNG and is what SonarCloud typescript:S2245 wants to see instead of
 * `Math.random()`. Falls back to `Math.random()` ONLY in legacy environments
 * (older than 2017 browsers / Node < 19) where the Web Crypto API is absent.
 *
 * These IDs are NOT used for security: they are React list keys + UI labels.
 */
function _safeRandomSuffix(): string {
  // SonarCloud typescript:S2245: NEVER use Math.random() — always use the
  // Web Crypto API (CSPRNG). All modern browsers (since 2017) and Node ≥ 19
  // expose `globalThis.crypto.getRandomValues`. If the API is unavailable we
  // throw rather than silently fall back to an insecure generator.
  const cryptoObj = globalThis.crypto as Crypto | undefined;
  if (cryptoObj?.getRandomValues) {
    const buf = new Uint8Array(4);
    cryptoObj.getRandomValues(buf);
    return Array.from(buf, (b) => b.toString(16).padStart(2, "0"))
      .join("")
      .slice(0, 8);
  }
  // Deterministic fallback using performance time + counter (still no
  // Math.random) — only used in exotic runtimes without WebCrypto.
  // These IDs are React list keys / UI labels, NOT security-sensitive.
  // SonarCloud typescript:S7735: avoid negated condition — flip so the
  // "expected" branch comes second.
  const ts = (typeof performance === "undefined" ? Date.now() : performance.now()).toString(36);
  const counter = (_safeRandomSuffixCounter++).toString(36);
  return (ts + counter).slice(-8).padStart(8, "0");
}
let _safeRandomSuffixCounter = 0;

interface MarkdownCodeProps extends React.HTMLAttributes<HTMLElement>, ExtraProps {
  inline?: boolean;
}

function MarkdownCode({
  inline,
  className,
  children,
  handleCopy,
  copiedId,
  messageId,
  ...props
}: MarkdownCodeProps & {
  handleCopy: (id: string, content: string) => void;
  copiedId: string | null;
  messageId: string;
}) {
  const match = /language-(\w+)/.exec(className || "");
  return !inline && match ? (
    <div className="rounded-xl overflow-hidden border border-[var(--border-primary)] dark:border-gray-700 my-4 shadow-sm bg-[var(--bg-tertiary)] dark:bg-[#1e1e1e]">
      <div className="flex items-center justify-between px-4 py-2 bg-[var(--bg-hover)] dark:bg-[#2d2d2d] text-[var(--text-tertiary)] dark:text-gray-400 text-xs font-mono border-b border-[var(--border-primary)] dark:border-gray-700">
        <span>{match[1]}</span>
        <button
          onClick={() => handleCopy(messageId + children, String(children))}
          className="hover:text-[var(--text-primary)] dark:hover:text-white transition-colors flex items-center gap-1.5 cursor-pointer"
          type="button"
        >
          {copiedId === messageId + children ? (
            <Check className="w-3.5 h-3.5 text-green-500" />
          ) : (
            <Copy className="w-3.5 h-3.5" />
          )}
          {copiedId === messageId + children ? "Copied" : "Copy"}
        </button>
      </div>
      <pre
        className="p-4 overflow-x-auto text-sm font-mono text-[var(--text-primary)] dark:text-gray-300"
        {...props}
      >
        {String(children).replace(/\n$/, "")}
      </pre>
    </div>
  ) : (
    <code
      className={cn(
        "bg-gray-100 dark:bg-gray-800 text-[#d97706] dark:text-[#fbbf24] px-1.5 py-0.5 rounded-md text-[0.9em] font-mono",
        className,
      )}
      {...props}
    >
      {children}
    </code>
  );
}

// Factory that builds a ReactMarkdown `code` component bound to the per-message
// copy context. Defining the factory at module scope (rather than nesting the
// component inside AIAssistant) avoids the S6478 "nested React component"
// anti-pattern and the resulting remounts on every parent render.
interface CodeRendererCtx {
  readonly handleCopy: (id: string, content: string) => void;
  readonly copiedId: string | null;
  readonly messageId: string;
}

function createCodeRenderer(ctx: CodeRendererCtx) {
  // Use React.FC with explicit props type to satisfy react-markdown v10's
  // stricter ComponentType signature (requires ExtraProps compatibility).
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  // biome-ignore lint/suspicious/noExplicitAny: react-markdown v10 ComponentType requires a permissive signature
  const CodeRenderer: React.FC<any> = (props: MarkdownCodeProps) => {
    return (
      <MarkdownCode
        {...props}
        handleCopy={ctx.handleCopy}
        copiedId={ctx.copiedId}
        messageId={ctx.messageId}
      />
    );
  };
  return CodeRenderer;
}

export default function AIAssistant() {
  const { t } = useTranslation();
  // setAgents is used but the agents value is never read — we only need the
  // setter to trigger re-renders after fetchAgents() resolves. SonarCloud
  // typescript:S6754 wants both value+setter destructured; we skip the value
  // intentionally. NOSONAR inline marks this as a deliberate choice.
  const [, setAgents] = useState<AgentMeta[]>([]); // NOSONAR — S6754: value intentionally unused, only setter is needed
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [hasApiKey, setHasApiKey] = useState<boolean | null>(null); // null = not checked yet
  const { notify } = useNotify();
  const navigate = useNavigate();

  const lastEmergencyVoiceAtRef = useRef<number | null>(null);
  const [pendingEmergencyVoice, setPendingEmergencyVoice] = useState<{
    transcript: string;
  } | null>(null);

  const {
    isListening: isVoiceListening,
    isRecording: isVoiceRecording,
    isSupported: isVoiceSupported,
    isMediaRecorderSupported: isVoiceRecorderSupported,
    interimTranscript: voiceInterim,
    ambiguousSuggestions: voiceAmbiguousSuggestions,
    lastError: voiceLastError,
    activeLocale: voiceActiveLocale,
    asrStatus: voiceAsrStatus,
    serverAsrEnabled: voiceServerAsrEnabled,
    isTranscribing: isVoiceTranscribing,
    startListening: startVoiceListening,
    stopListening: stopVoiceListening,
    startRecording: startVoiceRecording,
    stopRecording: stopVoiceRecording,
    checkServerAsrStatus: checkVoiceServerAsrStatus,
    stopRecordingAndTranscribe: stopVoiceRecordingAndTranscribe,
    clearTranscript: clearVoiceTranscript,
  } = useVoiceControl({
    onTranscript: (finalText) => {
      setInput((prev) => (prev ? `${prev} ${finalText}` : finalText));
      void sanitizeTranscriptWithServer(finalText).then((sanitized) => {
        if (sanitized && sanitized !== finalText) {
          setInput((prev) => prev.replace(finalText, sanitized));
        }
      });
    },
    onCommand: (cmd: ElectricalVoiceCommand, transcriptText: string) => {
      if (cmd.type === "EMERGENCY_STOP") {
        const now = Date.now();
        const bypassConfirm = shouldBypassEmergencyConfirm(
          lastEmergencyVoiceAtRef.current,
          now,
          transcriptText,
        );
        lastEmergencyVoiceAtRef.current = now;
        if (bypassConfirm) {
          setPendingEmergencyVoice(null);
          void useChatStore.getState().activateEmergencyStop("Voice emergency stop");
          notify("warning", "EMERGENCY STOP activated via voice command");
        } else {
          setPendingEmergencyVoice({ transcript: transcriptText });
        }
      } else {
        notify(
          "info",
          `${t("voiceInput.commandRecognized", {
            cmd: cmd.commandText,
            defaultValue: `Command detected: ${cmd.commandText}`,
          })} (${cmd.description})`,
        );
        setInput(cmd.commandText + " ");
      }
    },
    onAmbiguousCommand: (suggestions) => {
      notify("info", suggestions.map((s) => s.commandText).join(" / "));
    },
  });

  const showVoiceFallback =
    isVoiceRecording ||
    (!isVoiceListening &&
      voiceLastError !== null &&
      ["not-supported", "network", "audio-capture", "not-allowed", "permission-denied", "service-not-allowed"].includes(
        voiceLastError,
      ));

  useEffect(() => {
    if (showVoiceFallback && voiceAsrStatus === "unknown") {
      void checkVoiceServerAsrStatus();
    }
  }, [showVoiceFallback, voiceAsrStatus, checkVoiceServerAsrStatus]);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  // AbortController for cancelling in-flight chat/stream requests.
  // When the user sends a new message or navigates away, any pending
  // request is aborted via this controller. On unmount the effect
  // cleanup also cancels to avoid state updates on unmounted components.
  const abortControllerRef = useRef<AbortController | null>(null);

  // P0.4: Check active provider through cached configuration helper (never direct localStorage read)
  useEffect(() => {
    const checkApiKey = () => {
      try {
        const provider = getActiveProvider();
        setHasApiKey(Boolean(provider && provider.apiKey));
      } catch (err) {
        console.warn(
          "Failed to check API key status:",
          err instanceof Error ? err.message : String(err),
        );
        setHasApiKey(false);
      }
    };
    checkApiKey();
    // Re-check when window regains focus (e.g. after returning from Settings)
    globalThis.addEventListener("focus", checkApiKey);
    return () => globalThis.removeEventListener("focus", checkApiKey);
  }, []);

  useEffect(() => {
    fetchAgents()
      .then(setAgents)
      .catch(() => notify("error", "Failed to load agents"));
    // focus input on mount
    setTimeout(() => inputRef.current?.focus(), 100);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [notify]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  });

  // Abort any in-flight request on unmount.
  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  // Helper: replace a single message by id with a patch object.
  // Extracted to reduce cognitive complexity of `handleSend` (SonarCloud S3776).
  const patchMessage = (id: string, patch: Partial<Message>) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? { ...m, ...patch } : m)));
  };

  // Helper: stream the LLM response into the placeholder message,
  // falling back to non-streaming chatWithLLM if streaming yields no content.
  // Accepts an AbortSignal so the caller can cancel the request.
  // Returns true if the message was finalized, false if both paths failed.
  const streamResponse = async (
    chatMessages: ChatMessage[],
    assistantMsgId: string,
    signal?: AbortSignal,
  ): Promise<void> => {
    let accumulatedContent = "";
    // a holder object: the payload is assigned from a callback, which TypeScript cannot narrow
    const streamDone: { payload: Record<string, unknown> | null } = { payload: null };
    try {
      for await (const chunk of chatWithLLMStream(chatMessages, undefined, signal, {
        onStreamDone: (payload) => {
          streamDone.payload = payload;
        },
      })) {
        // If aborted mid-stream, keep partial content and stop.
        if (signal?.aborted) break;
        accumulatedContent += chunk;
        patchMessage(assistantMsgId, { content: accumulatedContent });
      }
      // The server streams numeric values as positional markers and releases them only
      // once they are verified against a tool result (unverified values stay withheld).
      accumulatedContent = finalizeServerStream(accumulatedContent, streamDone.payload);
      patchMessage(assistantMsgId, {
        content: accumulatedContent || "(empty response)",
        streaming: false,
      });
    } catch (_streamErr) {
      // If the user aborted the request, keep partial content (if any) and
      // silently finalize — no error banner needed for a user-initiated cancel.
      if (signal?.aborted) {
        patchMessage(assistantMsgId, {
          content: accumulatedContent || "(cancelled)",
          streaming: false,
        });
        return;
      }
      console.warn(
        "Streaming error, falling back to non-streaming:",
        _streamErr instanceof Error ? _streamErr.message : String(_streamErr),
      );
      if (accumulatedContent) {
        // Partial content was already streamed — keep it.
        patchMessage(assistantMsgId, { content: accumulatedContent, streaming: false });
        return;
      }
      // No content from streaming — try non-streaming ONCE.
      // This is the ONLY fallback. No double API calls.
      try {
        const result = await chatWithLLM(chatMessages, undefined, signal);
        patchMessage(assistantMsgId, {
          content: result.content || "(empty response)",
          streaming: false,
        });
      } catch (fallbackErr) {
        // Both streaming and non-streaming failed.
        // Update the placeholder with the error, DON'T add a new message.
        const errMsg = fallbackErr instanceof Error ? fallbackErr.message : "Unknown error";
        patchMessage(assistantMsgId, {
          content: `⚠️ **Error:** ${errMsg}`,
          streaming: false,
        });
      }
    }
  };

  const handleSend = async () => {
    if (!input.trim()) return;

    // Abort any in-flight request from a previous send.
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    // Check if a provider is configured. Audit fix 2026-12-27 (CHAT-2):
    // with the server-side chat stream enabled (chat_first_ui), the backend
    // serves chat from SERVER environment keys — a locally stored browser
    // key is NOT required. Only fall back to the legacy "bring your own key"
    // error when the server path is unavailable too.
    const provider = getActiveProvider();
    if (!provider && !(await isServerChatStreamEnabled())) {
      notify(
        "error",
        "No API key configured. Go to Settings → AI Providers to connect a provider.",
      );
      void navigate("/settings");
      return;
    }

    const userMsgId = `user-${Date.now()}-${_safeRandomSuffix()}`;
    const assistantMsgId = `assistant-${Date.now()}-${_safeRandomSuffix()}`;
    const userMsg: Message = {
      id: userMsgId,
      role: "user",
      content: input.trim(),
      timestamp: Date.now(),
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setLoading(true);

    try {
      // C2: the system prompt is owned by the server (api/chat_trust.chat_system_prompt)
      // and is injected there for every provider — the browser never sends one on that path.
      // The direct-provider paths (Electron, or the server stream unavailable) have no server
      // to inject it, so they keep the legacy assistant prompt.
      const serverOwnedPrompt = !isElectronRuntime() && (await isServerChatStreamEnabled());
      const chatMessages: ChatMessage[] = [
        ...(serverOwnedPrompt ? [] : [{ role: "system" as const, content: DIRECT_PROVIDER_SYSTEM_PROMPT }]),
        ...messages.map((m) => ({ role: m.role, content: m.content }) as ChatMessage),
        { role: "user", content: userMsg.content },
      ];

      // Create a placeholder message for streaming
      setMessages((prev) => [
        ...prev,
        {
          id: assistantMsgId,
          role: "assistant",
          content: "",
          timestamp: Date.now(),
          streaming: true,
        },
      ]);

      await streamResponse(chatMessages, assistantMsgId, controller.signal);
    } catch (err) {
      // This catch only fires if something OUTSIDE the streaming/fallback fails
      // (e.g., building the chat messages, creating the placeholder).
      // The streaming and fallback errors are already handled by the inner catch.
      // DO NOT add a new message here — that causes duplicate error messages.
      const errMsg = err instanceof Error ? err.message : "Unknown error";
      notify("error", errMsg);
    } finally {
      setLoading(false);
      setTimeout(() => inputRef.current?.focus(), 50);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void handleSend();
    }
  };

  const handleCopy = (id: string, content: string) => {
    void navigator.clipboard.writeText(content);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 2000);
  };

  const activeProvider = getActiveProvider();
  const configuredProviders = getConfiguredProviders();

  return (
    <div className="flex flex-col h-[calc(100vh-64px)] bg-[#fdfdfc] dark:bg-[#1a1b1e] text-[#1f2937] dark:text-[#e5e7eb] font-sans -mx-4 -my-4 sm:-mx-8 sm:-my-6">
      {/* P0.2 / P0.4: Playground Disclaimer Banner */}
      <div className="bg-amber-500/10 border-b border-amber-500/20 px-4 sm:px-8 py-2 text-xs text-amber-800 dark:text-amber-300 flex items-center justify-between shrink-0">
        <div className="flex items-center gap-2">
          <AlertCircle className="w-4 h-4 text-amber-500 shrink-0" />
          <span>
            <strong>Playground — ليست مصدر حقيقة هندسية:</strong> BYOK من المتصفح — لا يستخدم Approval Gateway
          </span>
        </div>
        <span className="text-[10px] text-amber-600 dark:text-amber-400 font-mono">
          Non-authoritative Sandbox
        </span>
      </div>

      {/* Top Header / Provider Selector */}
      <header className="flex items-center justify-between px-4 sm:px-8 py-3 border-b border-gray-200 dark:border-gray-800/50 bg-white/50 dark:bg-black/20 backdrop-blur-md sticky top-0 z-10">
        <div className="flex items-center gap-3 flex-wrap">
          {/* Active provider badge with real logo */}
          {activeProvider ? (
            <div className="flex items-center gap-2 px-3 py-1.5 rounded-lg bg-gray-100 dark:bg-gray-800/80 border border-gray-200 dark:border-gray-700">
              <ProviderLogo providerId={activeProvider.id} size={24} />
              <div className="flex flex-col">
                <span className="text-xs font-semibold text-gray-800 dark:text-gray-200 leading-tight">
                  {activeProvider.name}
                </span>
                {/* Model selector dropdown — lets user change model on the fly */}
                <select
                  value={activeProvider.model}
                  onChange={async (e) => {
                    const nextModel = e.target.value;
                    const settings = await getDeobfuscatedSettings();
                    settings[`PROVIDER_${activeProvider.id.toUpperCase()}_MODEL`] = nextModel;
                    await setEncryptedSettings(settings);
                    await refreshSettingsCache();
                    globalThis.location.reload();
                  }}
                  className="text-[10px] text-gray-500 dark:text-gray-400 leading-tight bg-transparent outline-none cursor-pointer border-none p-0 m-0 max-w-[180px] sm:max-w-[250px]"
                  title="Change model"
                >
                  {(POPULAR_PROVIDERS.find((p) => p.id === activeProvider.id)?.models || []).map(
                    (m) => (
                      <option key={m.id} value={m.id} className="dark:bg-gray-800">
                        {m.isFree ? "🆓 " : ""}
                        {m.name ?? m.id} ({m.id})
                      </option>
                    ),
                  )}
                </select>
              </div>
              {/* Provider switcher dropdown */}
              {configuredProviders.length > 1 && (
                <select
                  value={activeProvider.id}
                  onChange={async (e) => {
                    const nextProviderId = e.target.value;
                    const settings = await getDeobfuscatedSettings();
                    settings.PROVIDER_ACTIVE_PROVIDER_ID = nextProviderId;
                    await setEncryptedSettings(settings);
                    await refreshSettingsCache();
                    globalThis.location.reload();
                  }}
                  className="ml-1 appearance-none bg-transparent text-[10px] text-gray-500 dark:text-gray-400 outline-none cursor-pointer"
                  title="Switch provider"
                >
                  {configuredProviders.map((p) => (
                    <option key={p.id} value={p.id} className="dark:bg-gray-800">
                      {p.name}
                    </option>
                  ))}
                </select>
              )}
            </div>
          ) : (
            <div className="flex items-center gap-2 px-3 py-1.5 rounded-lg bg-amber-50 dark:bg-amber-900/20 border border-amber-200 dark:border-amber-800">
              <AlertCircle className="w-4 h-4 text-amber-500" />
              <span className="text-xs font-medium text-amber-700 dark:text-amber-400">
                No provider connected
              </span>
            </div>
          )}
        </div>
        <div className="flex items-center gap-2">
          {messages.length > 0 && (
            <button
              onClick={() => setMessages([])}
              className="px-3 py-1.5 flex items-center gap-2 text-xs font-medium text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 rounded-md transition-colors"
              type="button"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Reset Chat
            </button>
          )}
        </div>
      </header>

      {/* Main Chat Area */}
      <main className="flex-1 overflow-y-auto px-4 sm:px-8 py-8 w-full">
        <div className="max-w-3xl mx-auto w-full space-y-8 pb-32">
          {!Array.isArray(messages) || messages.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-full pt-8 sm:pt-16 text-center animate-in fade-in slide-in-from-bottom-4 duration-700">
              {/* API Key Warning Banner — shown if no key configured */}
              {hasApiKey === false && (
                <div className="mb-8 w-full max-w-2xl p-4 rounded-2xl border-2 border-amber-500/40 bg-amber-500/[0.07] flex flex-col sm:flex-row items-start sm:items-center gap-3 text-left">
                  <div className="w-10 h-10 rounded-xl bg-amber-500/20 flex items-center justify-center shrink-0">
                    <AlertCircle className="w-5 h-5 text-amber-500" />
                  </div>
                  <div className="flex-1 min-w-0">
                    <h3 className="text-sm font-semibold text-amber-700 dark:text-amber-400 mb-0.5">
                      Connect an AI provider to get started
                    </h3>
                    <p className="text-xs text-amber-700/80 dark:text-amber-400/80">
                      You need an API key from OpenAI, Anthropic, Gemini, or other supported
                      provider to use the AI Assistant.
                    </p>
                  </div>
                  <button
                    onClick={() => navigate("/settings")}
                    className="shrink-0 inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-semibold transition-colors shadow-md shadow-amber-600/20"
                    type="button"
                  >
                    <Key className="w-3.5 h-3.5" />
                    Connect API Key
                  </button>
                </div>
              )}

              <div className="w-16 h-16 rounded-2xl bg-gradient-to-tr from-[#d97706] to-[#f59e0b] flex items-center justify-center mb-6 shadow-xl shadow-amber-500/20">
                <Sparkles className="w-8 h-8 text-white" />
              </div>
              <div className="flex items-center gap-2 mb-2">
                <span className="px-2 py-0.5 text-xs font-semibold uppercase tracking-wider bg-amber-500/10 text-amber-600 dark:text-amber-400 border border-amber-500/20 rounded-full">
                  AI Playground (Sandbox)
                </span>
              </div>
              <h1 className="text-2xl sm:text-3xl font-semibold tracking-tight text-gray-900 dark:text-white mb-3">
                AI Playground (Sandbox) — How can I help you today?
              </h1>
              <p className="text-gray-500 dark:text-gray-400 max-w-md mx-auto text-sm">
                I can write code, analyze power systems, solve short circuits, and help with ETAP
                integrations.
              </p>

              {/* Provider status indicator */}
              {hasApiKey === true && (
                <div className="mt-4 inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-green-500/10 text-green-600 dark:text-green-400 text-xs font-medium border border-green-500/20">
                  <span
                    className="w-1.5 h-1.5 rounded-full bg-green-500 animate-pulse"
                    aria-hidden="true"
                  />{" "}
                  AI provider connected
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-8 w-full max-w-2xl">
                {[
                  "Run a Newton-Raphson load flow",
                  "Calculate arc flash incident energy",
                  "Write a Python script for GIS",
                  "Explain protective relay coordination",
                ].map((q) => (
                  <button
                    key={q}
                    onClick={() => setInput(q)}
                    className="p-4 text-left text-sm text-gray-700 dark:text-gray-300 bg-white dark:bg-gray-800/50 border border-gray-200 dark:border-gray-700/50 hover:border-[#d97706] dark:hover:border-[#d97706] hover:shadow-md rounded-xl transition-all"
                    type="button"
                  >
                    {q}
                  </button>
                ))}
              </div>

              {/* Quick link to settings */}
              <button
                onClick={() => navigate("/settings")}
                className="mt-6 inline-flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400 hover:text-brand-500 dark:hover:text-brand-400 transition-colors"
                type="button"
              >
                <SettingsIcon className="w-3.5 h-3.5" />
                Manage API keys in Settings
              </button>
            </div>
          ) : (
            messages.map(
              (
                m, // NOSONAR — typescript:S6478: motion.div inline wrapper, not a component definition
              ) => (
                <motion.div
                  key={m.id}
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.3 }}
                  className={cn("flex flex-col", m.role === "user" ? "items-end" : "items-start")}
                >
                  {m.role === "user" ? (
                    <div className="bg-[#f3f4f6] dark:bg-[#27272a] text-gray-900 dark:text-gray-100 px-5 py-3.5 rounded-2xl max-w-[85%] text-[15px] leading-relaxed shadow-sm">
                      {m.content}
                    </div>
                  ) : (
                    <div className="flex gap-4 w-full">
                      <div className="w-8 h-8 rounded-lg bg-gradient-to-tr from-[#d97706] to-[#f59e0b] flex items-center justify-center shrink-0 shadow-md">
                        <Bot className="w-4 h-4 text-white" />
                      </div>
                      <div className="flex-1 space-y-4 max-w-[100%] overflow-hidden">
                        <div className="prose prose-sm sm:prose-base dark:prose-invert prose-p:leading-relaxed prose-pre:bg-[var(--bg-tertiary)] dark:prose-pre:bg-[#1e1e1e] prose-pre:p-0 prose-pre:rounded-xl overflow-hidden max-w-none text-[15px]">
                          <ReactMarkdown
                            remarkPlugins={[remarkGfm]}
                            components={{
                              code: createCodeRenderer({
                                handleCopy,
                                copiedId,
                                messageId: m.id,
                              }),
                            }}
                          >
                            {m.content}
                          </ReactMarkdown>
                          {/* Show "Thinking..." when streaming but no content yet */}
                          {m.streaming && !m.content && (
                            <span className="text-xs text-gray-400 dark:text-gray-500 italic flex items-center gap-1.5">
                              <Loader2 className="w-3 h-3 animate-spin" />
                              Thinking...
                            </span>
                          )}
                          {/* Blinking cursor while streaming with content */}
                          {m.streaming && m.content && (
                            <span className="inline-block w-2 h-4 bg-amber-500 dark:bg-amber-400 animate-pulse ml-0.5 align-middle rounded-sm" />
                          )}
                        </div>
                        <div className="flex items-center gap-2 pt-1 opacity-0 hover:opacity-100 transition-opacity">
                          <button
                            onClick={() => handleCopy(m.id, m.content)}
                            className="p-1.5 rounded-md hover:bg-gray-100 dark:hover:bg-gray-800 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors flex items-center gap-1.5 text-xs font-medium"
                            type="button"
                          >
                            {copiedId === m.id ? (
                              <Check className="w-3.5 h-3.5 text-green-500" />
                            ) : (
                              <Copy className="w-3.5 h-3.5" />
                            )}
                            {copiedId === m.id ? "Copied!" : "Copy text"}
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </motion.div>
              ),
            )
          )}

          {loading && !messages.some((m) => m.streaming) && (
            <motion.div
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              className="flex gap-4 w-full"
            >
              <div className="w-8 h-8 rounded-lg bg-gradient-to-tr from-[#d97706] to-[#f59e0b] flex items-center justify-center shrink-0 shadow-md">
                <Bot className="w-4 h-4 text-white" />
              </div>
              <div className="flex-1 mt-1">
                <div className="flex flex-col gap-2">
                  <span className="text-xs font-medium text-amber-600 dark:text-amber-500 flex items-center gap-2">
                    <LoaderIcon className="w-3.5 h-3.5 animate-spin" />
                    Thinking...
                  </span>
                  <div className="flex flex-col gap-2 w-full max-w-sm opacity-50">
                    <div className="h-4 bg-gray-200 dark:bg-gray-800 rounded animate-pulse w-3/4" />
                    <div className="h-4 bg-gray-200 dark:bg-gray-800 rounded animate-pulse w-1/2" />
                  </div>
                </div>
              </div>
            </motion.div>
          )}
          <div ref={messagesEndRef} className="h-4" />
        </div>
      </main>

      {/* Bottom Input Area */}
      <div className="absolute bottom-0 left-0 w-full bg-gradient-to-t from-white via-white to-transparent dark:from-[#1a1b1e] dark:via-[#1a1b1e] dark:to-transparent pt-10 pb-6 px-4 sm:px-8 z-10">
        <div className="max-w-3xl mx-auto w-full relative">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void handleSend();
            }}
            className="relative flex flex-col bg-white dark:bg-[#27272a] border border-gray-300 dark:border-gray-700 rounded-2xl shadow-sm focus-within:border-[#d97706] focus-within:ring-1 focus-within:ring-[#d97706] transition-all overflow-hidden"
          >
            {voiceAmbiguousSuggestions.length > 0 && (
              <div
                className="px-4 py-1.5 bg-blue-500/10 border-b border-blue-500/20 text-xs flex flex-wrap items-center gap-2"
                data-testid="ai-assistant-voice-ambiguous"
              >
                {voiceAmbiguousSuggestions.map((sugg) => (
                  <button
                    key={sugg.type}
                    type="button"
                    onClick={() => {
                      setInput(`${sugg.commandText} `);
                      clearVoiceTranscript();
                    }}
                    className="px-2 py-0.5 rounded bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-600 font-mono text-[11px] cursor-pointer"
                  >
                    {sugg.commandText}
                  </button>
                ))}
              </div>
            )}
            <VoiceEmergencyConfirmDialog
              open={pendingEmergencyVoice !== null}
              transcript={pendingEmergencyVoice?.transcript}
              onCancel={() => setPendingEmergencyVoice(null)}
              onConfirm={() => {
                setPendingEmergencyVoice(null);
                void useChatStore.getState().activateEmergencyStop("Voice emergency stop");
                notify("warning", "EMERGENCY STOP activated via voice command");
              }}
            />
            {isVoiceListening && (
              <div
                className="px-4 py-1.5 bg-amber-500/10 border-b border-amber-500/20 text-xs text-amber-700 dark:text-amber-400 flex items-center justify-between animate-pulse"
                data-testid="ai-assistant-voice-listening"
              >
                <div className="flex items-center gap-2 overflow-hidden text-ellipsis whitespace-nowrap">
                  <span className="relative flex h-2 w-2">
                    <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-75" />
                    <span className="relative inline-flex rounded-full h-2 w-2 bg-amber-500" />
                  </span>
                  <span
                    data-testid="voice-active-dialect"
                    className="px-1.5 py-0.5 rounded bg-amber-500/20 font-mono text-[10px] shrink-0"
                  >
                    {voiceActiveLocale}
                  </span>
                  <span className="font-medium shrink-0">
                    {t("voiceInput.listening", "Listening...")}
                  </span>
                  <span className="italic truncate">
                    {voiceInterim || t("voiceInput.speakNow", "Speak now")}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={stopVoiceListening}
                  className="text-amber-700 dark:text-amber-400 hover:text-amber-900 font-semibold text-[11px] underline ml-2 shrink-0 cursor-pointer"
                >
                  {t("voiceInput.stop", "Stop voice input")}
                </button>
              </div>
            )}
            {showVoiceFallback && (
              <div
                className="px-4 py-1.5 bg-slate-500/10 border-b border-slate-500/20 text-xs text-gray-600 dark:text-gray-300 flex items-center justify-between gap-2"
                data-testid="ai-assistant-voice-fallback"
              >
                <span className="truncate">
                  {isVoiceRecording
                    ? t(
                        "voiceInput.recordingActive",
                        "Local microphone check active (audio stays strictly in browser)",
                      )
                    : voiceAsrStatus === "disabled"
                      ? t(
                          "voiceInput.serverAsrDisabled",
                          "Server voice transcription disabled (AUDIO_TRANSCRIBE_ENABLED=false)",
                        )
                      : t(
                          "voiceInput.fallbackHint",
                          "Live speech recognition unavailable — you can run a local mic check (audio stays in browser) or type directly.",
                        )}
                </span>
                {isVoiceRecorderSupported && (
                  <button
                    type="button"
                    disabled={isVoiceTranscribing}
                    title={
                      voiceAsrStatus === "disabled"
                        ? t(
                            "voiceInput.serverAsrDisabled",
                            "Server voice transcription disabled (AUDIO_TRANSCRIBE_ENABLED=false)",
                          )
                        : undefined
                    }
                    onClick={() => {
                      if (isVoiceRecording) {
                        if (voiceServerAsrEnabled) {
                          void stopVoiceRecordingAndTranscribe();
                        } else {
                          void stopVoiceRecording();
                        }
                      } else {
                        void startVoiceRecording();
                      }
                    }}
                    className="px-2 py-0.5 rounded bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-600 text-[11px] font-semibold shrink-0 cursor-pointer disabled:opacity-50"
                    data-testid="ai-assistant-voice-fallback-btn"
                  >
                    {isVoiceRecording
                      ? voiceServerAsrEnabled
                        ? t("voiceInput.stopAndTranscribeFallback", "Stop & Transcribe")
                        : t("voiceInput.stopRecordingFallback", "Stop Local Check")
                      : voiceServerAsrEnabled
                        ? t("voiceInput.recordTranscribeFallback", "Record & Transcribe")
                        : t("voiceInput.recordFallback", "Local Mic Check")}
                  </button>
                )}
              </div>
            )}
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={false}
              placeholder="Message AI Assistant..."
              className="w-full max-h-48 min-h-[56px] px-4 pt-4 pb-12 bg-transparent text-[#1f2937] dark:text-[#e5e7eb] text-[15px] resize-none outline-none placeholder:text-gray-400 dark:placeholder:text-gray-500 leading-relaxed"
              rows={input.split("\n").length > 1 ? Math.min(input.split("\n").length, 8) : 1}
            />
            <div className="absolute bottom-2 right-2 flex items-center justify-between left-4">
              <div className="flex items-center gap-2 text-xs text-gray-400">
                <Cpu className="w-3.5 h-3.5" />
                <span className="hidden sm:inline">ETAP Engineering Engine</span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    if (isVoiceListening) {
                      stopVoiceListening();
                    } else if (!isVoiceSupported && isVoiceRecorderSupported && isVoiceRecording) {
                      void stopVoiceRecording();
                    } else {
                      startVoiceListening();
                    }
                  }}
                  className={cn(
                    "p-2 rounded-xl transition-all duration-200 flex items-center justify-center cursor-pointer",
                    isVoiceListening || isVoiceRecording
                      ? "bg-amber-600 hover:bg-amber-700 text-white ring-2 ring-amber-400 animate-pulse shadow-md shadow-amber-500/30"
                      : "bg-gray-100 hover:bg-gray-200 dark:bg-gray-800 dark:hover:bg-gray-700 text-gray-600 dark:text-gray-300",
                  )}
                  aria-label={isVoiceListening ? t("voiceInput.stop", "Stop voice input") : t("voiceInput.start", "Start voice input")}
                  title={isVoiceListening ? t("voiceInput.stop", "Stop voice input") : t("voiceInput.start", "Start voice input")}
                  data-testid="ai-assistant-voice-btn"
                >
                  {isVoiceListening ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
                </button>
                <button
                  type="submit"
                  disabled={!input.trim()}
                  className={cn(
                    "p-2 rounded-xl transition-all duration-200 flex items-center justify-center",
                    !input.trim()
                      ? "bg-gray-100 dark:bg-gray-800 text-gray-400 cursor-not-allowed"
                      : "bg-[#d97706] hover:bg-[#b45309] text-white shadow-md shadow-amber-500/20",
                  )}
                >
                  <Send className="w-4 h-4" />
                </button>
              </div>
            </div>
          </form>
          <div className="text-center mt-3">
            <span className="text-[10px] text-gray-400 dark:text-gray-500">
              AI Assistant can make mistakes. Please verify critical engineering decisions.
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

function LoaderIcon(props: React.SVGProps<SVGSVGElement>) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width="24"
      height="24"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      role="img"
      aria-label="Loading"
      {...props}
    >
      <title>Loading</title>
      <path d="M21 12a9 9 0 1 1-6.219-8.56" />
    </svg>
  );
}
