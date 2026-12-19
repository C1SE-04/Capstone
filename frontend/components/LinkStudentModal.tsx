"use client";

import StudentAccountModal from "@/components/monitor/StudentAccountModal";
import { LinkedStudent } from "@/components/monitor/types";

interface LinkStudentModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (studentName: string) => void;
}

export default function LinkStudentModal({
  isOpen,
  onClose,
  onSuccess,
}: LinkStudentModalProps) {
  return (
    <StudentAccountModal
      isOpen={isOpen}
      onClose={onClose}
      onSuccess={(student: LinkedStudent) => {
        onSuccess(
          student.nickname || student.username || student.email || "Học sinh"
        );
      }}
    />
  );
}
