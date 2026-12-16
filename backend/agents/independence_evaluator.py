from typing import Dict, Any, Optional
from dataclasses import dataclass
import json
import os
from datetime import datetime, timezone


@dataclass
class IndependenceEvaluation:
    score: int
    hints_used: int
    not_understood_count: int
    solving_time_seconds: int
    level: str
    hint_penalty: int
    struggle_penalty: int
    time_penalty: int
    quick_answer_warning: bool
    step_penalty: int = 0
    reveal_penalty: int = 0
    is_reveal: bool = False
    raw_score: int = 100
    max_score: int = 100


def calculate_step_penalty(step_wrong_count: int) -> int:
    """
    Tính điểm trừ cộng dồn cho riêng câu hỏi gợi ý ở bước hiện tại (R2):
    - <= 0 lần sai: 0đ
    - 1 lần sai: tổng mức trừ của bước = 1đ
    - 2 lần sai: tổng mức trừ của bước = 3đ
    - >= 3 lần sai: đưa hint và tổng mức trừ của bước = 5đ (không cộng thêm -10đ/hint)
    """
    if step_wrong_count <= 0:
        return 0
    if step_wrong_count == 1:
        return 1
    if step_wrong_count == 2:
        return 3
    return 5


def calculate_time_penalty(solving_time_seconds: int) -> int:
    """
    Tính từ lúc hs gửi đề bài, kết thúc khi ấn đã hiểu
    Tính điểm trừ nếu thời gian ngâm bài quá lâu:
    - <= 900s (15 phút): 0đ
    - 901s - 1800s (15 - 30 phút): trừ 5đ
    - > 1800s (> 30 phút): trừ 10đ
    """
    if solving_time_seconds > 1800:
        return 10
    elif solving_time_seconds > 900:
        return 5
    return 0


def classify_mastery_level(score: int) -> str:
    """Phân loại mức độ độc lập theo góc độ sư phạm."""
    if score >= 80:
        return "Tự lập xuất sắc (ít dùng gợi ý)"
    elif score >= 60:
        return "Tự lập tốt (dùng 1-2 gợi ý)"
    elif score >= 40:
        return "Đang tiến bộ (cần một số gợi ý)"
    else:
        return "Cần thêm hỗ trợ sư phạm"


def evaluate_independence(
    hints_used: int = 0,
    not_understood_count: int = 0,
    solving_time_seconds: int = 0,
    repeat_count: int = 1,
    step_penalty: Optional[int] = None,
    is_reveal: bool = False,
) -> IndependenceEvaluation:
    """
    Thuật toán ngầm cốt lõi đánh giá điểm tự lực (Independence Score) — Single Source of Truth.

    Quy tắc barem (R2, R3, R5 & US 9.2):
    - Điểm gốc: 100đ
    - Nếu có step_penalty (luồng R2): trừ theo step_penalty tích lũy (-1/-3/-5 mỗi bước),
      out_hint_penalty = 0 để không trừ trùng.
    - Nếu step_penalty is None (tương thích ngược caller cũ chỉ truyền hints_used):
      trừ hints_used * 5, out_step_penalty = 0.
    - Mỗi lần bấm 'Chưa hiểu': -5đ
    - Trạng thái reveal hoặc bấm 'Chưa hiểu' >= 5 lần: trừ thẳng 40đ (1 lần)
    - Ngâm bài quá lâu (>15p): -5đ, (>30p): -10đ
    - Điểm sàn: 30đ, Điểm trần: max(30, 100 - (repeat_count - 1) * 10)
    """
    safe_hints = max(0, hints_used)
    safe_not_understood = max(0, not_understood_count)
    safe_time = max(0, solving_time_seconds)
    safe_repeat = max(1, repeat_count)

    if step_penalty is not None:
        resolved_step_penalty = max(0, step_penalty)
        out_step_penalty = resolved_step_penalty
        out_hint_penalty = 0
    else:
        resolved_step_penalty = safe_hints * 5
        out_hint_penalty = resolved_step_penalty
        out_step_penalty = 0

    struggle_penalty = safe_not_understood * 5
    effective_reveal = bool(is_reveal) or (safe_not_understood >= 5)
    reveal_penalty = 40 if effective_reveal else 0
    time_penalty = calculate_time_penalty(safe_time)

    total_deduction = (
        out_hint_penalty + out_step_penalty + struggle_penalty + reveal_penalty + time_penalty
    )
    raw_score = 100 - total_deduction

    # US 9.2: Áp dụng hệ số phạt trần bài giải trùng và giữ điểm sàn 30đ
    max_score = max(30, 100 - (safe_repeat - 1) * 10)
    score = max(30, min(max_score, raw_score))

    level = classify_mastery_level(score)
    quick_warning = (
        (safe_time < 15 and safe_hints == 0 and out_step_penalty == 0 and not effective_reveal)
        if safe_time > 0
        else False
    )

    return IndependenceEvaluation(
        score=score,
        hints_used=safe_hints,
        not_understood_count=safe_not_understood,
        solving_time_seconds=safe_time,
        level=level,
        hint_penalty=out_hint_penalty,
        struggle_penalty=struggle_penalty,
        time_penalty=time_penalty,
        quick_answer_warning=quick_warning,
        step_penalty=out_step_penalty,
        reveal_penalty=reveal_penalty,
        is_reveal=effective_reveal,
        raw_score=raw_score,
        max_score=max_score,
    )


def calculate_independence_score(
    hints_used: int = 0,
    not_understood_count: int = 0,
    solving_time_seconds: int = 0,
    repeat_count: int = 1,
    step_penalty: Optional[int] = None,
    is_reveal: bool = False,
) -> Dict[str, Any]:
    """
    Hàm giao diện tiện ích (Helper) trả về dict nhanh cho các module khác.
    Hỗ trợ tham số repeat_count, step_penalty, is_reveal.
    """
    safe_repeat = max(1, repeat_count)
    res = evaluate_independence(
        hints_used=hints_used,
        not_understood_count=not_understood_count,
        solving_time_seconds=solving_time_seconds,
        repeat_count=safe_repeat,
        step_penalty=step_penalty,
        is_reveal=is_reveal,
    )
    is_repeat = safe_repeat > 1
    repeat_warning = f"Bài giải lại, điểm tối đa là {res.max_score}đ" if is_repeat else None

    return {
        "score": res.score,
        "raw_score": res.raw_score,
        "hints_used": res.hints_used,
        "not_understood_count": res.not_understood_count,
        "solving_time_seconds": res.solving_time_seconds,
        "level": res.level,
        "penalties": {
            "hint_penalty": res.hint_penalty,
            "step_penalty": res.step_penalty,
            "struggle_penalty": res.struggle_penalty,
            "reveal_penalty": res.reveal_penalty,
            "time_penalty": res.time_penalty,
        },
        "quick_answer_warning": res.quick_answer_warning,
        "repeat_count": safe_repeat,
        "max_score": res.max_score,
        "is_repeat": is_repeat,
        "repeat_warning": repeat_warning,
        "is_reveal": res.is_reveal,
    }


# Đường dẫn tới file rubric JSON
RUBRIC_FILE_PATH = os.path.join(os.path.dirname(__file__), "independence_rubric.json")


def load_independence_rubric() -> Dict[str, Any]:
    """
    Đọc file cấu hình barem điểm JSON.
    Nếu không tìm thấy file, trả về cấu hình mặc định an toàn.
    """
    if os.path.exists(RUBRIC_FILE_PATH):
        try:
            with open(RUBRIC_FILE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass  # Lỗi thì bỏ qua, dùng cấu hình mặc định
    return {
        "version": "2.0.0",
        "scoring_rules": {
            "base_score": 100,
            "hint_penalty": 5,
            "step_penalties": {"1": 1, "2": 3, "3_plus": 5},
            "struggle_penalty": 5,
            "reveal_penalty": 40,
            "reveal_not_understood_threshold": 5,
            "time_penalties": [
                {"threshold_seconds": 1800, "penalty": 10},
                {"threshold_seconds": 900, "penalty": 5},
            ],
            "floor_score": 30,
            "ceiling_score": 100,
        },
        "mastery_levels": [
            {"min_score": 80, "max_score": 100, "label": "Tự lập xuất sắc (ít dùng gợi ý)"},
            {"min_score": 60, "max_score": 79, "label": "Tự lập tốt (dùng 1-2 gợi ý)"},
            {"min_score": 40, "max_score": 59, "label": "Đang tiến bộ (cần một số gợi ý)"},
            {"min_score": 0, "max_score": 39, "label": "Cần thêm hỗ trợ sư phạm"},
        ],
    }


def export_independence_json(
    hints_used: int = 0,
    not_understood_count: int = 0,
    solving_time_seconds: int = 0,
    session_id: Optional[str] = None,
    student_id: Optional[str] = None,
    indent: Optional[int] = None,
    repeat_count: int = 1,
    step_penalty: Optional[int] = None,
    is_reveal: bool = False,
) -> str:
    """
    Tính toán và xuất kết quả đánh giá tự lực dưới dạng chuỗi JSON chuẩn hóa.
    Đầu ra tương thích hoàn toàn với schema của Backend API và Frontend.
    """
    safe_repeat = max(1, repeat_count)
    eval_result = evaluate_independence(
        hints_used=hints_used,
        not_understood_count=not_understood_count,
        solving_time_seconds=solving_time_seconds,
        repeat_count=safe_repeat,
        step_penalty=step_penalty,
        is_reveal=is_reveal,
    )

    data = {
        "session_id": session_id,
        "student_id": student_id,
        "score": eval_result.score,
        "raw_score": eval_result.raw_score,
        "max_score": eval_result.max_score,
        "repeat_count": safe_repeat,
        "hints_used": eval_result.hints_used,
        "not_understood_count": eval_result.not_understood_count,
        "solving_time_seconds": eval_result.solving_time_seconds,
        "is_reveal": eval_result.is_reveal,
        "level": eval_result.level,
        "penalties": {
            "hint_penalty": eval_result.hint_penalty,
            "step_penalty": eval_result.step_penalty,
            "struggle_penalty": eval_result.struggle_penalty,
            "reveal_penalty": eval_result.reveal_penalty,
            "time_penalty": eval_result.time_penalty,
        },
        "quick_answer_warning": eval_result.quick_answer_warning,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(data, ensure_ascii=False, indent=indent)
