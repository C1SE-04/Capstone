"use client";

/**
 * File: components/monitor/MonitorSidebar.tsx
 * Mô tả: Sidebar dành riêng cho Dashboard Phụ huynh (role=MONITOR).
 * - Hiển thị danh sách tài khoản con (khối lớp, trạng thái tạm khóa, API Key).
 * - Tạo mới / Chỉnh sửa / Cấp lại mật khẩu / Xóa tài khoản con.
 * - Kết nối API thật: GET/POST /family/students, PUT/DELETE /family/students/{id}
 */

import { useState, useEffect, useRef, useCallback } from "react";
import { useRouter } from "next/navigation";
import { useSession, signOut } from "next-auth/react";
import {
  UserPlus,
  LogOut,
  Users,
  Trash2,
  User,
  Edit2,
  Settings,
  Settings2,
  KeyRound,
  Lock,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { authFetch } from "@/lib/authFetch";
import StudentAccountModal from "./StudentAccountModal";
import ResetStudentPasswordModal from "./ResetStudentPasswordModal";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { LinkedStudent, MONITOR_EVENTS } from "./types";

export type { LinkedStudent };

interface MonitorSidebarProps {
  selectedStudentId: string | null;
  onSelectStudent: (student: LinkedStudent) => void;
}

export default function MonitorSidebar({
  selectedStudentId,
  onSelectStudent,
}: MonitorSidebarProps) {
  const { data: session } = useSession();
  const router = useRouter();
  const [students, setStudents] = useState<LinkedStudent[]>([]);
  const [isLoading, setIsLoading] = useState(true);

  const [isStudentModalOpen, setIsStudentModalOpen] = useState(false);
  const [editingStudent, setEditingStudent] = useState<LinkedStudent | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const [resettingStudent, setResettingStudent] = useState<LinkedStudent | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [deletingStudent, setDeletingStudent] = useState<LinkedStudent | null>(null);
  const settingsRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (
        settingsRef.current &&
        !settingsRef.current.contains(event.target as Node)
      ) {
        setShowSettings(false);
      }
    };
    if (showSettings) {
      document.addEventListener("mousedown", handleClickOutside);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, [showSettings]);

  const cacheKey = `sk_monitor_students_${(session?.user as any)?.id || "default"}`;

  const fetchStudents = useCallback(async () => {
    if (!session?.access_token) return;
    try {
      const backendUrl =
        process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
      const res = await authFetch(`${backendUrl}/family/students`, {
        headers: {
          Authorization: `Bearer ${session.access_token}`,
        },
      });
      if (res.ok) {
        const data: LinkedStudent[] = await res.json();
        setStudents(data);
        try {
          sessionStorage.setItem(cacheKey, JSON.stringify(data));
        } catch {
          // Bỏ qua lỗi sessionStorage
        }
        if (data.length > 0) {
          const matched = data.find((s) => s.student_id === selectedStudentId);
          if (matched) {
            onSelectStudent(matched);
          } else {
            onSelectStudent(data[0]);
          }
        } else {
          onSelectStudent(null as any);
        }
      }
    } catch (err) {
      console.error("Lỗi fetch danh sách học sinh:", err);
    } finally {
      setIsLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.access_token, cacheKey, selectedStudentId]);

  useEffect(() => {
    if (session?.access_token) {
      try {
        const cached = sessionStorage.getItem(cacheKey);
        if (cached) {
          const parsed: LinkedStudent[] = JSON.parse(cached);
          if (Array.isArray(parsed) && parsed.length > 0) {
            setStudents(parsed);
            setIsLoading(false);
            if (!selectedStudentId) {
              onSelectStudent(parsed[0]);
            }
          }
        }
      } catch {
        // Bỏ qua lỗi cache
      }
      fetchStudents();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.access_token]);

  // Lắng nghe sự kiện từ OnboardingChecklistBanner / MonitorPage / ApiKeyManager
  useEffect(() => {
    const handleRefresh = () => {
      fetchStudents();
    };
    const handleOpenAdd = () => {
      setEditingStudent(null);
      setIsStudentModalOpen(true);
    };
    window.addEventListener(MONITOR_EVENTS.REFRESH_STUDENTS, handleRefresh);
    window.addEventListener(MONITOR_EVENTS.OPEN_ADD_STUDENT, handleOpenAdd);
    return () => {
      window.removeEventListener(MONITOR_EVENTS.REFRESH_STUDENTS, handleRefresh);
      window.removeEventListener(MONITOR_EVENTS.OPEN_ADD_STUDENT, handleOpenAdd);
    };
  }, [fetchStudents]);

  const handleConfirmRemoveStudent = async () => {
    if (!deletingStudent || removingId) return;
    const studentId = deletingStudent.student_id;
    setRemovingId(studentId);
    try {
      const backendUrl =
        process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
      const res = await authFetch(`${backendUrl}/family/students/${studentId}`, {
        method: "DELETE",
        headers: {
          Authorization: `Bearer ${session?.access_token}`,
        },
      });
      if (res.ok) {
        const updated = students.filter((s) => s.student_id !== studentId);
        setStudents(updated);
        try {
          sessionStorage.setItem(cacheKey, JSON.stringify(updated));
        } catch {
          // Bỏ qua
        }
        if (selectedStudentId === studentId) {
          onSelectStudent(updated[0] ?? (null as any));
        }
        setDeletingStudent(null);
        window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.KEYS_UPDATED));
      }
    } catch (err) {
      console.error("Lỗi xóa tài khoản con:", err);
    } finally {
      setRemovingId(null);
    }
  };

  const handleStudentModalSuccess = (savedStudent: LinkedStudent) => {
    fetchStudents().then(() => {
      if (savedStudent?.student_id) {
        onSelectStudent(savedStudent);
      }
    });
  };

  const getDisplayName = (s: LinkedStudent) =>
    s.nickname || s.username || s.email?.split("@")?.[0] || "Học sinh";

  const getInitial = (s: LinkedStudent) =>
    getDisplayName(s).charAt(0).toUpperCase();

  return (
    <>
      <aside className="w-72 bg-[#F1CCA6] flex flex-col h-full border-r border-[#C1762A]/20 shrink-0 relative">
        {/* Logo / Header */}
        <div className="p-6 border-b border-[#C1762A]/20">
          <div
            className="flex items-center gap-3 cursor-pointer"
            onClick={() => router.push("/")}
          >
            <div className="w-10 h-10 rounded-full overflow-hidden flex items-center justify-center hover:opacity-80 transition-opacity bg-[#F7ECE1]">
              <img
                src="/logo.png"
                alt="SocraticKid Logo"
                className="w-full h-full object-cover"
              />
            </div>
            <div>
              <h2 className="text-[#8C4905] font-extrabold italic text-lg tracking-tight leading-none">
                SocraticKid
              </h2>
              <p className="text-xs text-[#C1762A] font-medium mt-0.5">
                Bảng điều khiển Phụ huynh
              </p>
            </div>
          </div>
        </div>

        {/* Tiêu đề danh sách con */}
        <div className="px-4 pt-5 pb-2 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Users size={16} className="text-[#C1762A]" />
            <span className="text-sm font-bold text-[#8C4905]">
              Danh sách con ({students.length}/5)
            </span>
          </div>
        </div>

        {/* Danh sách học sinh */}
        <nav className="flex-1 overflow-y-auto px-3 pb-3 space-y-1.5">
          {isLoading ? (
            <div className="space-y-2 px-1 pt-1">
              {[1, 2].map((i) => (
                <div
                  key={i}
                  className="h-16 bg-[#F7AD62]/20 rounded-xl animate-pulse"
                />
              ))}
            </div>
          ) : students.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-10 px-4 text-center gap-3">
              <div className="w-14 h-14 bg-[#F7ECE1] rounded-2xl flex items-center justify-center">
                <User size={28} className="text-[#C1762A]/50" />
              </div>
              <p className="text-sm text-[#8C4905]/80 font-medium leading-relaxed">
                Chưa có tài khoản học sinh nào.
                <br />
                Nhấn &quot;Tạo tài khoản con&quot; để bắt đầu.
              </p>
            </div>
          ) : (
            students.map((student) => {
              const isSelected = student.student_id === selectedStudentId;
              const isLocked = student.is_active === false;
              return (
                <div
                  key={student.student_id}
                  className={cn(
                    "group flex items-center gap-2.5 px-3 py-3 rounded-xl transition-all duration-200 cursor-pointer",
                    isSelected
                      ? "bg-[#C1762A] text-white shadow-md"
                      : "text-[#8C4905] hover:bg-[#F7AD62]/20"
                  )}
                  onClick={() => onSelectStudent(student)}
                >
                  {/* Avatar */}
                  <div
                    className={cn(
                      "w-9 h-9 rounded-full flex items-center justify-center font-black text-sm shrink-0 relative",
                      isSelected
                        ? "bg-white/20 text-white"
                        : "bg-[#C1762A] text-white"
                    )}
                  >
                    {getInitial(student)}
                    {isLocked && (
                      <span
                        className="absolute -bottom-0.5 -right-0.5 w-4 h-4 rounded-full bg-red-600 text-white flex items-center justify-center border border-white"
                        title="Tài khoản đang tạm khóa"
                      >
                        <Lock size={9} />
                      </span>
                    )}
                  </div>

                  {/* Tên, khối lớp, trạng thái khóa */}
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-1.5">
                      <p
                        className={cn(
                          "font-bold text-sm truncate",
                          isSelected ? "text-white" : "text-[#8C4905]"
                        )}
                      >
                        {getDisplayName(student)}
                      </p>
                      {isLocked && (
                        <span
                          className={cn(
                            "text-[10px] font-extrabold px-1.5 py-0.5 rounded-md shrink-0",
                            isSelected
                              ? "bg-red-500 text-white"
                              : "bg-red-100 text-red-700"
                          )}
                        >
                          Đang khóa
                        </span>
                      )}
                    </div>
                    <p
                      className={cn(
                        "text-xs truncate",
                        isSelected ? "text-white/80" : "text-[#C1762A]"
                      )}
                    >
                      {student.grade ? `Lớp ${student.grade}` : "Chưa rõ lớp"}
                      {student.username ? ` • @${student.username}` : ""}
                    </p>
                  </div>

                  {/* Nút sửa / cấp lại mật khẩu / xóa */}
                  <div
                    className={cn(
                      "transition-all duration-150 flex items-center gap-0.5 shrink-0",
                      isSelected
                        ? "opacity-100"
                        : "opacity-0 group-hover:opacity-100"
                    )}
                  >
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setEditingStudent(student);
                        setIsStudentModalOpen(true);
                      }}
                      className={cn(
                        "p-1.5 rounded-lg transition-all duration-150 cursor-pointer",
                        isSelected
                          ? "hover:bg-white/20 text-white"
                          : "hover:bg-[#F1CCA6] text-[#C1762A]"
                      )}
                      title="Chỉnh sửa thông tin & khóa tài khoản"
                    >
                      <Edit2 size={14} />
                    </button>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setResettingStudent(student);
                      }}
                      className={cn(
                        "p-1.5 rounded-lg transition-all duration-150 cursor-pointer",
                        isSelected
                          ? "hover:bg-white/20 text-white"
                          : "hover:bg-[#F1CCA6] text-[#C1762A]"
                      )}
                      title="Cấp lại mật khẩu cho con"
                    >
                      <KeyRound size={14} />
                    </button>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setDeletingStudent(student);
                      }}
                      disabled={removingId === student.student_id}
                      className={cn(
                        "p-1.5 rounded-lg transition-all duration-150 cursor-pointer",
                        isSelected
                          ? "hover:bg-white/20 text-white"
                          : "hover:bg-red-100 text-red-500"
                      )}
                      title="Xóa tài khoản con"
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </nav>

        {/* Nút Tạo tài khoản con */}
        <div className="px-4 pb-3">
          <button
            id="add-student-sidebar-btn"
            type="button"
            disabled={students.length >= 5}
            onClick={() => {
              setEditingStudent(null);
              setIsStudentModalOpen(true);
            }}
            className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl bg-[#C1762A] text-white font-bold text-sm hover:bg-[#8C4905] shadow-md transition-all transform hover:-translate-y-0.5 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:translate-y-0"
          >
            <UserPlus size={16} />
            <span>
              {students.length >= 5 ? "Đã đủ tối đa 5 con" : "Tạo tài khoản con"}
            </span>
          </button>
        </div>

        {/* Settings Dropdown (Floating) */}
        {showSettings && (
          <div
            ref={settingsRef}
            className="absolute bottom-20 left-4 right-4 bg-white rounded-xl shadow-lg border border-[#F1CCA6] p-2 z-50 animate-in fade-in zoom-in-95 duration-200 flex flex-col gap-1"
          >
            <button
              onClick={() => {
                setShowSettings(false);
                router.push("/dashboard/monitor/settings");
              }}
              className="w-full flex items-center gap-3 px-3 py-2 text-sm text-[#8C4905] hover:bg-[#F7ECE1] rounded-lg transition-colors font-medium cursor-pointer"
            >
              <Settings2 size={16} />
              Cài đặt & Chìa khóa AI
            </button>
            <button
              onClick={() => signOut({ callbackUrl: "/" })}
              className="w-full flex items-center gap-3 px-3 py-2 text-sm text-[#8C4905] hover:bg-[#F7ECE1] rounded-lg transition-colors font-medium cursor-pointer"
            >
              <LogOut size={16} />
              Đăng xuất
            </button>
          </div>
        )}

        {/* Mini Profile Area */}
        <div className="p-4 border-t border-[#C1762A]/20 bg-[#F1CCA6] flex items-center justify-between">
          <div className="flex items-center gap-3 flex-1 min-w-0">
            {session?.user?.image ? (
              <img
                src={session.user.image}
                alt="Avatar"
                className="w-8 h-8 rounded-full border border-[#C1762A] shrink-0"
              />
            ) : (
              <div className="w-8 h-8 bg-[#C1762A] rounded-full flex items-center justify-center text-white font-bold text-sm shrink-0">
                {session?.user?.name?.charAt(0) || "P"}
              </div>
            )}
            <div className="min-w-0 flex-1">
              <p className="text-sm font-bold text-[#8C4905] truncate">
                {session?.user?.name || "Phụ huynh"}
              </p>
              <p className="text-xs text-[#C1762A]">Phụ huynh</p>
            </div>
          </div>
          <button
            onClick={() => setShowSettings(!showSettings)}
            className="p-2 text-[#8C4905] hover:bg-[#F7AD62]/30 rounded-lg transition-colors cursor-pointer"
            title="Cài đặt"
          >
            <Settings size={20} />
          </button>
        </div>
      </aside>

      {/* Modal Tạo & Chỉnh Sửa Tài Khoản Con */}
      <StudentAccountModal
        isOpen={isStudentModalOpen}
        onClose={() => {
          setIsStudentModalOpen(false);
          setEditingStudent(null);
        }}
        student={editingStudent}
        onSuccess={handleStudentModalSuccess}
      />

      {/* Modal cấp lại mật khẩu cho con */}
      <ResetStudentPasswordModal
        isOpen={!!resettingStudent}
        onClose={() => setResettingStudent(null)}
        student={resettingStudent}
      />

      {/* Modal xác nhận xóa tài khoản con */}
      <ConfirmDialog
        isOpen={Boolean(deletingStudent)}
        onClose={() => setDeletingStudent(null)}
        onConfirm={handleConfirmRemoveStudent}
        title="Xóa tài khoản học tập của con?"
        description="Hành động này sẽ xóa vĩnh viễn tài khoản và toàn bộ lịch sử học tập của con. Nếu chỉ muốn tạm dừng, hãy chọn Sửa và bật công tắc Tạm khóa."
        previewLabel="Tài khoản học sinh:"
        previewText={deletingStudent ? getDisplayName(deletingStudent) : undefined}
        confirmLabel="Xác nhận xóa"
        loadingLabel="Đang xóa..."
        isLoading={Boolean(removingId)}
        variant="danger"
      />
    </>
  );
}
