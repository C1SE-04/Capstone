"use client";

import { useState, useEffect } from "react";
import { createPortal } from "react-dom";
import {
  X,
  KeyRound,
  ExternalLink,
  CheckCircle2,
  Loader2,
  Eye,
  EyeOff,
  PlayCircle,
  Sparkles,
  AlertCircle,
  Info,
} from "lucide-react";
import { useSession } from "next-auth/react";
import { authFetch } from "@/lib/authFetch";
import { ApiKeyGuideData, ParentApiKeyItem } from "./types";

interface AddApiKeyModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (savedKey: ParentApiKeyItem) => void;
  editingKey?: ParentApiKeyItem | null;
}

const DEFAULT_STEPS = [
  "Mở Google AI Studio bằng nút bên dưới và đăng nhập bằng tài khoản Gmail của bố/mẹ.",
  "Nhấn nút \"Create API key\" (Tạo khóa API) và chọn dự án mặc định nếu được hỏi.",
  "Sao chép chuỗi khóa bắt đầu bằng \"AIza...\" vừa được tạo.",
  "Dán khóa vào ô bên dưới, đặt tên gợi nhớ (VD: Key Gmail Bố) và nhấn Lưu & Kiểm tra.",
];

function getYoutubeEmbedUrl(url?: string | null): string | null {
  if (!url) return null;
  try {
    const trimmed = url.trim();
    const match = trimmed.match(
      /(?:youtube\.com\/(?:watch\?v=|embed\/|shorts\/)|youtu\.be\/)([a-zA-Z0-9_-]{6,})/
    );
    if (match && match[1]) {
      return `https://www.youtube.com/embed/${match[1]}`;
    }
  } catch {
    // ignore
  }
  return null;
}

function extractApiError(errData: any, fallback: string): string {
  const detail = errData?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) return detail[0]?.msg || fallback;
  if (detail && typeof detail === "object" && detail.message) return detail.message;
  if (errData?.message) return errData.message;
  return fallback;
}

export default function AddApiKeyModal({
  isOpen,
  onClose,
  onSuccess,
  editingKey = null,
}: AddApiKeyModalProps) {
  const isEditMode = Boolean(editingKey);
  const { data: session } = useSession();
  const [mounted, setMounted] = useState(false);

  const [label, setLabel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [isDefault, setIsDefault] = useState(false);

  const [guide, setGuide] = useState<ApiKeyGuideData>({
    source: "NONE",
    video_url: null,
    video_public_id: null,
    thumbnail_url: null,
    ai_studio_url: "https://aistudio.google.com/apikey",
    steps: DEFAULT_STEPS,
  });
  const [isLoadingGuide, setIsLoadingGuide] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [savedResult, setSavedResult] = useState<ParentApiKeyItem | null>(null);

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!isOpen) return;

    setErrorMsg("");
    setSavedResult(null);
    setShowKey(false);

    if (editingKey) {
      setLabel(editingKey.label);
      setApiKey("");
      setIsDefault(editingKey.is_default);
    } else {
      setLabel("");
      setApiKey("");
      setIsDefault(false);
    }

    const fetchGuide = async () => {
      if (!session?.access_token) return;
      setIsLoadingGuide(true);
      try {
        const backendUrl =
          process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
        const res = await authFetch(`${backendUrl}/guides/api-key`, {
          headers: { Authorization: `Bearer ${session.access_token}` },
        });
        if (res.ok) {
          const data: ApiKeyGuideData = await res.json();
          setGuide({
            source: data.source || "NONE",
            video_url: data.video_url || null,
            video_public_id: data.video_public_id || null,
            thumbnail_url: data.thumbnail_url || null,
            ai_studio_url: data.ai_studio_url || "https://aistudio.google.com/apikey",
            steps:
              Array.isArray(data.steps) && data.steps.length > 0
                ? data.steps
                : DEFAULT_STEPS,
          });
        }
      } catch (err) {
        console.warn("[AddApiKeyModal] Không tải được hướng dẫn:", err);
      } finally {
        setIsLoadingGuide(false);
      }
    };

    fetchGuide();
  }, [isOpen, editingKey, session?.access_token]);

  useEffect(() => {
    if (!isOpen) return;
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isSubmitting) onClose();
    };
    window.addEventListener("keydown", handleEsc);
    return () => window.removeEventListener("keydown", handleEsc);
  }, [isOpen, isSubmitting, onClose]);

  if (!isOpen || !mounted) return null;

  const youtubeEmbed =
    guide.source === "YOUTUBE" ? getYoutubeEmbedUrl(guide.video_url) : null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg("");

    const cleanLabel = label.trim();
    const cleanKey = apiKey.trim();

    if (!cleanLabel) {
      setErrorMsg("Vui lòng nhập tên gợi nhớ cho Chìa khóa AI.");
      return;
    }

    if (!isEditMode && !cleanKey) {
      setErrorMsg("Vui lòng dán Google API Key vào ô bên dưới.");
      return;
    }

    if (cleanKey && cleanKey.length < 10) {
      setErrorMsg("Định dạng Google API Key chưa hợp lệ (quá ngắn).");
      return;
    }

    setIsSubmitting(true);
    try {
      const backendUrl =
        process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";

      const url = isEditMode
        ? `${backendUrl}/parent/api-keys/${editingKey!.id}`
        : `${backendUrl}/parent/api-keys`;

      const payload: Record<string, any> = {
        label: cleanLabel,
        is_default: isDefault,
      };
      if (cleanKey) {
        payload.api_key = cleanKey;
      }

      const res = await authFetch(url, {
        method: isEditMode ? "PUT" : "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${session?.access_token}`,
        },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(
          extractApiError(
            errData,
            "Không thể lưu API Key. Vui lòng kiểm tra lại khóa Google Gemini."
          )
        );
      }

      const data: ParentApiKeyItem = await res.json();
      setSavedResult(data);

      setTimeout(() => {
        onSuccess(data);
        onClose();
      }, 1100);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Đã xảy ra lỗi khi kiểm tra API Key."
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4 backdrop-blur-xs overflow-y-auto"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isSubmitting) onClose();
      }}
    >
      <div className="bg-white rounded-3xl shadow-2xl p-6 sm:p-7 w-full max-w-2xl animate-in zoom-in-95 duration-200 border border-[#F1CCA6] relative my-auto text-stone-900 max-h-[92vh] overflow-y-auto">
        <button
          type="button"
          onClick={onClose}
          disabled={isSubmitting}
          className="absolute top-4 right-4 p-1.5 text-[#C1762A] hover:bg-[#F7ECE1] rounded-full transition-colors cursor-pointer disabled:opacity-50"
          aria-label="Đóng hộp thoại"
        >
          <X size={18} />
        </button>

        {savedResult ? (
          <div className="flex flex-col items-center text-center py-8 gap-3 animate-in fade-in duration-300">
            <div className="w-16 h-16 bg-emerald-100 rounded-full flex items-center justify-center">
              <CheckCircle2 size={36} className="text-emerald-600" />
            </div>
            <h3 className="text-xl font-extrabold text-[#8C4905]">
              {isEditMode
                ? "Cập nhật Chìa khóa AI thành công!"
                : "Đã lưu & xác thực Chìa khóa AI!"}
            </h3>
            <p className="text-sm text-[#7A3E04]">
              <strong>{savedResult.label}</strong> ({savedResult.key_masked}) đã sẵn sàng cho các con học tập.
            </p>
            {savedResult.is_shared_key && (
              <div className="mt-1 px-4 py-2 rounded-xl bg-amber-50 border border-amber-200 text-xs font-semibold text-[#8C4905]">
                ℹ️ Key này đang được dùng chung trong kho gia đình.
              </div>
            )}
          </div>
        ) : (
          <>
            {/* Header */}
            <div className="flex items-center gap-3 mb-4 pr-8">
              <div className="w-11 h-11 bg-[#F7ECE1] rounded-2xl flex items-center justify-center text-[#C1762A] shrink-0 border border-[#F1CCA6]">
                <KeyRound size={22} />
              </div>
              <div>
                <h3 className="text-lg sm:text-xl font-extrabold text-[#8C4905]">
                  {isEditMode
                    ? "Chỉnh sửa Chìa khóa AI"
                    : "Thêm Chìa khóa AI (Google API Key)"}
                </h3>
                <p className="text-xs text-[#C1762A] font-medium">
                  Miễn phí từ Google AI Studio — hoàn toàn thuộc quyền kiểm soát của gia đình
                </p>
              </div>
            </div>

            {/* Video & Hướng dẫn lấy API Key (hiển thị khi thêm mới hoặc mở xem) */}
            {!isEditMode && (
              <div className="mb-5 rounded-2xl bg-[#F7ECE1]/60 border border-[#F1CCA6] p-4 space-y-4">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-sm font-extrabold text-[#8C4905]">
                    <PlayCircle size={18} className="text-[#C1762A]" />
                    <span>Hướng dẫn lấy Google API Key miễn phí (4 bước)</span>
                  </div>
                  <a
                    href={guide.ai_studio_url || "https://aistudio.google.com/apikey"}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white text-xs font-bold shadow-xs transition-all shrink-0"
                  >
                    <span>Mở Google AI Studio ↗</span>
                    <ExternalLink size={13} />
                  </a>
                </div>

                {/* Video player */}
                {isLoadingGuide ? (
                  <div className="h-44 rounded-xl bg-[#F1CCA6]/40 animate-pulse flex items-center justify-center text-xs text-[#8C4905] font-medium">
                    Đang tải video hướng dẫn...
                  </div>
                ) : guide.source === "CLOUDINARY" && guide.video_url ? (
                  <div className="rounded-xl overflow-hidden bg-black border border-[#F1CCA6]">
                    <video
                      controls
                      preload="metadata"
                      poster={guide.thumbnail_url || undefined}
                      src={guide.video_url}
                      className="w-full max-h-64 mx-auto"
                    />
                  </div>
                ) : guide.source === "YOUTUBE" && youtubeEmbed ? (
                  <div className="aspect-video w-full rounded-xl overflow-hidden bg-black border border-[#F1CCA6]">
                    <iframe
                      src={youtubeEmbed}
                      title="Hướng dẫn lấy Google API Key"
                      className="w-full h-full"
                      allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
                      allowFullScreen
                    />
                  </div>
                ) : null}

                {/* 4 bước hướng dẫn ngắn gọn */}
                <ol className="space-y-2">
                  {(guide.steps.length > 0 ? guide.steps : DEFAULT_STEPS).map(
                    (step, idx) => (
                      <li
                        key={idx}
                        className="flex items-start gap-2.5 text-xs text-[#8C4905] leading-relaxed"
                      >
                        <span className="w-5 h-5 rounded-full bg-[#C1762A] text-white font-extrabold text-[11px] flex items-center justify-center shrink-0 mt-0.5">
                          {idx + 1}
                        </span>
                        <span className="font-medium">{step}</span>
                      </li>
                    )
                  )}
                </ol>

                {/* Giải thích thêm nhiều Gmail / dùng chung */}
                <div className="p-3 rounded-xl bg-white/90 border border-[#F1CCA6] flex items-start gap-2.5 text-xs text-[#7A3E04]">
                  <Sparkles size={16} className="text-[#C1762A] shrink-0 mt-0.5" />
                  <p className="leading-relaxed">
                    <strong>Mẹo cho gia đình:</strong> Nhà nhiều con có thể thêm nhiều Key từ nhiều Gmail khác nhau để không bị hết lượt. Khi một Key hết lượt miễn phí trong ngày, SocraticKid sẽ tự động chuyển sang Key dự phòng khác!
                  </p>
                </div>
              </div>
            )}

            {/* Form nhập Key */}
            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-[#8C4905] mb-1.5">
                  Tên gợi nhớ <span className="text-red-500">*</span>
                </label>
                <input
                  type="text"
                  value={label}
                  onChange={(e) => {
                    setLabel(e.target.value);
                    if (errorMsg) setErrorMsg("");
                  }}
                  placeholder="VD: Key Gmail Bố, Key dự phòng 2..."
                  disabled={isSubmitting}
                  maxLength={100}
                  className="w-full px-3.5 py-2.5 rounded-xl bg-[#F7ECE1]/60 border border-[#F1CCA6] text-sm text-stone-900 focus:outline-none focus:border-[#C1762A] focus:ring-2 focus:ring-[#C1762A]/20"
                />
              </div>

              <div>
                <label className="block text-xs font-bold text-[#8C4905] mb-1.5">
                  {isEditMode
                    ? "Google API Key mới (để trống nếu chỉ đổi tên/mặc định)"
                    : "Dán Google API Key tại đây"}{" "}
                  {!isEditMode && <span className="text-red-500">*</span>}
                </label>
                <div className="relative">
                  <input
                    type={showKey ? "text" : "password"}
                    value={apiKey}
                    onChange={(e) => {
                      setApiKey(e.target.value);
                      if (errorMsg) setErrorMsg("");
                    }}
                    placeholder={
                      isEditMode
                        ? `Đang dùng: ${editingKey?.key_masked}`
                        : "AIzaSy..."
                    }
                    disabled={isSubmitting}
                    autoComplete="off"
                    className="w-full pl-3.5 pr-10 py-2.5 rounded-xl bg-[#F7ECE1]/60 border border-[#F1CCA6] text-sm font-mono text-stone-900 focus:outline-none focus:border-[#C1762A] focus:ring-2 focus:ring-[#C1762A]/20"
                  />
                  <button
                    type="button"
                    onClick={() => setShowKey(!showKey)}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-stone-400 hover:text-[#8C4905] cursor-pointer"
                  >
                    {showKey ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </div>
                <p className="mt-1 text-[11px] text-[#7A3E04] flex items-center gap-1">
                  <Info size={12} className="text-[#C1762A] shrink-0" />
                  Key được mã hóa an toàn trước khi lưu và tự động kiểm tra kết nối với Google Gemini.
                </p>
              </div>

              <label className="flex items-center gap-2.5 text-xs font-bold text-[#8C4905] cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={isDefault}
                  onChange={(e) => setIsDefault(e.target.checked)}
                  disabled={isSubmitting}
                  className="rounded text-[#C1762A] focus:ring-[#C1762A] cursor-pointer"
                />
                <span>Đặt làm Chìa khóa AI mặc định cho gia đình</span>
              </label>

              {errorMsg && (
                <div className="p-3 rounded-xl bg-red-50 border border-red-200 text-xs font-bold text-[#EF4444] flex items-start gap-2">
                  <AlertCircle size={15} className="shrink-0 mt-0.5" />
                  <span>{errorMsg}</span>
                </div>
              )}

              <div className="flex gap-3 pt-2">
                <button
                  type="button"
                  onClick={onClose}
                  disabled={isSubmitting}
                  className="flex-1 py-2.5 rounded-xl border-2 border-[#F1CCA6] text-[#8C4905] font-bold text-sm hover:bg-[#F7ECE1] transition-colors disabled:opacity-60 cursor-pointer"
                >
                  Huỷ
                </button>
                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="flex-1 py-2.5 rounded-xl bg-[#C1762A] text-white font-bold text-sm hover:bg-[#8C4905] shadow-md transition-all disabled:opacity-60 cursor-pointer flex items-center justify-center gap-2"
                >
                  {isSubmitting ? (
                    <>
                      <Loader2 size={16} className="animate-spin" />
                      <span>Đang kiểm tra & lưu...</span>
                    </>
                  ) : isEditMode ? (
                    "Lưu cập nhật"
                  ) : (
                    "Kiểm tra & Lưu API Key"
                  )}
                </button>
              </div>
            </form>
          </>
        )}
      </div>
    </div>,
    document.body
  );
}
