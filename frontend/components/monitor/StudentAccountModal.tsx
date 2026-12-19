"use client";

import { useState, useEffect } from "react";
import { createPortal } from "react-dom";
import {
  X,
  UserPlus,
  Edit3,
  CheckCircle2,
  User,
  Lock,
  KeyRound,
  GraduationCap,
  ShieldAlert,
  Loader2,
  Eye,
  EyeOff,
} from "lucide-react";
import { useSession } from "next-auth/react";
import { authFetch } from "@/lib/authFetch";
import { LinkedStudent, ParentApiKeyItem, MONITOR_EVENTS } from "./types";

interface StudentAccountModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (student: LinkedStudent) => void;
  student?: LinkedStudent | null; // Nếu có -> Chế độ Sửa; null/undefined -> Tạo mới
}

const GRADES = [4, 5, 6, 7, 8, 9];

function extractErrorMessage(errData: any, fallback: string): string {
  const detail = errData?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail[0]?.msg || fallback;
  }
  if (detail && typeof detail === "object" && detail.message) {
    return detail.message;
  }
  if (errData?.message) return errData.message;
  return fallback;
}

export default function StudentAccountModal({
  isOpen,
  onClose,
  onSuccess,
  student = null,
}: StudentAccountModalProps) {
  const isEditMode = Boolean(student);
  const { data: session } = useSession();
  const [mounted, setMounted] = useState(false);

  const [nickname, setNickname] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [grade, setGrade] = useState<number>(6);
  const [assignedKeyId, setAssignedKeyId] = useState<string>("");
  const [isActive, setIsActive] = useState<boolean>(true);

  const [apiKeys, setApiKeys] = useState<ParentApiKeyItem[]>([]);
  const [isLoadingKeys, setIsLoadingKeys] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [successStudent, setSuccessStudent] = useState<LinkedStudent | null>(null);

  useEffect(() => {
    setMounted(true);
  }, []);

  // Load form state & parent API keys khi mở modal
  useEffect(() => {
    if (!isOpen) return;

    setErrorMsg("");
    setSuccessStudent(null);
    setShowPassword(false);

    if (student) {
      setNickname(student.nickname || "");
      setUsername(student.username || "");
      setPassword("");
      setGrade(student.grade && student.grade >= 4 && student.grade <= 9 ? student.grade : 6);
      setAssignedKeyId(student.assigned_api_key_id || "");
      setIsActive(student.is_active !== false);
    } else {
      setNickname("");
      setUsername("");
      setPassword("");
      setGrade(6);
      setAssignedKeyId("");
      setIsActive(true);
    }

    const fetchKeys = async () => {
      if (!session?.access_token) return;
      setIsLoadingKeys(true);
      try {
        const backendUrl =
          process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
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
          setApiKeys(items);
        }
      } catch (err) {
        console.warn("[StudentAccountModal] Không tải được danh sách API Key:", err);
      } finally {
        setIsLoadingKeys(false);
      }
    };

    fetchKeys();
  }, [isOpen, student, session?.access_token]);

  useEffect(() => {
    if (!isOpen) return;
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isSubmitting) onClose();
    };
    window.addEventListener("keydown", handleEsc);
    return () => window.removeEventListener("keydown", handleEsc);
  }, [isOpen, isSubmitting, onClose]);

  if (!isOpen || !mounted) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg("");

    if (!isEditMode) {
      const cleanUsername = username.trim();
      if (!cleanUsername) {
        setErrorMsg("Vui lòng nhập Tên đăng nhập cho con.");
        return;
      }
      if (!/^[a-zA-Z0-9_]{3,20}$/.test(cleanUsername)) {
        setErrorMsg(
          "Tên đăng nhập phải từ 3–20 ký tự, chỉ gồm chữ cái (a-z), số (0-9) và dấu gạch dưới (_)."
        );
        return;
      }
      if (!password || password.length < 6) {
        setErrorMsg("Mật khẩu phải có ít nhất 6 ký tự.");
        return;
      }
    }

    if (grade < 4 || grade > 9) {
      setErrorMsg("Vui lòng chọn khối lớp từ Lớp 4 đến Lớp 9.");
      return;
    }

    setIsSubmitting(true);
    try {
      const backendUrl =
        process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";

      const url = isEditMode
        ? `${backendUrl}/family/students/${student!.student_id}`
        : `${backendUrl}/family/students`;

      const payload = isEditMode
        ? {
            nickname: nickname.trim() || null,
            grade,
            assigned_api_key_id: assignedKeyId || null,
            is_active: isActive,
          }
        : {
            nickname: nickname.trim() || null,
            username: username.trim().toLowerCase(),
            password,
            grade,
            assigned_api_key_id: assignedKeyId || null,
          };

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
          extractErrorMessage(
            errData,
            isEditMode
              ? "Không thể cập nhật thông tin tài khoản con."
              : "Không thể tạo tài khoản cho con."
          )
        );
      }

      const savedStudent: LinkedStudent = await res.json();
      setSuccessStudent(savedStudent);
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.KEYS_UPDATED));
      }

      setTimeout(() => {
        onSuccess(savedStudent);
        onClose();
      }, 900);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Đã xảy ra lỗi hệ thống."
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const getStatusLabel = (status: string) => {
    if (status === "ACTIVE") return "Hoạt động";
    if (status === "QUOTA_EXCEEDED") return "Hết lượt";
    if (status === "INVALID") return "Lỗi Key";
    return status;
  };

  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4 backdrop-blur-xs overflow-y-auto"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isSubmitting) onClose();
      }}
    >
      <div className="bg-white rounded-3xl shadow-2xl p-6 sm:p-7 w-full max-w-md animate-in zoom-in-95 duration-200 border border-[#F1CCA6] relative my-auto text-stone-900">
        <button
          type="button"
          onClick={onClose}
          disabled={isSubmitting}
          className="absolute top-4 right-4 p-1.5 text-[#C1762A] hover:bg-[#F7ECE1] rounded-full transition-colors cursor-pointer disabled:opacity-50"
          aria-label="Đóng hộp thoại"
        >
          <X size={18} />
        </button>

        {successStudent ? (
          <div className="flex flex-col items-center text-center py-6 gap-3 animate-in fade-in duration-300">
            <div className="w-16 h-16 bg-emerald-100 rounded-full flex items-center justify-center">
              <CheckCircle2 size={36} className="text-emerald-600" />
            </div>
            <h3 className="text-xl font-extrabold text-[#8C4905]">
              {isEditMode
                ? "Cập nhật thành công!"
                : "Tạo tài khoản con thành công!"}
            </h3>
            <p className="text-sm text-[#7A3E04]">
              Tài khoản{" "}
              <strong className="text-[#8C4905]">
                {successStudent.nickname || successStudent.username}
              </strong>{" "}
              (Lớp {successStudent.grade}) đã sẵn sàng.
            </p>
          </div>
        ) : (
          <>
            <div className="flex items-center gap-3 mb-2">
              <div className="w-10 h-10 bg-[#F7ECE1] rounded-xl flex items-center justify-center text-[#C1762A] shrink-0">
                {isEditMode ? <Edit3 size={20} /> : <UserPlus size={20} />}
              </div>
              <div>
                <h3 className="text-lg sm:text-xl font-extrabold text-[#8C4905]">
                  {isEditMode
                    ? "Chỉnh sửa tài khoản con"
                    : "Tạo tài khoản học tập cho con"}
                </h3>
                <p className="text-xs text-[#C1762A] font-medium">
                  {isEditMode
                    ? `Tài khoản: @${student?.username || student?.email || "student"}`
                    : "Con dùng Tên đăng nhập và Mật khẩu này để vào học"}
                </p>
              </div>
            </div>

            <form onSubmit={handleSubmit} className="space-y-4 mt-5">
              {/* Biệt danh */}
              <div>
                <label className="block text-xs font-bold text-[#8C4905] mb-1.5">
                  Biệt danh của con
                </label>
                <input
                  type="text"
                  value={nickname}
                  onChange={(e) => setNickname(e.target.value)}
                  placeholder="VD: Bé Bông, Minh Anh..."
                  disabled={isSubmitting}
                  maxLength={100}
                  className="w-full px-3.5 py-2.5 rounded-xl bg-[#F7ECE1]/60 border border-[#F1CCA6] text-sm text-stone-900 focus:outline-none focus:border-[#C1762A] focus:ring-2 focus:ring-[#C1762A]/20"
                />
              </div>

              {/* Tên đăng nhập (chỉ nhập khi tạo mới) */}
              {!isEditMode && (
                <div>
                  <label className="block text-xs font-bold text-[#8C4905] mb-1.5">
                    Tên đăng nhập của con <span className="text-red-500">*</span>
                  </label>
                  <div className="relative">
                    <User
                      size={15}
                      className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[#C1762A]"
                    />
                    <input
                      type="text"
                      value={username}
                      onChange={(e) => {
                        setUsername(e.target.value);
                        if (errorMsg) setErrorMsg("");
                      }}
                      placeholder="VD: minhanh_2014 (3-20 ký tự, a-z, 0-9, _)"
                      disabled={isSubmitting}
                      className="w-full pl-9 pr-3.5 py-2.5 rounded-xl bg-[#F7ECE1]/60 border border-[#F1CCA6] text-sm text-stone-900 focus:outline-none focus:border-[#C1762A] focus:ring-2 focus:ring-[#C1762A]/20"
                    />
                  </div>
                </div>
              )}

              {/* Mật khẩu (chỉ nhập khi tạo mới) */}
              {!isEditMode && (
                <div>
                  <label className="block text-xs font-bold text-[#8C4905] mb-1.5">
                    Mật khẩu đăng nhập <span className="text-red-500">*</span>
                  </label>
                  <div className="relative">
                    <Lock
                      size={15}
                      className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[#C1762A]"
                    />
                    <input
                      type={showPassword ? "text" : "password"}
                      value={password}
                      onChange={(e) => {
                        setPassword(e.target.value);
                        if (errorMsg) setErrorMsg("");
                      }}
                      placeholder="Tối thiểu 6 ký tự..."
                      disabled={isSubmitting}
                      autoComplete="new-password"
                      className="w-full pl-9 pr-10 py-2.5 rounded-xl bg-[#F7ECE1]/60 border border-[#F1CCA6] text-sm text-stone-900 focus:outline-none focus:border-[#C1762A] focus:ring-2 focus:ring-[#C1762A]/20"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword(!showPassword)}
                      className="absolute right-3 top-1/2 -translate-y-1/2 text-stone-400 hover:text-[#8C4905] cursor-pointer"
                    >
                      {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>
              )}

              {/* Khối lớp 4-9 */}
              <div>
                <label className="block text-xs font-bold text-[#8C4905] mb-1.5 flex items-center gap-1.5">
                  <GraduationCap size={14} className="text-[#C1762A]" />
                  Khối lớp hiện tại (Lớp 4 – 9)
                </label>
                <div className="grid grid-cols-6 gap-1.5">
                  {GRADES.map((g) => (
                    <button
                      key={g}
                      type="button"
                      onClick={() => setGrade(g)}
                      disabled={isSubmitting}
                      className={`py-2 rounded-xl text-xs font-extrabold border transition-all cursor-pointer ${
                        grade === g
                          ? "bg-[#C1762A] text-white border-[#C1762A] shadow-xs"
                          : "bg-[#F7ECE1]/50 text-[#8C4905] border-[#F1CCA6] hover:bg-[#F7ECE1]"
                      }`}
                    >
                      Lớp {g}
                    </button>
                  ))}
                </div>
              </div>

              {/* Chọn API Key gán riêng cho con */}
              <div>
                <label className="block text-xs font-bold text-[#8C4905] mb-1.5 flex items-center gap-1.5">
                  <KeyRound size={14} className="text-[#C1762A]" />
                  Chìa khóa AI (Google API Key)
                </label>
                <select
                  value={assignedKeyId}
                  onChange={(e) => setAssignedKeyId(e.target.value)}
                  disabled={isSubmitting || isLoadingKeys}
                  className="w-full px-3.5 py-2.5 rounded-xl bg-[#F7ECE1]/60 border border-[#F1CCA6] text-xs sm:text-sm font-medium text-stone-900 focus:outline-none focus:border-[#C1762A] cursor-pointer"
                >
                  <option value="">
                    -- Dùng Key mặc định của gia đình (tự động chuyển dự phòng) --
                  </option>
                  {apiKeys.map((k) => (
                    <option key={k.id} value={k.id}>
                      {k.label} ({k.key_masked}) • {getStatusLabel(k.status)}
                      {k.is_default ? " [Mặc định]" : ""}
                    </option>
                  ))}
                </select>
                {apiKeys.length === 0 && !isLoadingKeys && (
                  <p className="mt-1 text-[11px] text-[#C1762A]">
                    Gia đình chưa có API Key nào — bố/mẹ nhớ thêm Key ở mục Chìa khóa AI để con có thể chat nhé!
                  </p>
                )}
              </div>

              {/* Công tắc Khóa / Mở tài khoản (chỉ ở chế độ Chỉnh sửa) */}
              {isEditMode && (
                <div
                  className={`p-3.5 rounded-2xl border flex items-center justify-between gap-3 ${
                    isActive
                      ? "bg-[#F7ECE1]/50 border-[#F1CCA6]"
                      : "bg-red-50 border-red-200"
                  }`}
                >
                  <div className="flex items-start gap-2.5">
                    <ShieldAlert
                      size={18}
                      className={`shrink-0 mt-0.5 ${
                        isActive ? "text-[#C1762A]" : "text-red-600"
                      }`}
                    />
                    <div>
                      <p className="text-xs font-extrabold text-[#8C4905]">
                        {isActive
                          ? "Tài khoản đang hoạt động"
                          : "Đang tạm khóa tài khoản con"}
                      </p>
                      <p className="text-[11px] text-[#7A3E04] leading-snug mt-0.5">
                        {isActive
                          ? "Gạt công tắc nếu muốn tạm ngưng quyền đăng nhập & chat của con."
                          : "Con sẽ không thể đăng nhập hoặc chat cho đến khi được mở lại."}
                      </p>
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={!isActive}
                    onClick={() => setIsActive(!isActive)}
                    disabled={isSubmitting}
                    className={`w-12 h-6 rounded-full transition-colors relative shrink-0 cursor-pointer ${
                      !isActive ? "bg-red-600" : "bg-emerald-500"
                    }`}
                    title={isActive ? "Tạm khóa tài khoản" : "Mở khóa tài khoản"}
                  >
                    <span
                      className={`block w-4 h-4 rounded-full bg-white transition-transform ${
                        !isActive ? "translate-x-7" : "translate-x-1"
                      }`}
                    />
                  </button>
                </div>
              )}

              {errorMsg && (
                <div className="p-3 rounded-xl bg-red-50 border border-red-200 text-xs font-bold text-[#EF4444]">
                  {errorMsg}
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
                      <span>Đang lưu...</span>
                    </>
                  ) : isEditMode ? (
                    "Lưu thay đổi"
                  ) : (
                    "Tạo tài khoản"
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
