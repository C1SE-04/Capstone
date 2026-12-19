"use client";

import React from "react";
import { signOut } from "next-auth/react";
import { useRouter } from "next/navigation";
import { X, KeyRound, Coffee, Lock, ArrowRight, Sparkles } from "lucide-react";

export type ByokErrorCode =
  | "ERR_NO_API_KEY"
  | "ERR_BYOK_INVALID"
  | "ERR_BYOK_QUOTA_EXCEEDED"
  | "ACCOUNT_LOCKED"
  | "BYOK_REQUIRED_FOR_STUDENT";

export interface ByokErrorState {
  errorCode: ByokErrorCode | string;
  message?: string;
}

interface ByokErrorModalProps {
  error: ByokErrorState | null;
  onClose: () => void;
}

const ERROR_CONTENT: Record<
  string,
  {
    title: string;
    description: string;
    hint: string;
    badge: string;
    iconType: "key" | "quota" | "lock" | "student";
  }
> = {
  ERR_NO_API_KEY: {
    title: "Chưa có Chìa khóa AI",
    description:
      "Bố/mẹ chưa thêm Chìa khóa AI (Google API Key) cho gia đình. Con hãy nhờ bố/mẹ vào mục Chìa khóa AI trên trang Phụ huynh để thêm nhé!",
    hint: "Chỉ mất 1 phút với video hướng dẫn sẵn trong Bảng điều khiển Phụ huynh.",
    badge: "Cần Bố/Mẹ hỗ trợ",
    iconType: "key",
  },
  ERR_BYOK_INVALID: {
    title: "Chìa khóa AI cần kiểm tra lại",
    description:
      "Chìa khóa AI của gia đình không hợp lệ hoặc đã bị thu hồi. Con hãy nhờ bố/mẹ kiểm tra lại trong mục Chìa khóa AI nhé!",
    hint: "Hệ thống đã gửi thông báo nhắc bố/mẹ kiểm tra lại Chìa khóa AI rồi ạ.",
    badge: "Cần kiểm tra Key",
    iconType: "key",
  },
  ERR_BYOK_QUOTA_EXCEEDED: {
    title: "Chú Cú cần nghỉ ngơi một chút!",
    description:
      "Chìa khóa AI hôm nay đã dùng hết lượt miễn phí rồi. Con hãy nghỉ ngơi một chút hoặc nhờ bố/mẹ thêm Chìa khóa AI từ Gmail khác nhé!",
    hint: "Bố/mẹ có thể thêm nhiều Key từ nhiều Gmail khác nhau để học thoải mái hơn.",
    badge: "Hết lượt hôm nay",
    iconType: "quota",
  },
  ACCOUNT_LOCKED: {
    title: "Tài khoản học tập đang tạm khóa",
    description:
      "Tài khoản học tập của con đang được bố/mẹ tạm khóa. Con hãy nghỉ ngơi hoặc hỏi bố/mẹ mở lại nhé!",
    hint: "Khi bố/mẹ mở khóa trong Bảng điều khiển Phụ huynh, con có thể đăng nhập học tiếp ngay.",
    badge: "Tạm khóa",
    iconType: "lock",
  },
  BYOK_REQUIRED_FOR_STUDENT: {
    title: "Con đã đăng nhập rồi!",
    description:
      "Tài khoản học sinh đã đăng nhập cần sử dụng phòng học chính với Chìa khóa AI của gia đình.",
    hint: "Nhấn nút bên dưới để vào phòng học chính và lưu lại lịch sử học tập của con nhé!",
    badge: "Phòng học chính",
    iconType: "student",
  },
};

export function ByokErrorModal({ error, onClose }: ByokErrorModalProps) {
  const router = useRouter();

  if (!error) return null;

  const meta = ERROR_CONTENT[error.errorCode] || {
    title: "Chú Cú gặp chút trục trặc nhỏ",
    description:
      "Chìa khóa AI tạm thời chưa sẵn sàng. Con hãy thử lại sau hoặc nhờ bố/mẹ kiểm tra trong mục Chìa khóa AI nhé!",
    hint: "SocraticKid luôn sẵn sàng đồng hành cùng con.",
    badge: "Thông báo",
    iconType: "key",
  };

  // Không bao giờ hiển thị lỗi kỹ thuật thô; chỉ ưu tiên message tiếng Việt thân thiện nếu hợp lệ
  const displayDesc =
    error.message &&
    !error.message.includes("Traceback") &&
    !error.message.includes("HTTP") &&
    !error.message.includes("Exception") &&
    !error.message.includes("AIza")
      ? error.message
      : meta.description;

  return (
    <div
      className="fixed inset-0 z-[110] flex items-center justify-center bg-black/55 p-4 backdrop-blur-xs animate-in fade-in duration-200"
      onClick={(e) => {
        if (e.target === e.currentTarget && error.errorCode !== "ACCOUNT_LOCKED") {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="relative w-full max-w-md bg-[#FFFBF5] rounded-3xl shadow-2xl border-2 border-[#F1CCA6] overflow-hidden animate-in zoom-in-95 duration-200"
      >
        <div className="h-1.5 w-full bg-gradient-to-r from-[#C1762A] via-[#F7AD62] to-[#C1762A]" />

        {error.errorCode !== "ACCOUNT_LOCKED" && (
          <button
            type="button"
            onClick={onClose}
            className="absolute top-4 right-4 p-1.5 rounded-full text-[#8C4905]/60 hover:text-[#8C4905] hover:bg-[#F7ECE1] transition-colors cursor-pointer"
            aria-label="Đóng thông báo"
          >
            <X size={18} />
          </button>
        )}

        <div className="p-6 sm:p-8 flex flex-col items-center text-center gap-4">
          {/* Linh vật Chú Cú SocraticKid */}
          <div className="relative">
            <div className="w-24 h-24 rounded-full overflow-hidden border-4 border-[#F1CCA6] shadow-md bg-[#F7ECE1]">
              <img
                src="/owl_mascot.jpg"
                alt="Chú Cú SocraticKid"
                className="w-full h-full object-cover"
              />
            </div>
            <div className="absolute -bottom-1 -right-1 w-8 h-8 rounded-full bg-[#C1762A] text-white flex items-center justify-center shadow-sm border-2 border-white">
              {meta.iconType === "lock" ? (
                <Lock size={14} />
              ) : meta.iconType === "quota" ? (
                <Coffee size={14} />
              ) : meta.iconType === "student" ? (
                <Sparkles size={14} />
              ) : (
                <KeyRound size={14} />
              )}
            </div>
          </div>

          <span className="px-3 py-1 rounded-full bg-[#F7ECE1] border border-[#F1CCA6] text-[11px] font-extrabold text-[#C1762A] uppercase tracking-wider">
            {meta.badge}
          </span>

          <div className="space-y-2">
            <h3 className="text-xl font-extrabold text-[#8C4905] leading-snug">
              {meta.title}
            </h3>
            <p className="text-sm text-[#7A3E04] leading-relaxed font-medium">
              {displayDesc}
            </p>
          </div>

          <div className="w-full p-3 rounded-2xl bg-[#F7ECE1]/70 border border-[#F1CCA6] text-xs text-[#8C4905] font-medium leading-relaxed">
            🦉 {meta.hint}
          </div>

          <div className="w-full pt-1 flex flex-col gap-2.5">
            {error.errorCode === "ACCOUNT_LOCKED" ? (
              <button
                type="button"
                onClick={() => signOut({ callbackUrl: "/?auth_error=ACCOUNT_LOCKED" })}
                className="w-full py-3 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white font-bold text-sm shadow-sm transition-all cursor-pointer"
              >
                Đăng xuất về trang chủ
              </button>
            ) : error.errorCode === "BYOK_REQUIRED_FOR_STUDENT" ? (
              <>
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    router.push("/dashboard/chat");
                  }}
                  className="w-full py-3 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white font-bold text-sm shadow-sm transition-all cursor-pointer inline-flex items-center justify-center gap-2"
                >
                  <span>Vào phòng học chính</span>
                  <ArrowRight size={16} />
                </button>
                <button
                  type="button"
                  onClick={onClose}
                  className="w-full py-2.5 rounded-xl border border-[#F1CCA6] text-[#8C4905] font-bold text-xs hover:bg-[#F7ECE1] transition-colors cursor-pointer"
                >
                  Đóng
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={onClose}
                className="w-full py-3 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white font-bold text-sm shadow-sm transition-all cursor-pointer"
              >
                Con đã hiểu rồi ạ
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
