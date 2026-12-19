"use client";

import { CheckCircle2, Circle, KeyRound, UserPlus, Sparkles } from "lucide-react";
import { ParentApiKeyItem, MONITOR_EVENTS } from "./types";

interface OnboardingChecklistBannerProps {
  keys: ParentApiKeyItem[];
  hasStudents: boolean;
}

export default function OnboardingChecklistBanner({
  keys,
  hasStudents,
}: OnboardingChecklistBannerProps) {
  const hasActiveKey = keys.some((k) => k.status === "ACTIVE");
  const hasAnyKey = keys.length > 0;
  const allCompleted = hasActiveKey && hasStudents;

  if (allCompleted) {
    return null;
  }

  return (
    <div className="bg-gradient-to-r from-[#FFF8F0] to-[#F7ECE1] rounded-2xl border-2 border-[#C1762A]/30 p-5 sm:p-6 mb-6 shadow-xs">
      <div className="flex items-start gap-3 mb-4">
        <div className="w-10 h-10 rounded-xl bg-[#C1762A] text-white flex items-center justify-center shrink-0 shadow-xs">
          <Sparkles size={20} />
        </div>
        <div>
          <h2 className="text-base sm:text-lg font-extrabold text-[#8C4905]">
            Chào mừng Bố/Mẹ! Hoàn tất 3 bước để con bắt đầu học ngay
          </h2>
          <p className="text-xs text-[#7A3E04] mt-0.5">
            Chỉ mất 1–2 phút thiết lập ban đầu cho cả gia đình.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {/* Bước 1 */}
        <div className="p-3.5 rounded-xl bg-white/90 border border-emerald-200 flex items-start gap-2.5">
          <CheckCircle2 size={18} className="text-emerald-600 shrink-0 mt-0.5" />
          <div>
            <p className="text-xs font-extrabold text-emerald-900">
              1. Tạo tài khoản Phụ huynh
            </p>
            <p className="text-[11px] text-emerald-700 mt-0.5">
              Đã hoàn tất xác thực tài khoản!
            </p>
          </div>
        </div>

        {/* Bước 2: Thêm API Key */}
        <div
          className={`p-3.5 rounded-xl border flex flex-col justify-between gap-2.5 ${
            hasActiveKey
              ? "bg-white/90 border-emerald-200"
              : "bg-white border-[#C1762A]/40 shadow-2xs"
          }`}
        >
          <div className="flex items-start gap-2.5">
            {hasActiveKey ? (
              <CheckCircle2 size={18} className="text-emerald-600 shrink-0 mt-0.5" />
            ) : (
              <Circle size={18} className="text-[#C1762A] shrink-0 mt-0.5" />
            )}
            <div>
              <p className="text-xs font-extrabold text-[#8C4905]">
                2. Thêm Chìa khóa AI (Google API Key)
              </p>
              <p className="text-[11px] text-[#7A3E04] mt-0.5">
                {hasActiveKey
                  ? "Đã có Key đang hoạt động ✓"
                  : hasAnyKey
                  ? "Key hiện tại cần kiểm tra hoặc thêm Key mới."
                  : "Miễn phí từ Google AI Studio (có video hướng dẫn)."}
              </p>
            </div>
          </div>

          {!hasActiveKey && (
            <button
              type="button"
              onClick={() =>
                window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.OPEN_ADD_API_KEY))
              }
              className="w-full py-1.5 px-3 rounded-lg bg-[#C1762A] hover:bg-[#8C4905] text-white text-xs font-bold inline-flex items-center justify-center gap-1.5 cursor-pointer transition-colors"
            >
              <KeyRound size={13} />
              <span>Thêm API Key ngay</span>
            </button>
          )}
        </div>

        {/* Bước 3: Tạo tài khoản cho con */}
        <div
          className={`p-3.5 rounded-xl border flex flex-col justify-between gap-2.5 ${
            hasStudents
              ? "bg-white/90 border-emerald-200"
              : "bg-white border-[#C1762A]/40 shadow-2xs"
          }`}
        >
          <div className="flex items-start gap-2.5">
            {hasStudents ? (
              <CheckCircle2 size={18} className="text-emerald-600 shrink-0 mt-0.5" />
            ) : (
              <Circle size={18} className="text-[#C1762A] shrink-0 mt-0.5" />
            )}
            <div>
              <p className="text-xs font-extrabold text-[#8C4905]">
                3. Tạo tài khoản học tập cho con
              </p>
              <p className="text-[11px] text-[#7A3E04] mt-0.5">
                {hasStudents
                  ? "Đã tạo tài khoản cho con ✓"
                  : "Tạo tên đăng nhập & mật khẩu riêng cho con (tối đa 5 con)."}
              </p>
            </div>
          </div>

          {!hasStudents && (
            <button
              type="button"
              onClick={() =>
                window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.OPEN_ADD_STUDENT))
              }
              className="w-full py-1.5 px-3 rounded-lg bg-[#8C4905] hover:bg-[#C1762A] text-white text-xs font-bold inline-flex items-center justify-center gap-1.5 cursor-pointer transition-colors"
            >
              <UserPlus size={13} />
              <span>Tạo tài khoản con</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
