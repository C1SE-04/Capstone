"use client";

import React, { useEffect } from "react";
import { AlertCircle, AlertTriangle, Info, RefreshCw, Trash2, X } from "lucide-react";

export type ConfirmDialogVariant = "danger" | "warning" | "info";

interface ConfirmDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void | Promise<void>;
  title: string;
  description?: string;
  previewLabel?: string;
  previewText?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  hideCancel?: boolean;
  variant?: ConfirmDialogVariant;
  isLoading?: boolean;
  loadingLabel?: string;
  icon?: React.ReactNode;
  showInput?: boolean;
  inputLabel?: string;
  inputValue?: string;
  inputPlaceholder?: string;
  onInputChange?: (value: string) => void;
  inputError?: string | null;
}

/**
 * Modal xác nhận / thông báo / nhập liệu đồng bộ giao diện SocraticKid,
 * thay thế cho window.confirm, window.alert và window.prompt mặc định của trình duyệt.
 */
export function ConfirmDialog({
  isOpen,
  onClose,
  onConfirm,
  title,
  description,
  previewLabel,
  previewText,
  confirmLabel = "Xác nhận",
  cancelLabel = "Hủy bỏ",
  hideCancel = false,
  variant = "danger",
  isLoading = false,
  loadingLabel = "Đang xử lý...",
  icon,
  showInput = false,
  inputLabel,
  inputValue = "",
  inputPlaceholder,
  onInputChange,
  inputError,
}: ConfirmDialogProps) {
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isLoading) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, isLoading, onClose]);

  if (!isOpen) return null;

  const variantStyles: Record<
    ConfirmDialogVariant,
    { iconBox: string; defaultIcon: React.ReactNode; confirmBtn: string }
  > = {
    danger: {
      iconBox: "bg-red-50 border-red-200 text-red-600",
      defaultIcon: <Trash2 size={18} />,
      confirmBtn: "bg-red-600 hover:bg-red-700 text-white",
    },
    warning: {
      iconBox: "bg-amber-50 border-amber-200 text-[#C1762A]",
      defaultIcon: <AlertTriangle size={18} />,
      confirmBtn: "bg-[#C1762A] hover:bg-[#8C4905] text-white",
    },
    info: {
      iconBox: "bg-[#F7ECE1] border-[#F1CCA6] text-[#8C4905]",
      defaultIcon: <Info size={18} />,
      confirmBtn: "bg-[#C1762A] hover:bg-[#8C4905] text-white",
    },
  };

  const styles = variantStyles[variant];

  return (
    <div
      className="fixed inset-0 z-50 bg-black/40 backdrop-blur-2xs flex items-center justify-center p-4 animate-in fade-in duration-200"
      onClick={() => !isLoading && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="bg-white rounded-2xl max-w-md w-full border border-[#F1CCA6] shadow-xl p-6 space-y-5 animate-in zoom-in-95 duration-200 text-left"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <div
              className={`w-10 h-10 rounded-xl border flex items-center justify-center shrink-0 ${styles.iconBox}`}
            >
              {icon ?? styles.defaultIcon}
            </div>
            <div>
              <h3 className="text-base font-extrabold text-[#8C4905] leading-snug">
                {title}
              </h3>
              {description && (
                <p className="text-xs text-stone-600 mt-1 leading-relaxed">
                  {description}
                </p>
              )}
            </div>
          </div>

          <button
            type="button"
            onClick={() => !isLoading && onClose()}
            disabled={isLoading}
            className="text-stone-400 hover:text-stone-600 p-1 rounded-lg cursor-pointer disabled:opacity-40 shrink-0"
            aria-label="Đóng hộp thoại"
          >
            <X size={18} />
          </button>
        </div>

        {previewText && (
          <div className="bg-[#FDFBF7] border border-[#F1CCA6] rounded-xl p-3.5 space-y-1.5">
            {previewLabel && (
              <p className="text-[11px] font-bold text-[#8C4905] uppercase tracking-wider">
                {previewLabel}
              </p>
            )}
            <p className="text-sm font-medium text-stone-800 line-clamp-3">
              {previewText}
            </p>
          </div>
        )}

        {showInput && (
          <div className="space-y-1.5">
            {inputLabel && (
              <label className="block text-xs font-bold text-[#8C4905] uppercase tracking-wider">
                {inputLabel}
              </label>
            )}
            <input
              type="text"
              autoFocus
              value={inputValue}
              onChange={(e) => onInputChange?.(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !isLoading) {
                  e.preventDefault();
                  onConfirm();
                }
              }}
              placeholder={inputPlaceholder}
              className="w-full px-3.5 py-2.5 text-sm bg-[#FDFBF7] border border-[#F1CCA6] rounded-xl text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#C1762A]/20 focus:border-[#C1762A]"
            />
            {inputError && (
              <p className="text-xs text-red-600 font-semibold flex items-center gap-1 pt-0.5">
                <AlertCircle size={13} />
                {inputError}
              </p>
            )}
          </div>
        )}

        <div className="flex items-center justify-end gap-2.5 border-t border-[#F6DECA] pt-4">
          {!hideCancel && (
            <button
              type="button"
              onClick={onClose}
              disabled={isLoading}
              className="px-4 py-2 text-xs md:text-sm font-bold text-stone-600 hover:bg-stone-100 rounded-xl transition-all cursor-pointer disabled:opacity-50"
            >
              {cancelLabel}
            </button>
          )}
          <button
            type="button"
            onClick={onConfirm}
            disabled={isLoading}
            className={`inline-flex items-center gap-1.5 px-4 py-2 text-xs md:text-sm font-extrabold rounded-xl shadow-xs transition-all cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${styles.confirmBtn}`}
          >
            {isLoading && <RefreshCw size={15} className="animate-spin" />}
            <span>{isLoading ? loadingLabel : confirmLabel}</span>
          </button>
        </div>
      </div>
    </div>
  );
}

export default ConfirmDialog;
