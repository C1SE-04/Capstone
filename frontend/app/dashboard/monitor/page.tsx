"use client";

/**
 * File: app/dashboard/monitor/page.tsx
 * Mô tả: Trang chính của Dashboard Phụ huynh (MONITOR).
 * - Bộ lọc theo tuần (tuần trước/sau), không cho chọn qua tuần tương lai.
 * - Biểu đồ line chart số giờ học trong tuần.
 * - Thống kê số giờ học (tổng) và số câu hỏi trung bình.
 * - Dữ liệu thật từ API /metrics/study-time
 */

import { useState, useMemo, useEffect, useCallback } from "react";
import { useMonitorContext } from "./layout";
import { useSession } from "next-auth/react";
import { SummaryCards, SummaryMetrics } from "@/components/monitor/SummaryCards";
import { AIInsightsCard } from "@/components/monitor/AIInsightsCard";
import { TimeRangeFilter, TimeRange } from "@/components/monitor/TimeRangeFilter";
import { IndependenceChart, IndependencePoint } from "@/components/monitor/IndependenceChart";
import { ChildProblemHistory } from "@/components/monitor/ChildProblemHistory";
import ResetStudentPasswordModal from "@/components/monitor/ResetStudentPasswordModal";
import ApiKeyManager from "@/components/monitor/ApiKeyManager";
import OnboardingChecklistBanner from "@/components/monitor/OnboardingChecklistBanner";
import StudentAccountModal from "@/components/monitor/StudentAccountModal";
import { ParentApiKeyItem, MONITOR_EVENTS } from "@/components/monitor/types";
import { UserPlus, ChevronLeft, ChevronRight, KeyRound, Edit2, Lock } from "lucide-react";
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from "recharts";
import {
  format,
  addWeeks,
  startOfWeek,
  endOfWeek,
  eachDayOfInterval,
  parseISO,
} from "date-fns";
import { vi } from "date-fns/locale";

// Shape dữ liệu trả về từ API
interface DayMetric {
  date: string;       // "2026-10-06"
  minutes: number;
}

interface MetricsResponse {
  mode: string;
  week_start: string;
  week_end: string;
  data: DayMetric[];
  total_minutes: number;
}

// Shape sau khi xử lý cho chart
interface ChartItem {
  date: Date;
  dayName: string;
  shortName: string;
  fullDate: string;
  hours: number;
  minutes: number;
}

export default function MonitorPage() {
  const { selectedStudent } = useMonitorContext();
  const { data: session } = useSession();

  // State bộ lọc thời gian (T6.8: 7 ngày / 30 ngày)
  const [timeRange, setTimeRange] = useState<TimeRange>("7d");

  // State mở modal cấp lại mật khẩu cho con (US 11.1 - Task #372 / AC-PW-06)
  const [isResetPasswordOpen, setIsResetPasswordOpen] = useState(false);
  const [isEditStudentOpen, setIsEditStudentOpen] = useState(false);
  const [parentKeys, setParentKeys] = useState<ParentApiKeyItem[]>([]);

  // State quản lý tuần đang xem (0: tuần hiện tại, -1: tuần trước, v.v...)
  const [weekOffset, setWeekOffset] = useState(0);
  const [chartData, setChartData] = useState<ChartItem[]>([]);
  const [totalMinutes, setTotalMinutes] = useState(0);
  const [isLoadingMetrics, setIsLoadingMetrics] = useState(false);

  // T6.9: State cho Line chart điểm Independence
  const [independenceHistory, setIndependenceHistory] = useState<IndependencePoint[]>([]);
  const [isLoadingIndependence, setIsLoadingIndependence] = useState(false);

  // T7.8: State cho Summary Cards thật (thay mock)
  const [summaryData, setSummaryData] = useState<SummaryMetrics | null>(null);
  const [isLoadingSummary, setIsLoadingSummary] = useState(false);

  // Tính toán thời gian của tuần đang chọn
  const { weekStart, weekEnd, isCurrentWeek } = useMemo(() => {
    const today = new Date();
    const targetWeek = addWeeks(today, weekOffset);
    const start = startOfWeek(targetWeek, { weekStartsOn: 1 });
    const end = endOfWeek(targetWeek, { weekStartsOn: 1 });
    const current = weekOffset === 0;
    return { weekStart: start, weekEnd: end, isCurrentWeek: current };
  }, [weekOffset]);

  // Fetch dữ liệu thật từ API
  const fetchMetrics = useCallback(async () => {
    if (!selectedStudent || !session?.access_token) return;

    setIsLoadingMetrics(true);
    try {
      const backendUrl = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
      const startDateStr = format(weekStart, "yyyy-MM-dd");

      const res = await fetch(
        `${backendUrl}/metrics/study-time?student_id=${selectedStudent.student_id}&mode=weekly&start_date=${startDateStr}`,
        {
          headers: {
            Authorization: `Bearer ${session.access_token}`,
          },
        }
      );

      if (!res.ok) throw new Error("Fetch metrics failed");

      const json: MetricsResponse = await res.json();

      // Chuyển data API → ChartItem (kèm tên ngày tiếng Việt)
      const days = eachDayOfInterval({ start: weekStart, end: weekEnd });
      const dataMap: Record<string, number> = {};
      json.data.forEach((item) => {
        dataMap[item.date] = item.minutes;
      });

      const processed: ChartItem[] = days.map((day) => {
        const dateStr = format(day, "yyyy-MM-dd");
        const mins = dataMap[dateStr] ?? 0;
        return {
          date: day,
          dayName: format(day, "EEEE", { locale: vi }),
          shortName: format(day, "E", { locale: vi }),
          fullDate: format(day, "dd/MM/yyyy"),
          hours: Math.round((mins / 60) * 10) / 10,
          minutes: mins,
        };
      });

      setChartData(processed);
      setTotalMinutes(json.total_minutes);
    } catch (err) {
      console.error("Lỗi fetch metrics:", err);
      // Fallback: hiển thị mảng rỗng
      const days = eachDayOfInterval({ start: weekStart, end: weekEnd });
      setChartData(
        days.map((day) => ({
          date: day,
          dayName: format(day, "EEEE", { locale: vi }),
          shortName: format(day, "E", { locale: vi }),
          fullDate: format(day, "dd/MM/yyyy"),
          hours: 0,
          minutes: 0,
        }))
      );
      setTotalMinutes(0);
    } finally {
      setIsLoadingMetrics(false);
    }
  }, [selectedStudent, session?.access_token, weekStart, weekEnd]);

  // T6.9: Fetch lịch sử điểm Independence từ API /independence/summary theo tuần được chọn
  const fetchIndependence = useCallback(async () => {
    if (!selectedStudent || !session?.access_token) return;
    setIsLoadingIndependence(true);
    try {
      const backendUrl = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
      const startDateStr = format(weekStart, "yyyy-MM-dd");
      const endDateStr = format(weekEnd, "yyyy-MM-dd");
      const res = await fetch(
        `${backendUrl}/independence/summary?student_id=${selectedStudent.student_id}&start_date=${startDateStr}&end_date=${endDateStr}`,
        { headers: { Authorization: `Bearer ${session.access_token}` } }
      );
      if (!res.ok) throw new Error("Fetch independence failed");
      const json = await res.json();
      // history: [{score, created_at, evaluation, ...}]
      const mapped: IndependencePoint[] = (json.history ?? []).map(
        (item: { created_at: string; score: number; evaluation: string }) => ({
          date: item.created_at,
          score: item.score,
          evaluation: item.evaluation,
        })
      );
      setIndependenceHistory(mapped);
    } catch (err) {
      console.error("Lỗi fetch independence:", err);
      setIndependenceHistory([]);
    } finally {
      setIsLoadingIndependence(false);
    }
  }, [selectedStudent, session?.access_token, weekStart, weekEnd]);

  // T7.8: Fetch Summary Cards thật từ /metrics/summary (chỉ chịu ảnh hưởng bởi timeRange 7d/30d)
  const fetchSummary = useCallback(async () => {
    if (!selectedStudent || !session?.access_token) return;
    setIsLoadingSummary(true);
    try {
      const backendUrl = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
      const res = await fetch(
        `${backendUrl}/metrics/summary?student_id=${selectedStudent.student_id}&time_range=${timeRange}`,
        { headers: { Authorization: `Bearer ${session.access_token}` } }
      );
      if (!res.ok) throw new Error("Fetch summary failed");
      const json = await res.json();
      // Backend trả về camelCase aliases sẵn → map trực tiếp vào SummaryMetrics
      setSummaryData({
        completedProblems: json.completedProblems ?? 0,
        completedChange: json.completedChange ?? "+0%",
        independenceScore: json.independenceScore ?? 0,
        independenceLevel: json.independenceLevel ?? "Chưa có dữ liệu",
        currentStreak: json.currentStreak ?? 0,
        maxStreak: json.maxStreak ?? 0,
        totalStudyHours: json.totalStudyHours ?? 0,
        avgMinutesPerDay: json.avgMinutesPerDay ?? 0,
      });
    } catch (err) {
      console.error("Lỗi fetch summary:", err);
      setSummaryData(null);
    } finally {
      setIsLoadingSummary(false);
    }
  }, [selectedStudent, session?.access_token, timeRange]);

  // Trigger fetch cả 2 biểu đồ (Thời gian học & Điểm tự lực) khi đổi học sinh hoặc tuần
  useEffect(() => {
    fetchMetrics();
    fetchIndependence();
  }, [fetchMetrics, fetchIndependence]);

  // Trigger fetch Summary Cards khi đổi học sinh hoặc timeRange (chỉ ảnh hưởng 4 thẻ summary)
  useEffect(() => {
    fetchSummary();
  }, [fetchSummary]);

  // Tổng hợp số liệu
  const totalHours = (totalMinutes / 60).toFixed(1);

  const avgMinutesPerActiveDay = useMemo(() => {
    const activeDays = chartData.filter((d) => d.minutes > 0);
    if (activeDays.length === 0) return 0;
    return Math.round(totalMinutes / activeDays.length);
  }, [chartData, totalMinutes]);

  // T7.8: Summary Cards dùng dữ liệu thật từ /metrics/summary (xóa mock cũ)
  const summaryMetrics: SummaryMetrics = summaryData ?? {
    completedProblems: 0,
    completedChange: "+0%",
    independenceScore: 0,
    independenceLevel: "Chưa có dữ liệu",
    currentStreak: 0,
    maxStreak: 0,
    totalStudyHours: 0,
    avgMinutesPerDay: 0,
  };

  const handlePrevWeek = () => setWeekOffset((prev) => prev - 1);
  const handleNextWeek = () => {
    if (!isCurrentWeek) setWeekOffset((prev) => prev + 1);
  };

  // --- RENDERING ---
  const displayName = selectedStudent
    ? selectedStudent.nickname ||
      selectedStudent.username ||
      selectedStudent.email?.split("@")?.[0] ||
      "Học sinh"
    : "";

  return (
    <div className="max-w-5xl mx-auto animate-in fade-in duration-500 pb-10">
      {/* Banner Checklist khởi tạo lần đầu cho Phụ huynh mới */}
      <OnboardingChecklistBanner
        keys={parentKeys}
        hasStudents={Boolean(selectedStudent)}
      />

      {/* Mục Chìa khóa AI (Google API Key) — Luôn hiển thị kể cả khi chưa có con */}
      <ApiKeyManager onKeysChange={setParentKeys} />

      {!selectedStudent ? (
        <div className="bg-white rounded-3xl border border-[#F1CCA6] p-8 sm:p-12 flex flex-col items-center justify-center gap-4 text-center shadow-xs">
          <div className="w-18 h-18 bg-[#F1CCA6] rounded-3xl flex items-center justify-center">
            <UserPlus size={34} className="text-[#C1762A]" />
          </div>
          <h2 className="text-2xl font-extrabold text-[#8C4905]">
            Chưa có tài khoản học sinh nào
          </h2>
          <p className="text-sm text-[#7A3E04] max-w-md leading-relaxed">
            Bố/mẹ hãy tạo tài khoản riêng (Tên đăng nhập &amp; Mật khẩu) cho con để con đăng nhập học Toán và theo dõi tiến độ tự lực tại đây.
          </p>
          <button
            type="button"
            onClick={() =>
              window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.OPEN_ADD_STUDENT))
            }
            className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#C1762A] hover:bg-[#8C4905] text-white font-bold text-sm shadow-sm transition-all cursor-pointer"
          >
            <UserPlus size={16} />
            <span>Tạo tài khoản con ngay</span>
          </button>
        </div>
      ) : (
        <>
          {/* Header & Filter */}
          <div className="flex flex-col md:flex-row md:items-end justify-between gap-6 mb-8">
            <div>
              <div className="flex items-center gap-3 mb-2">
                <div className="w-12 h-12 bg-[#C1762A] rounded-2xl flex items-center justify-center text-white font-black text-xl shadow-md">
                  {displayName.charAt(0).toUpperCase()}
                </div>
                <div>
                  <div className="flex flex-wrap items-center gap-2.5">
                    <h1 className="text-3xl font-extrabold text-[#8C4905] tracking-tight leading-none">
                      {displayName}
                    </h1>
                    {selectedStudent.grade && (
                      <span className="px-2.5 py-1 rounded-lg bg-[#F1CCA6]/70 text-[#8C4905] text-xs font-extrabold">
                        Lớp {selectedStudent.grade}
                      </span>
                    )}
                    {selectedStudent.is_active === false && (
                      <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-red-100 text-red-700 text-xs font-extrabold border border-red-200">
                        <Lock size={12} />
                        Đang tạm khóa
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={() => setIsEditStudentOpen(true)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-white hover:bg-[#F7ECE1] text-[#8C4905] border border-[#F1CCA6] rounded-xl font-bold text-xs shadow-2xs hover:shadow-xs transition-all cursor-pointer active:scale-98"
                      title="Chỉnh sửa thông tin, gán Key hoặc khóa tài khoản con"
                    >
                      <Edit2 size={13} className="text-[#C1762A]" />
                      <span>Sửa hồ sơ con</span>
                    </button>
                    {/* Nút Cấp lại mật khẩu (AC-PW-06) */}
                    <button
                      type="button"
                      onClick={() => setIsResetPasswordOpen(true)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-white hover:bg-[#F7ECE1] text-[#8C4905] border border-[#F1CCA6] rounded-xl font-bold text-xs shadow-2xs hover:shadow-xs transition-all cursor-pointer active:scale-98"
                      title="Cấp lại mật khẩu cho con"
                    >
                      <KeyRound size={14} className="text-[#C1762A]" />
                      <span>Cấp lại mật khẩu</span>
                    </button>
                  </div>
                  <p className="text-sm text-[#C1762A] mt-1 flex flex-wrap items-center gap-2">
                    <span>
                      {selectedStudent.username
                        ? `@${selectedStudent.username}`
                        : selectedStudent.email || ""}
                    </span>
                    {selectedStudent.assigned_api_key_label && (
                      <span className="text-xs px-2 py-0.5 rounded-full bg-white border border-[#F1CCA6] text-[#8C4905] font-semibold">
                        🔑 Key riêng: {selectedStudent.assigned_api_key_label}
                      </span>
                    )}
                  </p>
                </div>
              </div>
            </div>

            {/* Filter Controls: Dropdown lọc thời gian (chỉ ảnh hưởng 4 thẻ summary) */}
            <div className="flex items-center">
              <TimeRangeFilter value={timeRange} onChange={setTimeRange} />
            </div>
          </div>

          {/* T6.8 / T7.8: Summary Cards dùng dữ liệu thật từ /metrics/summary */}
          <SummaryCards metrics={summaryMetrics} isLoading={isLoadingSummary} />

          {/* T7.7: Khối nhận xét AI thông minh (AI Learning Insights) */}
          <AIInsightsCard
            key={`insights-${selectedStudent.student_id}`}
            studentId={selectedStudent.student_id}
            studentName={displayName}
          />

          {/* Bộ điều hướng tuần cho cả 2 biểu đồ (Thời gian học & Điểm tự lực) */}
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mt-8 mb-4">
            <div>
              <h2 className="text-lg font-bold text-[#8C4905] flex items-center gap-2">
                <span className="w-1.5 h-6 bg-[#C1762A] rounded-full inline-block" />
                Biểu đồ học tập theo tuần
              </h2>
              <p className="text-xs text-[#C1762A] mt-0.5 ml-3.5 font-medium">
                Áp dụng cho Biểu đồ thời gian học & Điểm tự lực
              </p>
            </div>

            {/* Weekly Navigation Controls */}
            <div className="flex items-center gap-3 bg-white px-3.5 py-1.5 rounded-xl border border-[#F1CCA6] shadow-xs self-start sm:self-auto">
              <button
                onClick={handlePrevWeek}
                aria-label="Tuần trước"
                className="p-1 rounded-lg text-[#8C4905] hover:bg-[#F7ECE1] active:scale-[0.95] transition-all duration-150 ease-out cursor-pointer focus-visible:outline-2 focus-visible:outline-[#C1762A]"
              >
                <ChevronLeft size={18} />
              </button>

              <div className="text-xs font-bold text-[#8C4905] min-w-[130px] text-center select-none tabular-nums">
                {format(weekStart, "dd/MM")} - {format(weekEnd, "dd/MM/yyyy")}
                {isCurrentWeek && (
                  <span className="block text-[10px] text-[#C1762A] font-medium">
                    (Tuần này)
                  </span>
                )}
              </div>

              <button
                onClick={handleNextWeek}
                disabled={isCurrentWeek}
                aria-label="Tuần tiếp theo"
                className={`p-1 rounded-lg transition-all duration-150 ease-out ${
                  isCurrentWeek
                    ? "text-[#C1762A]/40 cursor-not-allowed"
                    : "text-[#8C4905] hover:bg-[#F7ECE1] active:scale-[0.95] cursor-pointer focus-visible:outline-2 focus-visible:outline-[#C1762A]"
                }`}
              >
                <ChevronRight size={18} />
              </button>
            </div>
          </div>

          {/* Biểu đồ thời gian học */}
          <section className="bg-white rounded-2xl border border-[#F1CCA6] p-6 shadow-sm">
            <h2 className="text-lg font-bold text-[#8C4905] mb-6 flex items-center gap-2">
              <span className="w-1.5 h-6 bg-[#C1762A] rounded-full inline-block" />
              Biểu đồ thời gian học
              {isLoadingMetrics && (
                <svg className="animate-spin h-4 w-4 text-[#C1762A] ml-2" viewBox="0 0 24 24" fill="none">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/>
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"/>
                </svg>
              )}
            </h2>

            <div className="h-[350px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chartData} margin={{ top: 20, right: 30, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#F1CCA6" />
                  <XAxis
                    dataKey="shortName"
                    axisLine={false}
                    tickLine={false}
                    tick={{ fill: '#8C4905', fontWeight: 600, fontSize: 12 }}
                    dy={10}
                  />
                  <YAxis
                    axisLine={false}
                    tickLine={false}
                    tick={{ fill: '#C1762A', fontSize: 12 }}
                    tickFormatter={(value) => `${value}h`}
                  />
                  <Tooltip
                    contentStyle={{ borderRadius: '12px', border: '1px solid #F1CCA6', boxShadow: '0 4px 6px -1px rgb(0 0 0 / 0.1)' }}
                    labelStyle={{ fontWeight: 'bold', color: '#8C4905', marginBottom: '4px' }}
                    formatter={(value) => [`${value ?? 0} giờ`, 'Thời gian học']}
                    labelFormatter={(label, payload) => {
                      if (payload && payload.length > 0) {
                        return (payload[0] as { payload: { fullDate: string } }).payload.fullDate;
                      }
                      return label;
                    }}
                  />
                  <Line
                    type="monotone"
                    dataKey="hours"
                    stroke="#C1762A"
                    strokeWidth={4}
                    dot={{ r: 4, fill: "#8C4905", strokeWidth: 2, stroke: "#fff" }}
                    activeDot={{ r: 6, fill: "#C1762A", stroke: "#F7ECE1", strokeWidth: 3 }}
                    animationDuration={1000}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </section>

          {/* T6.9: Line Chart điểm Tự Lực (Independence Score) */}
          <IndependenceChart
            data={independenceHistory}
            isLoading={isLoadingIndependence}
            weekStart={weekStart}
            weekEnd={weekEnd}
          />

          {/* T7.9: Sổ theo dõi bài tập của con (Child Problem & Session History) */}
          <ChildProblemHistory
            key={selectedStudent.student_id}
            studentId={selectedStudent.student_id}
          />

          {/* Modal cấp lại mật khẩu cho con (US 11.1 - Task #372 / AC-PW-06) */}
          <ResetStudentPasswordModal
            isOpen={isResetPasswordOpen}
            onClose={() => setIsResetPasswordOpen(false)}
            student={selectedStudent}
          />

          {/* Modal chỉnh sửa thông tin / khóa tài khoản con */}
          <StudentAccountModal
            isOpen={isEditStudentOpen}
            onClose={() => setIsEditStudentOpen(false)}
            student={selectedStudent}
            onSuccess={() => {
              window.dispatchEvent(new CustomEvent(MONITOR_EVENTS.REFRESH_STUDENTS));
            }}
          />
        </>
      )}
    </div>
  );
}
