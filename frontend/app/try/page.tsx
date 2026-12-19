/**
 * File: app/try/page.tsx
 * Mô tả: Trang "Dùng thử" - Chat demo dành cho khách chưa đăng nhập.
 * Không yêu cầu xác thực. Không lưu lịch sử.
 * Sprint 4 - US 4.3:
 *   - Task 89:  Tạo Guest ID lưu vào localStorage, kẹp X-Guest-ID vào mỗi API call.
 *   - Task 113: Hiển thị bảng thông báo hết lượt dùng thử (TrialExpiredModal).
 *   - Task 113: Nút "Đăng nhập" mở AuthForm modal giống trang chủ.
 */
"use client";

import { useState, useRef, useEffect } from "react";
import Link from "next/link";
import { Send, Bot, User, ArrowLeft } from "lucide-react";
import Lottie from "lottie-react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import AuthForm from "@/components/AuthForm";
import { ByokErrorModal, ByokErrorState } from "@/components/chat/ByokErrorModal";
import { getOrCreateGuestId, getGuestHeaders } from "@/lib/guestId";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";
import { preprocessLaTeX } from "@/lib/latex";
import { UserMessageText } from "@/components/chat/UserMessageText";

const SUGGESTIONS = [
  "Phân số là gì?",
  "Giải thích cho mình về tích phân nhé?",
  "Làm thế nào để giải phương trình bậc 2?",
];

interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
}

let idCounter = 0;
function createMessageId(prefix: string = "msg") {
  idCounter += 1;
  return `${prefix}-${Date.now()}-${idCounter}`;
}

/* ──────────────────────────────────────────────
   Modal: Thông báo hết lượt dùng thử (US 4.3)
────────────────────────────────────────────── */
function TrialExpiredModal({
  onLogin,
  onClose,
  maxLimit = 10,
}: {
  onLogin: () => void;
  onClose: () => void;
  maxLimit?: number;
}) {
  const [owlData, setOwlData] = useState<object | null>(null);

  useEffect(() => {
    fetch("/lottie/owl_idle.json")
      .then((r) => r.json())
      .then(setOwlData)
      .catch(() => {});
  }, []);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{
        backgroundColor: "rgba(0,0,0,0.55)",
        backdropFilter: "blur(4px)",
        animation: "trialFadeIn 0.2s ease both",
      }}
    >
      <style>{`
        @keyframes trialFadeIn {
          from { opacity: 0; }
          to   { opacity: 1; }
        }
        @keyframes trialSlideUp {
          from { opacity: 0; transform: translateY(24px) scale(0.97); }
          to   { opacity: 1; transform: translateY(0) scale(1); }
        }
        .trial-card { animation: trialSlideUp 0.3s ease both; }
      `}</style>

      {/* Card */}
      <div
        className="trial-card relative bg-[#F7ECE1] rounded-3xl shadow-2xl overflow-hidden max-w-sm w-full border border-[#C1762A]/20"
      >
        {/* Top decorative strip */}
        <div
          style={{
            height: "4px",
            background: "linear-gradient(90deg, #C1762A, #F7AD62, #C1762A)",
          }}
        />

        {/* Close button */}
        <button
          id="trial-expired-close-btn"
          onClick={onClose}
          className="absolute top-3 right-3 p-1.5 rounded-full text-[#8C4905]/60 hover:text-[#8C4905] hover:bg-[#F1CCA6] transition-all cursor-pointer"
          aria-label="Đóng thông báo"
        >
          <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>

        <div className="px-8 py-8 flex flex-col items-center text-center gap-5">
          {/* Owl — hiển thị tĩnh frame đầu của Lottie */}
          <div
            className="w-24 h-24 rounded-full bg-[#F1CCA6] flex items-center justify-center shadow-inner overflow-hidden"
            aria-hidden="true"
          >
            {owlData ? (
              <Lottie
                animationData={owlData}
                loop={false}
                autoplay={false}
                initialSegment={[0, 1]}
                style={{ width: "80px", height: "80px" }}
              />
            ) : (
              <span style={{ fontSize: "2.2rem" }}>🦉</span>
            )}
          </div>

          {/* Heading */}
          <div>
            <h2 className="text-2xl font-extrabold text-[#8C4905] italic tracking-tight mb-2">
              Hết lượt hôm nay rồi!
            </h2>
            <p className="text-sm text-[#C1762A] font-medium leading-relaxed max-w-xs">
              Bạn đã dùng hết{" "}
              <strong className="text-[#8C4905]">{maxLimit} câu hỏi</strong> dùng thử
              hôm nay. Quay lại sau{" "}
              <strong className="text-[#8C4905]">24 tiếng</strong> để được cấp
              thêm lượt mới — hoặc{" "}
              <span className="text-[#8C4905] font-bold">đăng nhập</span> để
              học tẹt ga không giới hạn!
            </p>
          </div>



          {/* CTA */}
          <div className="w-full flex flex-col gap-3 pt-1">
            <button
              id="trial-expired-login-btn"
              onClick={onLogin}
              className="w-full bg-[#C1762A] text-white font-bold py-3 rounded-xl
                         hover:bg-[#8C4905] transition-all shadow-md
                         flex items-center justify-center gap-2 cursor-pointer"
              style={{ transform: "scale(1)" }}
              onMouseEnter={(e) =>
                (e.currentTarget.style.transform = "scale(1.02)")
              }
              onMouseLeave={(e) =>
                (e.currentTarget.style.transform = "scale(1)")
              }
            >
              {/* Arrow icon */}
              <svg
                className="w-4 h-4"
                fill="none"
                viewBox="0 0 24 24"
                stroke="currentColor"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M17 8l4 4m0 0l-4 4m4-4H3"
                />
              </svg>
              Đăng nhập
            </button>

          </div>
        </div>
      </div>
    </div>
  );
}

/* ──────────────────────────────────────────────
   Main Page
────────────────────────────────────────────── */
export default function TryPage() {
  const [messages, setMessages] = useState<Message[]>([
    {
      id: "welcome",
      role: "assistant",
      content:
        "Chào em! Thầy là **SocraticKid** 🦉\n\nEm có thể hỏi thầy bất cứ điều gì về Toán học. Thầy sẽ **không cho đáp án luôn** — thầy sẽ đặt câu hỏi dẫn dắt để em tự khám phá ra nhé! \n\n*Đây là chế độ dùng thử — lịch sử sẽ không được lưu lại.*",
    },
  ]);
  const [inputValue, setInputValue] = useState("");
  const [gradeLevel, setGradeLevel] = useState<number>(6);
  const [isTyping, setIsTyping] = useState(false);

  // Modal states (Task 113)
  const [showTrialExpired, setShowTrialExpired] = useState(false);
  const [showAuthForm, setShowAuthForm] = useState(false);
  const [byokError, setByokError] = useState<ByokErrorState | null>(null);
  const { data: session } = useSession();
  const isLoggedStudent = (session?.user as any)?.role === "STUDENT";

  // US 4.3 & US 11.1: Quản lý giới hạn câu hỏi dùng thử & chống spam
  const [guestLimit, setGuestLimit] = useState(10);
  const [trialCount, setTrialCount] = useState(0);
  const [isTrialExpired, setIsTrialExpired] = useState(false);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const router = useRouter();
  const [sessionId, setSessionId] = useState("");

  // Task 89 - US 4.3 & US 11.1: Lấy hoặc tạo Guest ID từ localStorage
  // và đồng bộ giới hạn guest_rate_limit từ hệ thống
  useEffect(() => {
    const guestId = getOrCreateGuestId();
    if (guestId) setSessionId(guestId);

    const BACKEND_URL = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
    fetch(`${BACKEND_URL}/chat/limits`)
      .then((res) => res.json())
      .then((data) => {
        if (data && typeof data.guest_rate_limit === "number") {
          const limit = data.guest_rate_limit;
          setGuestLimit(limit);
          if (typeof window !== "undefined") {
            const stored = parseInt(localStorage.getItem("sk_trial_count") || "0", 10);
            if (stored >= limit) {
              setIsTrialExpired(true);
              setShowTrialExpired(true);
            }
          }
        }
      })
      .catch(() => {});

    if (typeof window !== "undefined") {
      const storedCount = parseInt(
        localStorage.getItem("sk_trial_count") || "0",
        10
      );
      const resetAt = parseInt(
        localStorage.getItem("sk_trial_reset_at") || "0",
        10
      );
      const now = Date.now();

      if (resetAt && now > resetAt) {
        localStorage.removeItem("sk_trial_count");
        localStorage.removeItem("sk_trial_reset_at");
        setTrialCount(0);
        setIsTrialExpired(false);
      } else {
        setTrialCount(storedCount);
        if (storedCount >= guestLimit) {
          setIsTrialExpired(true);
          setShowTrialExpired(true);
        }
      }
    }
  }, []);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isTyping]);

  /** Mở AuthForm modal — dùng chung cho header và TrialExpiredModal */
  const handleOpenAuth = () => {
    setShowTrialExpired(false);
    setShowAuthForm(true);
  };

  const sendMessage = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || isTyping) return;

    // Chặn gửi nếu đã hết lượt dùng thử theo cấu hình động
    if (isTrialExpired || trialCount >= guestLimit) {
      setIsTrialExpired(true);
      setShowTrialExpired(true);
      return;
    }

    let reachedLimitThisTurn = false;
    let byokOrAuthBlocked = false;

    const userMsg: Message = {
      id: createMessageId("user"),
      role: "user",
      content: trimmed,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInputValue("");
    setIsTyping(true);

    // Tạo tin nhắn AI rỗng để stream vào
    const botId = createMessageId("bot");
    const botMsg: Message = { id: botId, role: "assistant", content: "" };
    setMessages((prev) => [...prev, botMsg]);

    const BACKEND_URL = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        ...getGuestHeaders(), // { "X-Guest-ID": "<uuid từ localStorage>" }
      };
      if ((session as any)?.access_token) {
        headers["Authorization"] = `Bearer ${(session as any).access_token}`;
      }

      // Task 89: Kẹp X-Guest-ID vào header để backend nhận diện và đếm số câu
      const response = await fetch(`${BACKEND_URL}/chat/orchestrator`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          session_id: sessionId,
          prompt: trimmed,
          problem_context: null, // Chế độ dùng thử: không có bài toán cụ thể
          grade_level: gradeLevel,
        }),
      });

      // Học sinh đã đăng nhập vào /try hoặc bị khóa / thiếu Key
      if (response.status === 403 || response.status === 402) {
        byokOrAuthBlocked = true;
        setMessages((prev) => prev.filter((m) => m.id !== botId));
        const errData = await response.json().catch(() => ({}));
        const code =
          errData?.detail?.error_code ||
          errData?.error_code ||
          (response.status === 402 ? "ERR_NO_API_KEY" : "BYOK_REQUIRED_FOR_STUDENT");
        const msg =
          errData?.detail?.message ||
          errData?.message ||
          undefined;
        setByokError({ errorCode: code, message: msg });
        return;
      }

      // ── Hết lượt dùng thử → hiện bảng thông báo (US 4.3 - AC1, AC2, AC3) ──
      if (response.status === 429) {
        setMessages((prev) => prev.filter((m) => m.id !== botId));
        const errData = await response.json().catch(() => ({}));
        const code = errData?.detail?.error_code || errData?.error_code;
        if (code === "ERR_BYOK_QUOTA_EXCEEDED") {
          byokOrAuthBlocked = true;
          setByokError({
            errorCode: "ERR_BYOK_QUOTA_EXCEEDED",
            message: errData?.detail?.message || errData?.message,
          });
          return;
        }
        setIsTrialExpired(true);
        setShowTrialExpired(true);
        if (typeof window !== "undefined") {
          localStorage.setItem("sk_trial_count", guestLimit.toString());
        }
        return;
      }

      if (!response.body) throw new Error("Không có phản hồi từ server");

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let isDone = false;
      let buffer = "";
      let currentEvent = "";

      while (!isDone) {
        const { value, done } = await reader.read();
        isDone = done;
        if (value) {
          buffer += decoder.decode(value, { stream: true });
        }
        if (done) {
          buffer += decoder.decode();
        }
        const lines = buffer.split("\n");
        buffer = done ? "" : (lines.pop() ?? "");

        for (const rawLine of lines) {
          const line = rawLine.replace(/\r$/, "");
          if (line === "") {
            currentEvent = "";
            continue;
          }
          if (line.startsWith("event:")) {
            currentEvent = line.slice(6).trim();
            continue;
          }
          if (line.startsWith("data:")) {
            const dataStr = line.slice(5).trim();
            if (!dataStr || dataStr === "{}") continue;
            try {
              const obj = JSON.parse(dataStr);
              if (currentEvent === "error") {
                byokOrAuthBlocked = true;
                setMessages((prev) => prev.filter((m) => m.id !== botId));
                setByokError({
                  errorCode: obj.error_code || "ERR_BYOK_INVALID",
                  message: obj.message,
                });
                return;
              }
              if (obj.text) {
                const chunk = obj.text;
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === botId ? { ...m, content: m.content + chunk } : m
                  )
                );
              }
            } catch {
              // bỏ qua chunk lỗi parse
            }
          }
        }
      }

      // Chỉ tăng sk_trial_count cho khách sau khi request hợp lệ (không bị chặn 402/403/BYOK)
      const nextCount = trialCount + 1;
      setTrialCount(nextCount);
      if (typeof window !== "undefined") {
        localStorage.setItem("sk_trial_count", nextCount.toString());
        if (!localStorage.getItem("sk_trial_reset_at")) {
          localStorage.setItem(
            "sk_trial_reset_at",
            (Date.now() + 24 * 60 * 60 * 1000).toString()
          );
        }
      }
      if (nextCount >= guestLimit) {
        setIsTrialExpired(true);
        reachedLimitThisTurn = true;
      }
    } catch (err) {
      console.error("Lỗi kết nối backend:", err);
      setMessages((prev) =>
        prev.map((m) =>
          m.id === botId
            ? { ...m, content: "Xin lỗi, không thể kết nối tới máy chủ. Vui lòng thử lại sau." }
            : m
        )
      );
    } finally {
      setIsTyping(false);
      if (reachedLimitThisTurn && !byokOrAuthBlocked) {
        setShowTrialExpired(true);
      } else if (!byokOrAuthBlocked) {
        inputRef.current?.focus();
      }
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (isTrialExpired) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage(inputValue);
    }
  };

  return (
    <div className="h-screen supports-[height:100dvh]:h-dvh bg-[#F7ECE1] font-sans flex flex-col overflow-hidden">
      {/* ── Fixed Top Bar: Header + Grade Selector ── */}
      <div className="shrink-0 z-10 bg-[#F7ECE1]/90 backdrop-blur-sm border-b border-[#C1762A]/10">
        {/* ── Header ── */}
        <header className="w-full px-6 py-4 flex items-center justify-between border-b border-[#C1762A]/10">
        {/* Quay lại Trang chủ & Logo */}
        <Link
          href="/"
          className="flex items-center gap-2 text-[#8C4905] hover:text-[#C1762A] group transition-all cursor-pointer focus-visible:outline-2 focus-visible:outline-[#C1762A] rounded-xl px-1.5 py-1"
          title="Về Trang chủ"
          aria-label="Về Trang chủ"
        >
          <div className="p-1 rounded-lg group-hover:bg-[#F1CCA6]/60 transition-colors">
            <ArrowLeft className="w-4 h-4 group-hover:-translate-x-0.5 transition-transform" />
          </div>
          <div className="w-8 h-8 rounded-full overflow-hidden flex items-center justify-center bg-[#F7ECE1] border border-[#C1762A]/30 shadow-2xs group-hover:scale-105 transition-transform shrink-0">
            <img src="/logo.png" alt="SocraticKid Logo" className="w-full h-full object-cover" />
          </div>
          <span className="hidden sm:inline font-extrabold text-[#C1762A] text-sm group-hover:text-[#8C4905] transition-colors">
            SocraticKid
          </span>
        </Link>

        {/* Status label */}
        <span className="text-xs text-[#8C4905]/60 font-medium">
          Chế độ dùng thử · Không lưu lịch sử
        </span>

        {/* Nút Đăng nhập / Vào phòng học — bấm mở AuthForm hoặc vào /dashboard */}
        {isLoggedStudent ? (
          <Link
            href="/dashboard/chat"
            className="text-sm font-semibold text-white bg-[#C1762A] hover:bg-[#8C4905] transition-colors px-4 py-1.5 rounded-lg shadow-xs"
          >
            Vào phòng học →
          </Link>
        ) : (
          <button
            id="try-page-login-btn"
            onClick={handleOpenAuth}
            className="text-sm font-semibold text-[#C1762A] hover:text-[#8C4905] transition-colors cursor-pointer
                       bg-[#F1CCA6]/60 hover:bg-[#F1CCA6] px-4 py-1.5 rounded-lg border border-[#C1762A]/20"
          >
            Đăng nhập →
          </button>
        )}
        </header>

        {isLoggedStudent && (
          <div className="bg-amber-50 border-b border-amber-200 px-4 py-2 text-center text-xs text-[#8C4905] font-medium">
            Con đang đăng nhập bằng tài khoản học sinh. Hãy{" "}
            <Link href="/dashboard/chat" className="font-extrabold underline text-[#C1762A]">
              vào phòng học chính
            </Link>{" "}
            để sử dụng Chìa khóa AI của gia đình nhé!
          </div>
        )}

        {/* ── Grade Selector (Lớp 4 - Lớp 9) ── */}
        <div className="w-full px-4 py-2">
        <div
          className="max-w-2xl mx-auto flex flex-wrap items-center justify-center gap-1.5"
          role="group"
          aria-label="Chọn khối lớp"
        >
          <span className="text-xs font-semibold text-[#8C4905]/80 mr-1">
            Khối lớp:
          </span>
          {[4, 5, 6, 7, 8, 9].map((grade) => (
            <button
              key={grade}
              type="button"
              id={`try-grade-${grade}`}
              onClick={() => setGradeLevel(grade)}
              aria-pressed={gradeLevel === grade}
              className={`px-3 py-1 rounded-full text-xs font-bold transition-all cursor-pointer ${
                gradeLevel === grade
                  ? "bg-[#C1762A] text-white shadow-xs"
                  : "bg-white/80 text-[#8C4905] border border-[#C1762A]/20 hover:bg-[#F1CCA6]/60"
              }`}
            >
              Lớp {grade}
            </button>
          ))}
          </div>
        </div>
      </div>

      {/* ── Chat area (Scroll nội bộ, giữ thanh trên và ô nhập cố định) ── */}
      <div className="flex-1 min-h-0 w-full overflow-y-auto">
        <div className="px-4 py-6 max-w-2xl w-full mx-auto flex flex-col gap-4">
        {messages.map((msg) => (
          <div
            key={msg.id}
            className={`flex gap-3 items-start ${msg.role === "user" ? "flex-row-reverse" : ""}`}
          >
            {/* Avatar */}
            <div
              className={`w-8 h-8 rounded-full flex-shrink-0 flex items-center justify-center text-white text-xs font-bold ${
                msg.role === "user" ? "bg-[#C1762A]" : "bg-[#8C4905]"
              }`}
            >
              {msg.role === "user" ? <User size={14} /> : <Bot size={14} />}
            </div>

            {/* Bubble */}
            <div
              className={`max-w-[80%] px-5 py-3.5 rounded-2xl text-[15px] leading-relaxed shadow-sm ${
                msg.role === "user"
                  ? "bg-[#C1762A] text-white rounded-tr-sm whitespace-pre-wrap"
                  : "bg-white text-[#1C1917] rounded-tl-sm border border-[#C1762A]/10"
              } ${msg.content === "" ? "animate-pulse bg-[#F1CCA6]/30 text-[#8C4905]/40 italic" : ""}`}
            >
              {msg.content === "" ? (
                "Đang soạn..."
              ) : msg.role === "user" ? (
                <UserMessageText
                  content={msg.content}
                  className="[&_.katex]:text-white [&_.katex-html]:text-white"
                />
              ) : (
                <div className="markdown-prose prose-sm max-w-none min-w-0 break-words overflow-visible
                  prose-p:leading-relaxed prose-p:mb-2
                  prose-pre:bg-[#F1CCA6]/30 prose-pre:p-3 prose-pre:rounded-lg
                  prose-code:text-[#8C4905] prose-code:bg-[#F1CCA6]/40 prose-code:px-1 prose-code:rounded
                  prose-ul:list-disc prose-ul:ml-4 prose-ul:mb-2
                  prose-ol:list-decimal prose-ol:ml-4 prose-ol:mb-2
                  prose-strong:text-[#8C4905]"
                >
                  <ReactMarkdown
                    remarkPlugins={[remarkMath, remarkGfm]}
                    rehypePlugins={[[rehypeKatex, { strict: false, throwOnError: false }]]}
                  >
                    {preprocessLaTeX(msg.content)}
                  </ReactMarkdown>
                </div>
              )}
            </div>
          </div>
        ))}

        {/* Typing indicator */}
        {isTyping && messages[messages.length - 1]?.content !== "" && (
          <div className="flex gap-3 items-start">
            <div className="w-8 h-8 rounded-full bg-[#8C4905] flex items-center justify-center">
              <Bot size={14} className="text-white" />
            </div>
            <div className="px-4 py-3 rounded-2xl rounded-tl-sm bg-white border border-[#C1762A]/10 shadow-sm">
              <div className="flex gap-1">
                <span className="w-2 h-2 bg-[#C1762A]/40 rounded-full animate-bounce [animation-delay:0ms]" />
                <span className="w-2 h-2 bg-[#C1762A]/40 rounded-full animate-bounce [animation-delay:150ms]" />
                <span className="w-2 h-2 bg-[#C1762A]/40 rounded-full animate-bounce [animation-delay:300ms]" />
              </div>
            </div>
          </div>
        )}
        <div ref={messagesEndRef} />
        </div>
      </div>

      {/* Suggestions (chỉ hiện khi mới vào và chưa hết lượt) */}
      {messages.length <= 1 && !isTrialExpired && (
        <div className="shrink-0 flex flex-wrap justify-center gap-2 px-4 pb-2 max-w-2xl mx-auto w-full">
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              onClick={() => sendMessage(s)}
              disabled={isTrialExpired}
              className="px-4 py-2 bg-[#F1CCA6] text-[#8C4905] rounded-full text-xs font-semibold hover:bg-[#F7AD62] hover:text-white transition-all disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
            >
              {s}
            </button>
          ))}
        </div>
      )}

      {/* ── Input bar ── */}
      <div className="shrink-0 w-full max-w-2xl mx-auto px-4 pb-6 pt-2">
        {/* Banner cảnh báo hết hạn dùng thử */}
        {isTrialExpired && (
          <div className="mb-3 px-4 py-2.5 bg-amber-50 border border-[#F1CCA6] rounded-2xl flex items-center justify-between text-xs text-[#8C4905] animate-in fade-in shadow-sm">
            <span>
              Bạn đã sử dụng hết <strong>{guestLimit}/{guestLimit} lượt dùng thử</strong> hôm nay.
            </span>
            <button
              onClick={handleOpenAuth}
              className="font-bold text-[#C1762A] hover:text-[#8C4905] hover:underline cursor-pointer"
            >
              Đăng nhập để tiếp tục →
            </button>
          </div>
        )}

        <div
          onClick={() => {
            if (isTrialExpired) {
              setShowTrialExpired(true);
            }
          }}
          className={`flex items-center bg-white border rounded-full px-5 py-3 shadow-sm transition-all gap-3 ${
            isTrialExpired
              ? "bg-[#F7ECE1] border-[#F1CCA6] opacity-70 cursor-not-allowed"
              : "border-[#C1762A]/20 focus-within:border-[#C1762A] focus-within:shadow-md"
          }`}
        >
          <input
            ref={inputRef}
            id="try-page-input"
            type="text"
            value={inputValue}
            onChange={(e) => {
              if (!isTrialExpired) setInputValue(e.target.value);
            }}
            onKeyDown={handleKeyDown}
            placeholder={
              isTrialExpired
                ? `Đã hết ${guestLimit} lượt dùng thử — Vui lòng đăng nhập để tiếp tục`
                : `Hỏi SocraticKid bất cứ điều gì... (${trialCount}/${guestLimit} lượt)`
            }
            className={`flex-1 bg-transparent text-stone-900 placeholder:text-[#8C4905]/40 outline-none font-medium text-sm ${
              isTrialExpired ? "cursor-not-allowed select-none" : ""
            }`}
            disabled={isTyping || isTrialExpired}
            readOnly={isTrialExpired}
          />
          <button
            onClick={() => {
              if (isTrialExpired) {
                setShowTrialExpired(true);
              } else {
                sendMessage(inputValue);
              }
            }}
            disabled={(!inputValue.trim() && !isTrialExpired) || isTyping}
            className={`p-2 rounded-full transition-all ${
              isTrialExpired
                ? "bg-[#F1CCA6]/40 text-[#8C4905]/40 cursor-not-allowed"
                : inputValue.trim() && !isTyping
                ? "bg-[#C1762A] text-white hover:bg-[#8C4905] hover:scale-105 cursor-pointer"
                : "text-[#C1762A]/30 cursor-not-allowed"
            }`}
          >
            <Send size={18} />
          </button>
        </div>
      </div>

      {/* ── Modal: Hết lượt dùng thử (US 4.3 - Task 113) ── */}
      {showTrialExpired && (
        <TrialExpiredModal
          maxLimit={guestLimit}
          onLogin={handleOpenAuth}
          onClose={() => setShowTrialExpired(false)}
        />
      )}

      {/* ── Modal: AuthForm giống trang chủ (Task 113) ── */}
      {showAuthForm && <AuthForm onClose={() => setShowAuthForm(false)} />}

      {/* ── Modal Chú Cú thân thiện khi học sinh đã đăng nhập vào /try ── */}
      <ByokErrorModal error={byokError} onClose={() => setByokError(null)} />
    </div>
  );
}
