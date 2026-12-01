import { X } from "lucide-react";
import { type ReactNode, useId, useRef } from "react";
import { createPortal } from "react-dom";
import { useDialogA11y } from "../../hooks/useDialogA11y";
import { cn } from "../../utils/helpers";

interface ModalProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly title?: string;
  readonly subtitle?: string;
  readonly size?: "sm" | "md" | "lg" | "xl" | "full";
  readonly children: ReactNode;
  readonly footer?: ReactNode;
  readonly closeOnOverlay?: boolean;
}

const sizeStyles = {
  sm: "max-w-sm",
  md: "max-w-lg",
  lg: "max-w-2xl",
  xl: "max-w-4xl",
  full: "max-w-[90vw]",
};

export function Modal({
  open,
  onClose,
  title,
  subtitle,
  size = "md",
  children,
  footer,
  closeOnOverlay = true,
}: ModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);

  useDialogA11y({ open, onClose, dialogRef });

  if (!open) return null;

  const modalNode = (
    <div
      role="presentation"
      onClick={(e) => e.stopPropagation()}
      className="fixed inset-0 z-[var(--z-modal-backdrop)] flex items-center justify-center p-4"
    >
      {/* Backdrop */}
      <div // NOSONAR — S6848: non-interactive DOM role; intentional
        className="absolute inset-0 bg-black/60 backdrop-blur-sm"
        role="button"
        tabIndex={closeOnOverlay ? 0 : -1}
        aria-label="Close modal"
        onClick={closeOnOverlay ? onClose : undefined}
        onKeyDown={(e) => {
          if (closeOnOverlay && (e.key === "Enter" || e.key === " ")) {
            e.preventDefault();
            onClose();
          }
        }}
      />

      {/* Content */}
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title ? titleId : undefined}
        tabIndex={-1}
        className={cn(
          "relative z-[var(--z-modal)] w-full rounded-xl max-h-[90dvh] flex flex-col",
          "bg-[var(--bg-secondary)] border border-[var(--border-primary)]",
          "shadow-[var(--shadow-modal)] focus:outline-none",
          sizeStyles[size],
        )}
      >
        {/* Header */}
        {(title || subtitle) && (
          <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--border-primary)] shrink-0">
            <div>
              {title && (
                <h2 id={titleId} className="text-lg font-semibold text-[var(--text-primary)]">
                  {title}
                </h2>
              )}
              {subtitle && <p className="text-sm text-[var(--text-tertiary)] mt-0.5">{subtitle}</p>}
            </div>
            <button
              onClick={onClose}
              className="p-2 min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg hover:bg-[var(--bg-elevated)] text-[var(--text-tertiary)] hover:text-[var(--text-primary)] transition-colors focus:outline-none focus:ring-2 focus:ring-[var(--ring)] cursor-pointer"
              aria-label="Close"
              type="button"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        )}

        {/* Body */}
        <div className="px-6 py-4 flex-1 min-h-0 overflow-y-auto">{children}</div>

        {/* Footer */}
        {footer && (
          <div className="flex items-center justify-end gap-3 px-6 py-4 border-t border-[var(--border-primary)] shrink-0">
            {footer}
          </div>
        )}
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modalNode, document.body) : modalNode;
}
