"use client";

import React, { useState, useEffect } from "react";
import { signIn, getSession } from "next-auth/react";
import { useRouter } from "next/navigation";
import { Lock, Mail, User, Info } from "lucide-react";
import { migrateLocalStorageBadgesToDB } from "@/lib/badgeStorage";
import ForgotPasswordModal from "@/components/ForgotPasswordModal";
import OtpModal from "@/components/OtpModal";

interface AuthFormProps {
  onClose?: () => void;
  initialFormError?: string;
}

function extractApiErrorMessage(errData: any, fallback: string): string {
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

export default function AuthForm({ onClose, initialFormError }: AuthFormProps = {}) {
  const router = useRouter();
  const [isLoginMode, setIsLoginMode] = useState(true);
  const [identifier, setIdentifier] = useState(""); // Đăng nhập: Tên tài khoản hoặc Email
  const [username, setUsername] = useState(""); // Đăng ký Phụ huynh: Tên tài khoản
  const [email, setEmail] = useState(""); // Đăng ký Phụ huynh: Email nhận OTP
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [isRedirecting, setIsRedirecting] = useState(false);
  const [lockoutCountdown, setLockoutCountdown] = useState<number>(0);
  const [isForgotPasswordOpen, setIsForgotPasswordOpen] = useState(false);
  const [isOtpModalOpen, setIsOtpModalOpen] = useState(false);
  const [isAccountLockedError, setIsAccountLockedError] = useState(
    Boolean(initialFormError)
  );

  const [errors, setErrors] = useState<{
    identifier?: string;
    username?: string;
    email?: string;
    password?: string;
    confirmPassword?: string;
    form?: string;
  }>(() => (initialFormError ? { form: initialFormError } : {}));

  // Phục hồi countdown khóa tạm Anti-Brute-Force theo username
  useEffect(() => {
    if (!isLoginMode) return;
    const cleanId = identifier.trim().toLowerCase();
    if (!cleanId) {
      setLockoutCountdown(0);
      return;
    }
    if (typeof window !== "undefined") {
      const stored = localStorage.getItem(`sk_auth_lockout_${cleanId}`);
      if (stored) {
        const remaining = Math.ceil((parseInt(stored, 10) - Date.now()) / 1000);
        if (remaining > 0) {
          setLockoutCountdown(remaining);
        } else {
          localStorage.removeItem(`sk_auth_lockout_${cleanId}`);
          setLockoutCountdown(0);
        }
      } else {
        setLockoutCountdown(0);
      }
    }
  }, [identifier, isLoginMode]);

  useEffect(() => {
    if (lockoutCountdown <= 0) return;
    const cleanId = identifier.trim().toLowerCase();
    const timer = setInterval(() => {
      if (typeof window !== "undefined" && cleanId) {
        const stored = localStorage.getItem(`sk_auth_lockout_${cleanId}`);
        if (stored) {
          const remaining = Math.ceil((parseInt(stored, 10) - Date.now()) / 1000);
          if (remaining <= 0) {
            localStorage.removeItem(`sk_auth_lockout_${cleanId}`);
            setLockoutCountdown(0);
            setErrors({});
            clearInterval(timer);
            return;
          }
          setLockoutCountdown(remaining);
          return;
        }
      }
      setLockoutCountdown((prev) => {
        if (prev <= 1) {
          clearInterval(timer);
          setErrors({});
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [lockoutCountdown, identifier]);

  const toggleMode = () => {
    setIsLoginMode((prev) => !prev);
    setErrors({});
    setIsAccountLockedError(false);
    setLockoutCountdown(0);
    setIdentifier("");
    setUsername("");
    setEmail("");
    setPassword("");
    setConfirmPassword("");
  };

  const validateForm = () => {
    let hasError = false;
    const newErrors: typeof errors = {};

    if (isLoginMode) {
      const trimmedIdentifier = identifier.trim();
      if (!trimmedIdentifier) {
        newErrors.identifier = "Tên tài khoản hoặc Email không được bỏ trống";
        hasError = true;
      }

      if (!password) {
        newErrors.password = "Mật khẩu không được bỏ trống";
        hasError = true;
      }
    } else {
      const trimmedUsername = username.trim();
      if (!trimmedUsername) {
        newErrors.username = "Tên tài khoản không được bỏ trống";
        hasError = true;
      } else if (!/^[a-zA-Z0-9_]{3,20}$/.test(trimmedUsername)) {
        newErrors.username =
          "Tên tài khoản phải từ 3-20 ký tự, chỉ gồm chữ, số và dấu gạch dưới";
        hasError = true;
      }

      const trimmedEmail = email.trim();
      if (!trimmedEmail) {
        newErrors.email = "Email Phụ huynh không được bỏ trống";
        hasError = true;
      } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
        newErrors.email = "Địa chỉ email không đúng định dạng";
        hasError = true;
      }

      if (!password) {
        newErrors.password = "Mật khẩu không được bỏ trống";
        hasError = true;
      } else if (password.length < 6) {
        newErrors.password = "Mật khẩu phải có ít nhất 6 ký tự";
        hasError = true;
      }

      if (!confirmPassword) {
        newErrors.confirmPassword = "Vui lòng xác nhận lại mật khẩu";
        hasError = true;
      } else if (password !== confirmPassword) {
        newErrors.confirmPassword = "Mật khẩu xác nhận không khớp";
        hasError = true;
      }
    }

    if (hasError) {
      setErrors(newErrors);
    }

    return !hasError;
  };

  const backendUrl =
    process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrors({});
    setIsAccountLockedError(false);

    if (!validateForm()) {
      return;
    }

    setIsLoading(true);

    try {
      if (isLoginMode) {
        const result = await signIn("credentials", {
          redirect: false,
          email: identifier.trim(),
          password,
        });

        if (result?.error) {
          let parsed: any = null;
          try {
            parsed = JSON.parse(result.error);
          } catch {
            parsed = { message: result.error };
          }

          // Tài khoản học sinh bị Phụ huynh tạm khóa (403 ACCOUNT_LOCKED)
          if (
            parsed?.error_code === "ACCOUNT_LOCKED" ||
            parsed?.status === 403
          ) {
            setIsAccountLockedError(true);
            setErrors({
              form:
                parsed?.message ||
                "Tài khoản học tập của con đang được bố/mẹ tạm khóa. Con hãy nhờ bố/mẹ mở lại trong Bảng điều khiển nhé!",
            });
            setIsLoading(false);
            return;
          }

          // Brute-Force & Rate Limiting (429)
          if (
            parsed?.status === 429 ||
            parsed?.error === "rate_limit_exceeded" ||
            parsed?.reason === "AUTH_BRUTE_FORCE" ||
            parsed?.reason === "IP_LOCKOUT"
          ) {
            const retrySeconds =
              parsed.retry_after_seconds || parsed.retry_after || 900;
            const expireAt = Date.now() + retrySeconds * 1000;
            if (typeof window !== "undefined") {
              const cleanId = identifier.trim().toLowerCase();
              if (cleanId) {
                localStorage.setItem(
                  `sk_auth_lockout_${cleanId}`,
                  expireAt.toString()
                );
              }
            }
            setLockoutCountdown(retrySeconds);
            setErrors({
              form:
                parsed.message ||
                "Tài khoản của bạn tạm thời bị khóa do nhập sai mật khẩu 5 lần liên tiếp.",
            });
            setIsLoading(false);
            return;
          }

          if (parsed?.remaining_attempts !== undefined) {
            setErrors({
              form:
                parsed.message ||
                `Tên tài khoản hoặc mật khẩu không chính xác. Bạn còn ${parsed.remaining_attempts} lần thử trước khi bị tạm khóa.`,
            });
            setIsLoading(false);
            return;
          }

          throw new Error(
            parsed?.message || "Tên tài khoản hoặc mật khẩu không chính xác"
          );
        }

        if (typeof window !== "undefined") {
          const cleanId = identifier.trim().toLowerCase();
          if (cleanId) {
            localStorage.removeItem(`sk_auth_lockout_${cleanId}`);
          }
        }

        setIsRedirecting(true);

        const currentSession = await getSession();
        const userRole = (currentSession?.user as any)?.role;

        const loggedUserId =
          (currentSession?.user as any)?.id ||
          (currentSession?.user as any)?.email;
        if (loggedUserId && userRole === "STUDENT") {
          migrateLocalStorageBadgesToDB(loggedUserId).catch((err) => {
            console.warn("[AuthForm] Lỗi migrate badge sau đăng nhập:", err);
          });
        }

        let targetUrl = "/dashboard/chat";
        if (userRole === "ADMIN") {
          targetUrl = "/admin";
        } else if (userRole === "MONITOR") {
          targetUrl = "/dashboard/monitor";
        } else if (userRole === "PENDING") {
          targetUrl = "/onboarding";
        }

        router.replace(targetUrl);

        setTimeout(() => {
          if (onClose) onClose();
        }, 2500);
      } else {
        // Đăng ký Phụ huynh: Bước 1 -> Kiểm tra trùng username/email & gửi mã OTP 6 chữ số tới Email
        const cleanEmail = email.trim().toLowerCase();
        const cleanUsername = username.trim().toLowerCase();
        const otpRes = await fetch(`${backendUrl}/auth/register/request-otp`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: cleanEmail, username: cleanUsername }),
        });

        if (!otpRes.ok) {
          const errData = await otpRes.json().catch(() => ({}));
          const detailMsg = extractApiErrorMessage(
            errData,
            "Không thể gửi mã OTP tới email này."
          );
          const detailLower = detailMsg.toLowerCase();
          if (detailLower.includes("tên tài khoản")) {
            setErrors({ username: detailMsg });
          } else if (
            detailLower.includes("email") ||
            detailLower.includes("google")
          ) {
            setErrors({ email: detailMsg });
          } else {
            setErrors({ form: detailMsg });
          }
          setIsLoading(false);
          return;
        }

        setIsLoading(false);
        setIsOtpModalOpen(true);
      }
    } catch (err) {
      setErrors({
        form: err instanceof Error ? err.message : "Đã xảy ra lỗi không xác định",
      });
      setIsLoading(false);
    }
  };

  // Xác thực OTP & hoàn tất đăng ký Phụ huynh (POST /register)
  const handleVerifyRegisterOtp = async (
    otpCode: string
  ): Promise<{ success: boolean; error?: string }> => {
    try {
      const cleanEmail = email.trim().toLowerCase();
      const cleanUsername = username.trim();

      const res = await fetch(`${backendUrl}/register`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: cleanUsername,
          email: cleanEmail,
          password,
          otp_code: otpCode.trim(),
        }),
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        const detail = extractApiErrorMessage(
          errData,
          "Mã xác thực không chính xác hoặc thông tin đăng ký chưa hợp lệ."
        );
        if (detail.toLowerCase().includes("tên tài khoản")) {
          setIsOtpModalOpen(false);
          setErrors({ username: detail });
        }
        return { success: false, error: detail };
      }

      // Đăng ký thành công -> tự động đăng nhập vào phiên Phụ huynh
      const signInResult = await signIn("credentials", {
        redirect: false,
        email: cleanUsername,
        password,
      });

      setIsOtpModalOpen(false);

      if (signInResult?.error) {
        setIsLoginMode(true);
        setIdentifier(cleanUsername);
        setPassword("");
        setConfirmPassword("");
        setErrors({
          form: "✅ Đăng ký tài khoản Phụ huynh thành công! Vui lòng đăng nhập để tiếp tục.",
        });
        return { success: true };
      }

      setIsRedirecting(true);
      router.replace("/dashboard/monitor");

      setTimeout(() => {
        if (onClose) onClose();
      }, 2500);

      return { success: true };
    } catch (err: any) {
      return {
        success: false,
        error: err?.message || "Lỗi kết nối khi hoàn tất đăng ký.",
      };
    }
  };

  // Gửi lại OTP đăng ký Phụ huynh
  const handleResendRegisterOtp = async (): Promise<{
    success: boolean;
    error?: string;
    rateLimitSeconds?: number;
  }> => {
    try {
      const cleanEmail = email.trim().toLowerCase();
      const cleanUsername = username.trim().toLowerCase();
      const res = await fetch(`${backendUrl}/auth/register/request-otp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: cleanEmail, username: cleanUsername }),
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        return {
          success: false,
          error: extractApiErrorMessage(errData, "Không thể gửi lại mã OTP."),
        };
      }

      const data = await res.json().catch(() => ({}));
      return {
        success: true,
        rateLimitSeconds: data.rate_limit_seconds || 60,
      };
    } catch (err: any) {
      return {
        success: false,
        error: err?.message || "Lỗi kết nối khi gửi lại mã OTP.",
      };
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 transition-all overflow-y-auto">
      <div className="relative w-full max-w-md bg-[#F1CCA6] rounded-3xl overflow-hidden p-7 sm:p-8 shadow-2xl transition-all my-auto">
        {onClose && !isRedirecting && (
          <button
            type="button"
            onClick={onClose}
            className="absolute top-4 right-4 p-2 text-[#8C4905] hover:text-[#8C4905] transition-colors cursor-pointer"
            aria-label="Đóng"
          >
            <svg className="w-6 h-6" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M6 18L18 6M6 6l12 12"
              />
            </svg>
          </button>
        )}

        {isRedirecting ? (
          <div className="py-10 flex flex-col items-center justify-center text-center animate-fade-in">
            <div className="w-20 h-20 rounded-full overflow-hidden flex items-center justify-center bg-[#F7ECE1] shadow-md border-2 border-[#C1762A]/40 mb-6 animate-pulse">
              <img
                src="/logo.png"
                alt="SocraticKid Logo"
                className="w-full h-full object-cover"
              />
            </div>
            <div className="flex items-center gap-2.5 mb-2 text-[#8C4905]">
              <svg
                className="w-5 h-5 animate-spin text-[#C1762A]"
                xmlns="http://www.w3.org/2000/svg"
                fill="none"
                viewBox="0 0 24 24"
              >
                <circle
                  className="opacity-25"
                  cx="12"
                  cy="12"
                  r="10"
                  stroke="currentColor"
                  strokeWidth="4"
                />
                <path
                  className="opacity-75"
                  fill="currentColor"
                  d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                />
              </svg>
              <h3 className="text-xl font-bold tracking-tight">
                {isLoginMode ? "Đăng nhập thành công!" : "Đăng ký thành công!"}
              </h3>
            </div>
            <p className="text-sm font-medium text-[#8C4905]/80">
              Đang chuẩn bị không gian học tập cho bạn...
            </p>
          </div>
        ) : (
          <>
            {/* Logo SocraticKid */}
            <div className="flex justify-center mb-4">
              <div className="w-18 h-18 rounded-full overflow-hidden flex items-center justify-center bg-[#F7ECE1] shadow-md border-2 border-[#C1762A]/30">
                <img
                  src="/logo.png"
                  alt="SocraticKid Logo"
                  className="w-full h-full object-cover"
                />
              </div>
            </div>

            {/* Title */}
            <h2 className="text-2xl sm:text-3xl font-extrabold text-center text-[#8C4905] mb-2 tracking-tight">
              {isLoginMode ? "Đăng nhập SocraticKid" : "Đăng ký tài khoản Phụ huynh"}
            </h2>

            {/* Hướng dẫn phân biệt vai trò rõ ràng */}
            {isLoginMode ? (
              <div className="mb-5 px-3.5 py-2.5 rounded-xl bg-[#F7ECE1]/80 border border-[#C1762A]/20 flex items-start gap-2 text-xs text-[#8C4905]">
                <Info className="w-4 h-4 text-[#C1762A] shrink-0 mt-0.5" />
                <p className="font-medium leading-relaxed">
                  Phụ huynh đăng nhập bằng <strong>Email/Tên tài khoản</strong> • Học sinh đăng nhập bằng <strong>Tài khoản do Bố/Mẹ cấp</strong>
                </p>
              </div>
            ) : (
              <p className="text-xs text-center text-[#8C4905]/85 font-medium mb-5 leading-relaxed">
                Phụ huynh đăng ký để quản lý tài khoản học tập và Chìa khóa AI cho con.
              </p>
            )}

            <form onSubmit={handleSubmit} className="space-y-3.5" noValidate>
              {isLoginMode ? (
                /* Đăng nhập: Email hoặc Tên tài khoản */
                <div>
                  <label className="block text-[#8C4905] text-sm font-bold mb-1">
                    Email hoặc Tên tài khoản
                  </label>
                  <div className="relative">
                    <User className="w-4 h-4 text-[#C1762A] absolute left-3.5 top-1/2 -translate-y-1/2" />
                    <input
                      type="text"
                      value={identifier}
                      onChange={(e) => {
                        setIdentifier(e.target.value);
                        if (errors.identifier)
                          setErrors((prev) => ({ ...prev, identifier: undefined }));
                      }}
                      placeholder="Nhập email phụ huynh hoặc tài khoản của con..."
                      className={`w-full pl-10 pr-4 py-3 rounded-xl bg-[#F7ECE1] text-stone-900 focus:outline-none focus:ring-2 text-sm ${errors.identifier
                        ? "border-2 border-[#EF4444] focus:ring-[#EF4444]"
                        : "focus:ring-[#F7AD62] border-transparent"
                        }`}
                      disabled={isLoading || lockoutCountdown > 0}
                    />
                  </div>
                  {errors.identifier && (
                    <p className="mt-1 text-xs text-[#EF4444] font-bold">
                      {errors.identifier}
                    </p>
                  )}
                </div>
              ) : (
                /* Đăng ký Phụ huynh: Tên tài khoản + Email */
                <>
                  <div>
                    <label className="block text-[#8C4905] text-sm font-bold mb-1">
                      Tên tài khoản Phụ huynh
                    </label>
                    <div className="relative">
                      <User className="w-4 h-4 text-[#C1762A] absolute left-3.5 top-1/2 -translate-y-1/2" />
                      <input
                        type="text"
                        value={username}
                        onChange={(e) => {
                          setUsername(e.target.value);
                          if (errors.username)
                            setErrors((prev) => ({ ...prev, username: undefined }));
                        }}
                        placeholder="VD: phuhuynh_minh (3-20 ký tự, chữ, số, _)"
                        className={`w-full pl-10 pr-4 py-2.5 rounded-xl bg-[#F7ECE1] text-stone-900 focus:outline-none focus:ring-2 text-sm ${errors.username
                          ? "border-2 border-[#EF4444] focus:ring-[#EF4444]"
                          : "focus:ring-[#F7AD62] border-transparent"
                          }`}
                        disabled={isLoading}
                      />
                    </div>
                    {errors.username && (
                      <p className="mt-1 text-xs text-[#EF4444] font-bold">
                        {errors.username}
                      </p>
                    )}
                  </div>

                  <div>
                    <label className="block text-[#8C4905] text-sm font-bold mb-1">
                      Email Phụ huynh (nhận mã OTP & cảnh báo)
                    </label>
                    <div className="relative">
                      <Mail className="w-4 h-4 text-[#C1762A] absolute left-3.5 top-1/2 -translate-y-1/2" />
                      <input
                        type="email"
                        value={email}
                        onChange={(e) => {
                          setEmail(e.target.value);
                          if (errors.email)
                            setErrors((prev) => ({ ...prev, email: undefined }));
                        }}
                        placeholder="vidu: phuhuynh@gmail.com"
                        className={`w-full pl-10 pr-4 py-2.5 rounded-xl bg-[#F7ECE1] text-stone-900 focus:outline-none focus:ring-2 text-sm ${errors.email
                          ? "border-2 border-[#EF4444] focus:ring-[#EF4444]"
                          : "focus:ring-[#F7AD62] border-transparent"
                          }`}
                        disabled={isLoading}
                      />
                    </div>
                    {errors.email && (
                      <p className="mt-1 text-xs text-[#EF4444] font-bold">
                        {errors.email}
                      </p>
                    )}
                  </div>
                </>
              )}

              {/* Mật khẩu */}
              <div>
                <label className="block text-[#8C4905] text-sm font-bold mb-1">
                  Mật khẩu
                </label>
                <div className="relative">
                  <Lock className="w-4 h-4 text-[#C1762A] absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="password"
                    value={password}
                    onChange={(e) => {
                      setPassword(e.target.value);
                      if (errors.password)
                        setErrors((prev) => ({ ...prev, password: undefined }));
                    }}
                    placeholder="Nhập mật khẩu..."
                    className={`w-full pl-10 pr-4 py-2.5 rounded-xl bg-[#F7ECE1] text-stone-900 focus:outline-none focus:ring-2 text-sm ${errors.password
                      ? "border-2 border-[#EF4444] focus:ring-[#EF4444]"
                      : "focus:ring-[#F7AD62] border-transparent"
                      }`}
                    disabled={isLoading || lockoutCountdown > 0}
                  />
                </div>
                {errors.password && (
                  <p className="mt-1 text-xs text-[#EF4444] font-bold">
                    {errors.password}
                  </p>
                )}
              </div>

              {/* Xác nhận mật khẩu (Chỉ khi Đăng ký Phụ huynh) */}
              {!isLoginMode && (
                <div>
                  <label className="block text-[#8C4905] text-sm font-bold mb-1">
                    Xác nhận mật khẩu
                  </label>
                  <div className="relative">
                    <Lock className="w-4 h-4 text-[#C1762A] absolute left-3.5 top-1/2 -translate-y-1/2" />
                    <input
                      type="password"
                      value={confirmPassword}
                      onChange={(e) => {
                        setConfirmPassword(e.target.value);
                        if (errors.confirmPassword)
                          setErrors((prev) => ({
                            ...prev,
                            confirmPassword: undefined,
                          }));
                      }}
                      placeholder="Nhập lại mật khẩu..."
                      className={`w-full pl-10 pr-4 py-2.5 rounded-xl bg-[#F7ECE1] text-stone-900 focus:outline-none focus:ring-2 text-sm ${errors.confirmPassword
                        ? "border-2 border-[#EF4444] focus:ring-[#EF4444]"
                        : "focus:ring-[#F7AD62] border-transparent"
                        }`}
                      disabled={isLoading}
                    />
                  </div>
                  {errors.confirmPassword && (
                    <p className="mt-1 text-xs text-[#EF4444] font-bold">
                      {errors.confirmPassword}
                    </p>
                  )}
                </div>
              )}

              {/* Login Options */}
              {isLoginMode && (
                <div className="flex items-center justify-between mt-1 px-1">
                  <label className="flex items-center text-xs font-bold text-[#8C4905] cursor-pointer">
                    <input
                      type="checkbox"
                      className="mr-2 rounded text-[#8C4905] focus:ring-[#F7AD62] cursor-pointer"
                      disabled={isLoading || lockoutCountdown > 0}
                    />
                    Nhớ tôi
                  </label>
                  <button
                    type="button"
                    onClick={() => setIsForgotPasswordOpen(true)}
                    disabled={isLoading || lockoutCountdown > 0}
                    className="text-xs font-bold text-[#8C4905] hover:text-[#C1762A] hover:underline transition-colors cursor-pointer focus:outline-none disabled:opacity-50"
                  >
                    Quên mật khẩu?
                  </button>
                </div>
              )}

              {/* Thông báo khóa tạm Brute-Force hoặc Tài khoản Con bị khóa */}
              {lockoutCountdown > 0 ? (
                <div className="mt-3 p-3.5 rounded-xl bg-red-100/90 border border-red-300 text-left">
                  <div className="flex items-start gap-2.5">
                    <span className="text-xl select-none">🔒</span>
                    <div>
                      <p className="text-xs font-bold text-red-800">
                        Tài khoản tạm thời bị khóa do nhập sai mật khẩu 5 lần liên tiếp.
                      </p>
                      <p className="text-xs text-red-700 mt-1 font-medium">
                        Vui lòng thử lại sau:{" "}
                        <span className="font-bold text-red-950 font-mono">
                          {Math.floor(lockoutCountdown / 60)} phút{" "}
                          {String(lockoutCountdown % 60).padStart(2, "0")} giây
                        </span>
                      </p>
                    </div>
                  </div>
                </div>
              ) : errors.form ? (
                isAccountLockedError ? (
                  <div className="mt-2 p-3.5 rounded-xl bg-amber-50 border border-amber-300 text-left">
                    <div className="flex items-start gap-2.5">
                      <span className="text-lg select-none">🦉🔒</span>
                      <div>
                        <p className="text-xs font-extrabold text-[#8C4905]">
                          Tài khoản học tập đang được tạm khóa
                        </p>
                        <p className="text-xs text-[#8C4905]/90 mt-0.5 leading-relaxed font-medium">
                          {errors.form}
                        </p>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="mt-2 text-center p-2.5 rounded-lg bg-red-50/90 border border-red-200">
                    <p
                      className={`text-xs font-bold ${errors.form.startsWith("✅")
                        ? "text-[#8C4905]"
                        : "text-[#EF4444]"
                        }`}
                    >
                      {errors.form}
                    </p>
                  </div>
                )
              ) : null}

              {/* Submit Button */}
              <button
                type="submit"
                disabled={isLoading || lockoutCountdown > 0}
                className="w-full mt-3 bg-[#C1762A] hover:bg-[#8C4905] text-white font-semibold py-3.5 rounded-xl active:scale-[0.98] transition-all duration-150 ease-out flex items-center justify-center disabled:opacity-70 disabled:cursor-not-allowed shadow-xs focus-visible:outline-2 focus-visible:outline-[#C1762A] cursor-pointer text-sm sm:text-base"
              >
                {isLoading ? (
                  <svg
                    className="animate-spin -ml-1 mr-3 h-5 w-5 text-white"
                    xmlns="http://www.w3.org/2000/svg"
                    fill="none"
                    viewBox="0 0 24 24"
                  >
                    <circle
                      className="opacity-25"
                      cx="12"
                      cy="12"
                      r="10"
                      stroke="currentColor"
                      strokeWidth="4"
                    />
                    <path
                      className="opacity-75"
                      fill="currentColor"
                      d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                    />
                  </svg>
                ) : lockoutCountdown > 0 ? (
                  `Tạm khóa (${Math.floor(lockoutCountdown / 60)}:${String(
                    lockoutCountdown % 60
                  ).padStart(2, "0")})`
                ) : isLoginMode ? (
                  "Đăng Nhập"
                ) : (
                  "Đăng Ký"
                )}
              </button>
            </form>

            {/* Social Login (Google OAuth cho Phụ huynh) */}
            <div className="relative my-4">
              <div className="absolute inset-0 flex items-center">
                <div className="w-full border-t border-[#8C4905]/20" />
              </div>
              <div className="relative flex justify-center text-xs">
                <span className="bg-[#F1CCA6] px-3 font-semibold text-[#8C4905]">
                  Hoặc dành cho Phụ huynh
                </span>
              </div>
            </div>

            <button
              type="button"
              disabled={isLoading}
              onClick={() => signIn("google", { callbackUrl: "/onboarding" })}
              className="w-full flex items-center justify-center gap-3 py-3 bg-white text-[#1C1917] rounded-xl font-semibold text-sm shadow-xs hover:border-[#C1762A] transition-all duration-150 ease-out border border-[#F1CCA6] cursor-pointer hover:bg-[#F7ECE1]/60 active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-[#C1762A] disabled:opacity-70 disabled:cursor-not-allowed"
            >
              <img
                src="/google-logo.svg"
                alt="Google Login"
                className="w-5 h-5 object-contain"
              />
              <span>Tiếp tục với Google (Phụ huynh)</span>
            </button>

            <div className="mt-4 text-center">
              <p className="text-xs font-bold text-[#8C4905]">
                {isLoginMode
                  ? "Phụ huynh chưa có tài khoản? "
                  : "Đã có tài khoản? "}
                <button
                  type="button"
                  onClick={toggleMode}
                  disabled={isLoading}
                  className="text-[#C1762A] hover:text-[#8C4905] hover:underline focus:outline-none disabled:opacity-70 disabled:cursor-not-allowed ml-1 cursor-pointer"
                >
                  {isLoginMode ? "Đăng ký tài khoản Phụ huynh" : "Đăng nhập"}
                </button>
              </p>
            </div>
          </>
        )}
      </div>

      {/* Modal OTP 6 chữ số xác thực Email khi đăng ký Phụ huynh */}
      <OtpModal
        isOpen={isOtpModalOpen}
        email={email.trim().toLowerCase()}
        title="Xác thực OTP Đăng ký Phụ huynh"
        onClose={() => setIsOtpModalOpen(false)}
        onVerify={handleVerifyRegisterOtp}
        onResend={handleResendRegisterOtp}
        initialCountdown={60}
      />

      {/* Modal Khôi phục mật khẩu đa vai trò */}
      <ForgotPasswordModal
        isOpen={isForgotPasswordOpen}
        onClose={() => setIsForgotPasswordOpen(false)}
        onSwitchToLogin={() => {
          setIsForgotPasswordOpen(false);
          setIsLoginMode(true);
        }}
        initialRole={identifier.includes("@") ? "parent" : "student"}
      />
    </div>
  );
}
