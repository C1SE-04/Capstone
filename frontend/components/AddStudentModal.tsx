"use client";

import StudentAccountModal from "@/components/monitor/StudentAccountModal";
import { LinkedStudent } from "@/components/monitor/types";

interface AddStudentModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (studentName: string) => void;
}

export default function AddStudentModal({
  isOpen,
  onClose,
  onSuccess,
}: AddStudentModalProps) {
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
