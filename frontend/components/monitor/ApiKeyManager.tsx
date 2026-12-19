"use client";

import { useState, useEffect, useCallback } from "react";
import { useSession } from "next-auth/react";
import {
  KeyRound,
  Plus,
  RefreshCw,
  Star,
  Trash2,
  Edit2,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Users,
  Info,
} from "lucide-react";
import { authFetch } from "@/lib/authFetch";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import AddApiKeyModal from "./AddApiKeyModal";
import { ParentApiKeyItem, MONITOR_EVENTS } from "./types";

interface ApiKeyManagerProps {
  onKeysChange?: (keys: ParentApiKeyItem[]) => void;
}

function extractErrorMessage(err: any, fallback: string): string {
  const detail = err?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object" && typeof detail.message === "string" && detail.message.trim()) {
    return detail.message;
  }
  if (typeof err?.message === "string" && err.message.trim()) return err.message;
  return fallback;
}

export default function ApiKeyManager({ onKeysChange }: ApiKeyManagerProps) {
  const { data: session } = useSession();
  const [keys, setKeys] = useState<ParentApiKeyItem[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [verifyingId, setVerifyingId] = useState<string | null>(null);
  const [settingDefaultId, setSettingDefaultId] = useState<string | null>(null);
  const [deletingKey, setDeletingKey] = useState<ParentApiKeyItem | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);

  const [isAddModalOpen, setIsAddModalOpen] = useState(false);
  const [editingKey, setEditingKey] = useState<ParentApiKeyItem | null>(null);
  const [feedback, setFeedback] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);

  const backendUrl =
    process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";

  const fetchKeys = useCallback(async () => {
    if (!session?.access_token) return;
    setIsLoading(true);
    try {
      const res = await authFetch(`${backendUrl}/parent/api-keys`, {
        headers: { Authorization: `Bearer ${session.access_token}` },
      });
      if (res.ok) {
        const data = await res.json();
        const items: ParentApiKeyItem[] = Array.isArray(data?.items)
          ? data.items
          : Array.isArray(data)
          ? data
          : [];
        setKeys(items);
        onKeysChange?.(items);
      }
    } catch (err) {
      console.error("[ApiKeyManager] Lỗi tải danh sách API Key:", err);
    } finally {
      setIsLoading(false);
    }
  }, [session?.access_token, backendUrl, onKeysChange]);

  useEffect(() => {
    fetchKeys();
  }, [fetchKeys]);

  // Lắng nghe sự kiện mở modal thêm Key (từ OnboardingChecklistBanner) hoặc cập nhật danh sách con
  useEffect(() => {
    const handleKeysUpdated = () => {
      fetchKeys();
    };
    const handleOpenAddKey = () => {
      setEditingKey(null);
      setIsAddModalOpen(true);
    };
    window.addEventListener(MONITOR_EVENTS.KEYS_UPDATED, handleKeysUpdated);
    window.addEventListener(MONITOR_EVENTS.OPEN_ADD_API_KEY, handleOpenAddKey);
    return () => {
      window.removeEventListener(MONITOR_EVENTS.KEYS_UPDATED, handleKeysUpdated);
      window.removeEventListener(MONITOR_EVENTS.OPEN_ADD_API_KEY, handleOpenAddKey);
    };
  }, [fetchKeys]);

  const showNotice = (type: "success" | "error", text: string) => {
    setFeedback({ type, text });
    setTimeout(() => setFeedback(null), 4000);
  };

  const handleVerifyKey = async (keyItem: ParentApiKeyItem) => {
    if (!session?.access_token || verifyingId) return;
    setVerifyingId(keyItem.id);
    try {
      const res = await authFetch(
        `${backendUrl}/parent/api-keys/${keyItem.id}/verify`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${session.access_token}` },
        }
      );
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        showNotice("success", `Key "${keyItem.label}" đang hoạt động tốt!`);
      } else {
        showNotice(
          "error",
          extractErrorMessage(
            data,
            `Key "${keyItem.label}" hiện không hợp lệ hoặc đã hết lượt.`
          )
        );
      }
      await fetchKeys();
    } catch {
      showNotice("error", "Không thể kết nối máy chủ để kiểm tra API Key.");
    } finally {
      setVerifyingId(null);
    }
  };

  const handleSetDefault = async (keyItem: ParentApiKeyItem) => {
    if (!session?.access_token || settingDefaultId || keyItem.is_default) return;
    setSettingDefaultId(keyItem.id);
    try {
      const res = await authFetch(`${backendUrl}/parent/api-keys/${keyItem.id}`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ is_default: true }),
      });
      if (res.ok) {
        showNotice("success", `Đã đặt "${keyItem.label}" làm Chìa khóa mặc định.`);
        await fetchKeys();
      } else {
        const err = await res.json().catch(() => ({}));
        showNotice(
          "error",
          extractErrorMessage(err, "Không thể đặt Key mặc định.")
        );
      }
    } catch {
      showNotice("error", "Lỗi kết nối khi cập nhật Key mặc định.");
    } finally {
      setSettingDefaultId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deletingKey || !session?.access_token || isDeleting) return;
    setIsDeleting(true);
    try {
      const res = await authFetch(
        `${backendUrl}/parent/api-keys/${deletingKey.id}`,
        {
          method: "DELETE",
          headers: { Authorization: `Bearer ${session.access_token}` },
        }
      );
      if (res.ok) {
        showNotice("success", `Đã xóa Chìa khóa "${deletingKey.label}".`);
        setDeletingKey(null);
        await fetchKeys();
        window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.REFRESH_STUDENTS));
      } else {
        const err = await res.json().catch(() => ({}));
        showNotice(
          "error",
          extractErrorMessage(err, "Không thể xóa API Key.")
        );
      }
    } catch {
      showNotice("error", "Lỗi kết nối khi xóa API Key.");
    } finally {
      setIsDeleting(false);
    }
  };

  const renderStatusBadge = (status: string) => {
    if (status === "ACTIVE") {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
          <CheckCircle2 size={12} />
          Hoạt động
        </span>
      );
    }
    if (status === "QUOTA_EXCEEDED") {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-amber-50 text-amber-800 border border-amber-300">
          <AlertTriangle size={12} />
          Hết lượt hôm nay
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-red-50 text-red-700 border border-red-200">
        <XCircle size={12} />
        Không hợp lệ
      </span>
    );
  };

  return (
    <section className="bg-white rounded-2xl border border-[#F1CCA6] p-5 sm:p-6 shadow-sm mb-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div className="flex items-start gap-3">
          <div className="w-10 h-10 rounded-xl bg-[#F7ECE1] text-[#C1762A] flex items-center justify-center shrink-0 border border-[#F1CCA6]">
            <KeyRound size={20} />
          </div>
          <div>
            <h2 className="text-lg font-extrabold text-[#8C4905] flex items-center gap-2">
              Chìa khóa AI (Google API Key)
              <span className="text-xs font-bold px-2 py-0.5 rounded-full bg-[#F7ECE1] text-[#C1762A] border border-[#F1CCA6]">
                {keys.length} Key
              </span>
            </h2>
            <p className="text-xs text-[#7A3E04] mt-0.5">
              Cung cấp chìa khóa Google Gemini miễn phí để các con trò chuyện cùng gia sư AI SocraticKid.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => {
            setEditingKey(null);
            setIsAddModalOpen(true);
          }}
          className="inline-flex items-center justify-center gap-1.5 px-4 py-2.5 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white font-bold text-xs sm:text-sm shadow-xs transition-all cursor-pointer shrink-0"
        >
          <Plus size={16} />
          <span>Thêm API Key</span>
        </button>
      </div>

      {feedback && (
        <div
          className={`mb-4 px-4 py-2.5 rounded-xl text-xs font-bold border ${
            feedback.type === "success"
              ? "bg-emerald-50 border-emerald-200 text-emerald-800"
              : "bg-red-50 border-red-200 text-red-700"
          }`}
        >
          {feedback.text}
        </div>
      )}

      {isLoading ? (
        <div className="space-y-3">
          <div className="h-20 rounded-xl bg-[#F7ECE1]/60 animate-pulse" />
        </div>
      ) : keys.length === 0 ? (
        <div className="p-6 rounded-2xl bg-[#F7ECE1]/50 border border-dashed border-[#C1762A]/40 text-center space-y-3">
          <p className="text-sm font-bold text-[#8C4905]">
            Gia đình chưa có Chìa khóa AI nào
          </p>
          <p className="text-xs text-[#7A3E04] max-w-md mx-auto leading-relaxed">
            Bố/mẹ chỉ mất 1 phút để lấy khóa miễn phí từ Google AI Studio (có sẵn video hướng dẫn từng bước). Nhà nhiều con có thể thêm nhiều Key từ nhiều Gmail khác nhau để không lo hết lượt.
          </p>
          <button
            type="button"
            onClick={() => {
              setEditingKey(null);
              setIsAddModalOpen(true);
            }}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white font-bold text-xs cursor-pointer shadow-xs"
          >
            <Plus size={15} />
            <span>Thêm API Key đầu tiên</span>
          </button>
        </div>
      ) : (
        <div className="space-y-3">
          {keys.map((item) => {
            const assignedList = item.assigned_students || [];
            return (
              <div
                key={item.id}
                className="p-4 rounded-2xl border border-[#F1CCA6] bg-[#FDFBF8] hover:bg-[#F7ECE1]/30 transition-colors flex flex-col lg:flex-row lg:items-center justify-between gap-4"
              >
                <div className="space-y-1.5 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-extrabold text-sm text-[#8C4905]">
                      {item.label}
                    </span>
                    <span className="font-mono text-xs px-2.5 py-0.5 rounded-lg bg-white border border-[#F1CCA6] text-stone-700 font-semibold">
                      {item.key_masked}
                    </span>
                    {renderStatusBadge(item.status)}
                    {item.is_default && (
                      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-[#C1762A] text-white">
                        <Star size={11} className="fill-white" />
                        Mặc định
                      </span>
                    )}
                  </div>

                  {/* Học sinh được gán & ghi chú dùng chung */}
                  <div className="flex flex-wrap items-center gap-2 text-xs text-[#7A3E04]">
                    <span className="inline-flex items-center gap-1 font-semibold">
                      <Users size={13} className="text-[#C1762A]" />
                      {assignedList.length > 0
                        ? `Đang gán cho: ${assignedList
                            .map((s) => s.nickname || s.username || "Học sinh")
                            .join(", ")}`
                        : "Dùng chung cho gia đình"}
                    </span>
                    {item.is_shared_key && (
                      <span className="inline-flex items-center gap-1 text-[11px] text-[#8C4905] bg-[#F7ECE1] px-2 py-0.5 rounded-md border border-[#F1CCA6]">
                        <Info size={11} className="text-[#C1762A]" />
                        Key dùng chung trong kho gia đình
                      </span>
                    )}
                  </div>

                  {item.status !== "ACTIVE" && item.last_error_message && (
                    <p className="text-[11px] text-red-700 bg-red-50/80 px-2.5 py-1 rounded-lg border border-red-200">
                      {item.last_error_message}
                    </p>
                  )}
                </div>

                {/* Action buttons */}
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => handleVerifyKey(item)}
                    disabled={verifyingId === item.id}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white border border-[#F1CCA6] hover:bg-[#F7ECE1] text-[#8C4905] text-xs font-bold transition-colors cursor-pointer disabled:opacity-50"
                  >
                    <RefreshCw
                      size={13}
                      className={verifyingId === item.id ? "animate-spin" : ""}
                    />
                    <span>Kiểm tra lại</span>
                  </button>

                  {!item.is_default && (
                    <button
                      type="button"
                      onClick={() => handleSetDefault(item)}
                      disabled={settingDefaultId === item.id}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white border border-[#F1CCA6] hover:bg-[#F7ECE1] text-[#C1762A] text-xs font-bold transition-colors cursor-pointer disabled:opacity-50"
                    >
                      <Star size={13} />
                      <span>Đặt mặc định</span>
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => {
                      setEditingKey(item);
                      setIsAddModalOpen(true);
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl bg-white border border-[#F1CCA6] hover:bg-[#F7ECE1] text-[#8C4905] text-xs font-bold transition-colors cursor-pointer"
                    title="Sửa API Key"
                  >
                    <Edit2 size={13} />
                    <span>Sửa</span>
                  </button>

                  <button
                    type="button"
                    onClick={() => setDeletingKey(item)}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl bg-white border border-red-200 hover:bg-red-50 text-red-600 text-xs font-bold transition-colors cursor-pointer"
                    title="Xóa API Key"
                  >
                    <Trash2 size={13} />
                    <span>Xóa</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Modal Thêm / Sửa API Key */}
      <AddApiKeyModal
        isOpen={isAddModalOpen}
        onClose={() => {
          setIsAddModalOpen(false);
          setEditingKey(null);
        }}
        editingKey={editingKey}
        onSuccess={() => {
          fetchKeys();
          window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.REFRESH_STUDENTS));
        }}
      />

      {/* Modal Xác nhận Xóa API Key */}
      <ConfirmDialog
        isOpen={Boolean(deletingKey)}
        onClose={() => setDeletingKey(null)}
        onConfirm={handleConfirmDelete}
        title="Xóa Chìa khóa AI?"
        description="Nếu xóa Key này, các con đang dùng Key này sẽ tự động chuyển sang Key mặc định khác (nếu có)."
        previewLabel="Chìa khóa AI:"
        previewText={
          deletingKey ? `${deletingKey.label} (${deletingKey.key_masked})` : undefined
        }
        confirmLabel="Xác nhận xóa"
        loadingLabel="Đang xóa..."
        isLoading={isDeleting}
        variant="danger"
      />
    </section>
  );
}
