from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import func, cast, Date
from datetime import datetime, date, timedelta, timezone
from typing import Optional, List
import models
import schemas
import dependencies
from database import get_db
from deduplication import (
    compute_problem_hash,
    extract_session_problem_text,
    check_problem_deduplication
)
from agents.independence_evaluator import (
    evaluate_independence,
    classify_mastery_level,
)
from services.ai_key_resolver import AIKeyResolver

router = APIRouter(tags=["Independence"])


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Chuẩn hóa datetime naive hoặc có timezone về UTC (an toàn với mock/non-datetime)."""
    if dt is None or not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _safe_int(val, default: int = 0) -> int:
    """Ép kiểu int an toàn (tránh lỗi TypeError với MagicMock trong unit test)."""
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    return default


def calculate_independence_score(
    hints_used: int = 0,
    not_understood_count: int = 0,
    repeat_count: int = 1,
    solving_time_seconds: int = 0,
    step_penalty: Optional[int] = None,
    is_reveal: bool = False,
) -> dict:
    """
    Ủy quyền sang Single Source of Truth (`agents.independence_evaluator.evaluate_independence`).
    Giữ nguyên chữ ký vị trí cũ (hints_used, not_understood_count, repeat_count) và bổ sung
    solving_time_seconds, step_penalty, is_reveal (R2, R3, R5).
    """
    safe_repeat_count = max(1, repeat_count)
    eval_res = evaluate_independence(
        hints_used=hints_used,
        not_understood_count=not_understood_count,
        solving_time_seconds=solving_time_seconds,
        repeat_count=safe_repeat_count,
        step_penalty=step_penalty,
        is_reveal=is_reveal,
    )

    is_repeat = safe_repeat_count > 1
    repeat_warning = (
        f"Bài giải lại, điểm tối đa là {eval_res.max_score}đ" if is_repeat else None
    )

    return {
        "score": eval_res.score,
        "raw_score": eval_res.raw_score,
        "hints_used": eval_res.hints_used,
        "not_understood_count": eval_res.not_understood_count,
        "solving_time_seconds": eval_res.solving_time_seconds,
        "level": eval_res.level,
        "hint_penalty": eval_res.hint_penalty,
        "step_penalty": eval_res.step_penalty,
        "struggle_penalty": eval_res.struggle_penalty,
        "reveal_penalty": eval_res.reveal_penalty,
        "time_penalty": eval_res.time_penalty,
        "is_reveal": eval_res.is_reveal,
        "repeat_count": safe_repeat_count,
        "max_score": eval_res.max_score,
        "is_repeat": is_repeat,
        "repeat_warning": repeat_warning,
    }


def save_independence_score(
    db: Session,
    session_id: str,
    student_id: Optional[str] = None,
    custom_score: Optional[int] = None,
    custom_hints: Optional[int] = None,
    custom_not_understood: Optional[int] = None,
    custom_evaluation: Optional[str] = None,
    problem_text_input: Optional[str] = None,
    custom_title: Optional[str] = None,
    friendly_parent_title: Optional[str] = None,
    solving_time_seconds: Optional[int] = None,
    custom_step_penalty: Optional[int] = None,
    custom_is_reveal: Optional[bool] = None,
) -> models.IndependenceScore:
    """
    Kích hoạt tính điểm và lưu bản ghi Independence vào DB (Task #159, #160, US 8.1, R1-R5).
    - Đồng bộ logic tính điểm với `agents.independence_evaluator.evaluate_independence`.
    - Cửa sổ chống spam bài trùng: 24 giờ gần nhất (R4).
    - Tính `solving_time_seconds` theo thứ tự ưu tiên (R5).
    - Sau khi lưu thành công vào DB, reset đồng bộ toàn bộ 7 trường `SessionStats` (R1).
    """
    # 1. Tìm session và user
    session_obj = db.query(models.Session).filter(models.Session.id == session_id).first()
    resolved_student_id = student_id
    if not resolved_student_id:
        if session_obj:
            resolved_student_id = session_obj.user_id
        else:
            resolved_student_id = "guest-user-id"

    # 2. Lấy bộ đếm hiện tại của session
    stats = (
        db.query(models.SessionStats)
        .filter(models.SessionStats.session_id == session_id)
        .first()
    )

    hints_used = (
        custom_hints
        if custom_hints is not None
        else (_safe_int(getattr(stats, "hint_count", 0), 0) if stats else 0)
    )
    not_understood = (
        custom_not_understood
        if custom_not_understood is not None
        else (_safe_int(getattr(stats, "not_understood_count", 0), 0) if stats else 0)
    )

    # Giải quyết step_penalty (tương thích ngược caller/test cũ chỉ truyền hint_count)
    if custom_step_penalty is not None:
        resolved_step_penalty_arg: Optional[int] = max(0, _safe_int(custom_step_penalty, 0))
    elif custom_hints is not None:
        resolved_step_penalty_arg = None
    elif stats is not None:
        acc_step_pen = _safe_int(getattr(stats, "accumulated_step_penalty", 0), 0)
        stat_hints = _safe_int(getattr(stats, "hint_count", 0), 0)
        if acc_step_pen == 0 and stat_hints > 0:
            resolved_step_penalty_arg = None
        else:
            resolved_step_penalty_arg = max(0, acc_step_pen)
    else:
        resolved_step_penalty_arg = None

    # Giải quyết trạng thái reveal
    if custom_is_reveal is not None:
        resolved_is_reveal = bool(custom_is_reveal)
    elif stats is not None:
        last_mode = getattr(stats, "last_teaching_mode", "socratic")
        resolved_is_reveal = (last_mode == "reveal") if isinstance(last_mode, str) else False
    else:
        resolved_is_reveal = False

    # 2.5. Tính solving_time_seconds theo thứ tự ưu tiên (SPEC §1 R5)
    now_utc = datetime.now(timezone.utc)
    if solving_time_seconds is not None:
        resolved_solving_time = max(0, _safe_int(solving_time_seconds, 0))
    else:
        started_at = (
            _ensure_utc(getattr(stats, "problem_started_at", None))
            if stats is not None
            else None
        )
        if started_at is not None:
            resolved_solving_time = max(0, int((now_utc - started_at).total_seconds()))
        else:
            last_score = (
                db.query(models.IndependenceScore)
                .filter(models.IndependenceScore.session_id == session_id)
                .order_by(models.IndependenceScore.created_at.desc())
                .first()
            )
            msg_query = db.query(models.Message).filter(
                models.Message.session_id == session_id,
                models.Message.sender_type == "USER",
            )
            last_score_created = (
                _ensure_utc(getattr(last_score, "created_at", None))
                if last_score is not None
                else None
            )
            if last_score_created is not None:
                msg_query = msg_query.filter(models.Message.created_at > last_score_created)
            first_user_msg = msg_query.order_by(models.Message.created_at.asc()).first()
            msg_started = (
                _ensure_utc(getattr(first_user_msg, "created_at", None))
                if first_user_msg is not None
                else None
            )
            if msg_started is not None:
                resolved_solving_time = max(0, int((now_utc - msg_started).total_seconds()))
            else:
                resolved_solving_time = 0

    # ── 3. US 8.1 (T8.2): KIỂM TRA DEDUPLICATION VÀ BĂM HASH ĐỀ BÀI (CỬA SỔ 24H) ─────
    resolved_problem_text = problem_text_input or extract_session_problem_text(db, session_id)
    problem_hash = compute_problem_hash(resolved_problem_text)

    student_user = db.query(models.User).filter(models.User.id == resolved_student_id).first()
    student_grade = student_user.grade if (student_user and student_user.grade) else 5

    # Phase 1 BYOK: Phân giải key BYOK tùy chọn từ phụ huynh (fallback heuristic nếu chưa có key/hết quota)
    is_guest_student = (
        resolved_student_id == "guest-user-id"
        or (student_user is not None and (student_user.role or "").upper() == "GUEST")
    )
    resolved_key_ctx = None if is_guest_student else AIKeyResolver.resolve_optional_for_student(db, resolved_student_id)

    # Gọi kiểm tra phân loại bài tập & sinh tên (Fast-path SHA-256 + Gemini gộp 2 trong 1)
    dedup_result = check_problem_deduplication(
        db=db,
        student_id=resolved_student_id,
        current_problem=resolved_problem_text,
        grade=student_grade,
        api_key=resolved_key_ctx.api_key if resolved_key_ctx else None,
        allow_system_fallback=is_guest_student,
    )

    # ── 4. R4 & US 9.2: TÍNH SỐ LẦN LẶP TRONG 24H (repeat_count) & ĐIỂM TRẦN (max_score) ──
    cutoff_24h = now_utc - timedelta(hours=24)
    existing_count_24h = (
        db.query(models.IndependenceScore)
        .filter(
            models.IndependenceScore.student_id == resolved_student_id,
            models.IndependenceScore.problem_hash == problem_hash,
            models.IndependenceScore.created_at >= cutoff_24h,
        )
        .count()
    ) if problem_hash else 0

    if existing_count_24h > 0:
        repeat_count = existing_count_24h + 1
        is_duplicate_flag = True
        max_score = max(30, 100 - (repeat_count - 1) * 10)
        repeat_warning = f"Bài giải lại, điểm tối đa là {max_score}đ"
        resolved_category = "EXACT_DUPLICATE"
        resolved_gentle_reminder = (
            dedup_result.gentle_reminder
            or "Thầy thấy em đã giải rất tốt bài này rồi. Em có muốn thử sức bài nâng cao hơn không?"
        )
    else:
        repeat_count = 1
        is_duplicate_flag = False
        max_score = 100
        repeat_warning = None
        if dedup_result.category == "EXACT_DUPLICATE":
            resolved_category = "ISOMORPHIC_PRACTICE"
            resolved_gentle_reminder = None
        else:
            resolved_category = dedup_result.category
            resolved_gentle_reminder = dedup_result.gentle_reminder

    # Tính điểm theo barem đồng bộ (kèm step_penalty, reveal_penalty, time_penalty, trần max_score và sàn 30đ)
    calc_result = calculate_independence_score(
        hints_used=hints_used,
        not_understood_count=not_understood,
        repeat_count=repeat_count,
        solving_time_seconds=resolved_solving_time,
        step_penalty=resolved_step_penalty_arg,
        is_reveal=resolved_is_reveal,
    )
    if custom_score is not None:
        score = max(30, min(max_score, custom_score))
        evaluation = custom_evaluation or classify_mastery_level(score)
    else:
        score = calc_result["score"]
        evaluation = custom_evaluation or calc_result["level"]

    # ── 4.5. US 8.1 (T8.3 & T8.4): TIÊU ĐỀ CHUẨN SƯ PHẠM (friendly_parent_title) ─────
    resolved_friendly_title = (
        friendly_parent_title
        or getattr(dedup_result, "friendly_parent_title", None)
    )
    if not resolved_friendly_title:
        from agents.problem_title_generator import _heuristic_title_fallback
        resolved_friendly_title = _heuristic_title_fallback(
            problem_text=resolved_problem_text or (session_obj.title if session_obj else "Bài toán"),
            grade=student_grade
        ).friendly_parent_title

    # ── 5. Lưu bản ghi vào bảng independence_scores ───────────────────────
    record = models.IndependenceScore(
        session_id=session_id,
        student_id=resolved_student_id,
        score=score,
        hints_used=hints_used,
        not_understood_count=not_understood,
        evaluation=evaluation,
        problem_text=resolved_problem_text,
        problem_hash=problem_hash,
        category=resolved_category,
        is_duplicate=is_duplicate_flag,
        gentle_reminder=resolved_gentle_reminder,
        custom_title=custom_title,
        friendly_parent_title=resolved_friendly_title,
        repeat_count=repeat_count,
        max_score=max_score,
        repeat_warning=repeat_warning,
        solving_time_seconds=calc_result["solving_time_seconds"],
        time_penalty=calc_result["time_penalty"],
        step_penalty=calc_result["step_penalty"],
        reveal_penalty=calc_result["reveal_penalty"],
        is_reveal=calc_result["is_reveal"],
    )
    db.add(record)
    db.commit()

    # 6. Sau khi lưu điểm thành công, reset đồng bộ toàn bộ 7 trường SessionStats (R1)
    if stats:
        stats.consecutive_wrong_count = 0
        stats.step_wrong_count = 0
        stats.accumulated_step_penalty = 0
        stats.hint_count = 0
        stats.not_understood_count = 0
        stats.last_teaching_mode = "socratic"
        stats.problem_started_at = None
        db.commit()

    db.refresh(record)
    return record


@router.post("/independence", status_code=status.HTTP_201_CREATED)
def record_independence_score(
    body: schemas.IndependenceRecordCreate,
    current_user: Optional[dict] = Depends(dependencies.get_current_user),
    db: Session = Depends(get_db),
):
    """
    Task #159 & US 8.1 - T8.4: Tiếp nhận điểm số Independence từ AI hoặc Client và lưu vào DB.
    """
    student_id = body.student_id or (current_user["id"] if current_user else None)

    record = save_independence_score(
        db=db,
        session_id=body.session_id,
        student_id=student_id,
        custom_score=body.score,
        custom_hints=body.hints_used,
        custom_not_understood=body.not_understood_count,
        custom_evaluation=body.evaluation,
        custom_title=body.custom_title,
        friendly_parent_title=body.friendly_parent_title,
        solving_time_seconds=body.solving_time_seconds,
        custom_step_penalty=body.step_penalty,
        custom_is_reveal=body.is_reveal,
    )

    return {
        "success": True,
        "message": "Đã ghi nhận điểm Independence vào tiến trình học tập.",
        "data": {
            "id": record.id,
            "session_id": record.session_id,
            "student_id": record.student_id,
            "score": record.score,
            "hints_used": record.hints_used,
            "not_understood_count": record.not_understood_count,
            "evaluation": record.evaluation,
            "custom_title": record.custom_title,
            "friendly_parent_title": record.friendly_parent_title,
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "repeat_count": getattr(record, "repeat_count", 1),
            "max_score": getattr(record, "max_score", 100),
            "is_duplicate": record.is_duplicate,
            "repeat_warning": getattr(record, "repeat_warning", None),
            "solving_time_seconds": getattr(record, "solving_time_seconds", 0),
            "time_penalty": getattr(record, "time_penalty", 0),
            "step_penalty": getattr(record, "step_penalty", 0),
            "reveal_penalty": getattr(record, "reveal_penalty", 0),
            "is_reveal": getattr(record, "is_reveal", False),
        },
    }


@router.get("/independence", response_model=List[schemas.IndependenceRecordResponse])
def get_independence_history(
    student_id: Optional[str] = Query(None, description="ID học sinh cần xem"),
    limit: int = Query(30, ge=1, le=100),
    current_user: dict = Depends(dependencies.get_current_user),
    db: Session = Depends(get_db),
):
    """
    Truy xuất lịch sử điểm số Independence theo từng bài toán / phiên học.
    """
    target_id = student_id or current_user["id"]

    records = (
        db.query(models.IndependenceScore)
        .filter(models.IndependenceScore.student_id == target_id)
        .order_by(models.IndependenceScore.created_at.desc())
        .limit(limit)
        .all()
    )
    return records


@router.get("/independence/summary", response_model=schemas.IndependenceSummaryResponse)
def get_independence_summary(
    student_id: Optional[str] = Query(None, description="ID học sinh"),
    start_date: Optional[date] = Query(None, description="Ngày bắt đầu (YYYY-MM-DD)"),
    end_date: Optional[date] = Query(None, description="Ngày kết thúc (YYYY-MM-DD)"),
    current_user: dict = Depends(dependencies.get_current_user),
    db: Session = Depends(get_db),
):
    """
    Tổng hợp điểm tự lực trung bình và lịch sử phục vụ Dashboard Phụ huynh (Summary Cards & Line Chart).
    Hỗ trợ lọc theo khoảng thời gian tuần (start_date, end_date).
    """
    target_id = student_id or current_user["id"]

    # Lấy danh sách điểm số lịch sử phục vụ biểu đồ Line Chart và bài gần nhất (US 9.2: Ghi nhận cả bài giải lại)
    query = db.query(models.IndependenceScore).filter(
        models.IndependenceScore.student_id == target_id,
    )
    if start_date:
        query = query.filter(cast(models.IndependenceScore.created_at, Date) >= start_date)
    if end_date:
        query = query.filter(cast(models.IndependenceScore.created_at, Date) <= end_date)

    # 1. Truy vấn 1 lần toàn bộ lịch sử điểm theo thứ tự thời gian tăng dần (giảm từ 3 queries xuống 1 query)
    all_records = query.order_by(models.IndependenceScore.created_at.asc()).all()

    total_completed = len(all_records)
    if total_completed > 0:
        avg_score = round(sum(r.score for r in all_records) / total_completed, 1)
        latest_score = all_records[-1].score
    else:
        avg_score = 0.0
        latest_score = None

    # 2. Phân loại mức độ theo thang điểm tự lực
    if avg_score >= 80:
        level = "Tự lập xuất sắc"
    elif avg_score >= 60:
        level = "Tự lập tốt"
    elif avg_score >= 40:
        level = "Tự lập đang tiến bộ"
    elif total_completed > 0:
        level = "Cần tiến bộ"
    else:
        level = "Chưa có dữ liệu"

    # 3. Giữ tối đa 100 bản ghi mới nhất theo thứ tự tăng dần cho Line Chart
    history = all_records[-100:]

    return schemas.IndependenceSummaryResponse(
        student_id=target_id,
        average_score=avg_score,
        total_completed=total_completed,
        latest_score=latest_score,
        evaluation_level=level,
        history=history,
    )
