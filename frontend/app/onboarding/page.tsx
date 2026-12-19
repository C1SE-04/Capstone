"use client";

import { useEffect } from "react";
import { useSession } from "next-auth/react";
import { useRouter } from "next/navigation";

export default function OnboardingPage() {
  const { data: session, status, update } = useSession();
  const router = useRouter();

  useEffect(() => {
    if (status === "loading") return;

    if (status === "unauthenticated" || !session) {
      router.replace("/");
      return;
    }

    const userRole = (session.user as any)?.role;

    if (userRole === "ADMIN") {
      router.replace("/admin");
      return;
    }

    if (userRole === "STUDENT") {
      router.replace("/dashboard");
      return;
    }

    if (userRole === "MONITOR") {
      router.replace("/dashboard/monitor");
      return;
    }

    // Fallback cho tài khoản PENDING cũ (nếu còn): tự động hoàn tất sang MONITOR
    if (userRole === "PENDING" && session.access_token) {
      const backendUrl =
        process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
      fetch(`${backendUrl}/auth/onboarding`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ role: "MONITOR", grade: null }),
      })
        .then(async (res) => {
          if (res.ok) {
            const data = await res.json();
            await update({
              role: data.role || "MONITOR",
              grade_level: data.grade ?? null,
              is_new_user: false,
              access_token: data.access_token,
              refresh_token: data.refresh_token,
            });
          }
        })
        .catch(() => {})
        .finally(() => {
          router.replace("/dashboard/monitor");
        });
      return;
    }

    router.replace("/dashboard/monitor");
  }, [status, session, router, update]);

  return (
    <div className="min-h-screen bg-[#F7ECE1] flex flex-col items-center justify-center p-4">
      <div className="flex flex-col items-center gap-4 text-center">
        <div className="w-16 h-16 rounded-full overflow-hidden flex items-center justify-center bg-white shadow-md border-2 border-[#C1762A]/40 animate-pulse">
          <img
            src="/logo.png"
            alt="SocraticKid"
            className="w-full h-full object-cover"
          />
        </div>
        <div className="w-10 h-10 rounded-full border-4 border-[#F1CCA6] border-t-[#C1762A] animate-spin" />
        <p className="text-[#8C4905] font-bold text-base">
          Đang chuyển hướng tới không gian SocraticKid...
        </p>
      </div>
    </div>
  );
}
