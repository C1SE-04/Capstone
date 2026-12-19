import json
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

import models
from router import agent_router
from chat_utils import get_recent_chat_context
from agents.orchestrator import _agent
from agents.independence_evaluator import calculate_step_penalty
from sqlalchemy.sql import func
from routers.metrics import update_session_active_interval
from services.ai_gateway_service import is_auth_error, is_quota_error
from services.ai_key_resolver import AIKeyResolver, ByokResolutionError, _msg_byok_quota_exceeded

# Các hằng số cho logic sư phạm
WRONG_BEFORE_HINT = 2 # Nếu sai <= 2 lần thì mode = socratic. Sai > 2 lần thì mode = hint
MAX_HINTS = 2         # Nếu đã gợi ý (hint) quá 2 lần mà vẫn sai thì mode = reveal

HIDDEN_COMPREHENSION_PROMPTS = (
    "Hoc sinh chua hieu cach giai thich tren. Hay giai thich lai theo cach khac, don gian va de hieu hon.",
    "Hoc sinh van chua hieu sau nhieu lan giai thich. Hay dua ra dap an chinh xac va giai thich tung buoc that ro rang.",
)


def _is_hidden_comprehension_prompt(text: Optional[str]) -> bool:
    if not text or not isinstance(text, str):
        return False
    stripped = text.strip()
    if stripped in HIDDEN_COMPREHENSION_PROMPTS:
        return True
    low = stripped.lower()
    return (
        "hoc sinh chua hieu cach giai thich tren" in low
        or "hoc sinh van chua hieu sau nhieu lan giai thich" in low
    )


def _safe_int(val, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    return default


def _safe_str(val, default: str = "") -> str:
    if isinstance(val, str):
        return val
    return default


def _safe_dt(val) -> Optional[datetime]:
    if isinstance(val, datetime):
        return val
    return None


def _serialize_stats(stats) -> dict:
    return {
        "consecutive_wrong_count": _safe_int(getattr(stats, "consecutive_wrong_count", 0), 0) if stats else 0,
        "step_wrong_count": _safe_int(getattr(stats, "step_wrong_count", 0), 0) if stats else 0,
        "accumulated_step_penalty": _safe_int(getattr(stats, "accumulated_step_penalty", 0), 0) if stats else 0,
        "hint_count": _safe_int(getattr(stats, "hint_count", 0), 0) if stats else 0,
        "not_understood_count": _safe_int(getattr(stats, "not_understood_count", 0), 0) if stats else 0,
        "last_teaching_mode": _safe_str(getattr(stats, "last_teaching_mode", "socratic"), "socratic") if stats else "socratic",
    }

def get_or_create_session_stats(db: Session, session_id: str) -> models.SessionStats:
    stats = db.query(models.SessionStats).filter(models.SessionStats.session_id == session_id).first()
    if not stats:
        stats = models.SessionStats(session_id=session_id)
        db.add(stats)
        db.commit()
        db.refresh(stats)
    return stats


def get_teaching_mode(consecutive_wrong_count: int, hint_count: int) -> str:
    """
    Quyết định chế độ dạy học dựa trên số lần sai ở bước hiện tại (`step_wrong_count`) và số lần đã gợi ý.
    - Sai <= 2 lần: Hỏi gợi mở (socratic)
    - Sai > 2 lần và chưa hết gợi ý: Đưa ra gợi ý cụ thể (hint)
    - Đã hết gợi ý: Giải thẳng (reveal)
    """
    wrong_val = _safe_int(consecutive_wrong_count, 0)
    hint_val = _safe_int(hint_count, 0)
    if wrong_val <= WRONG_BEFORE_HINT:
        return "socratic"
    elif hint_val < MAX_HINTS:
        return "hint"
    else:
        return "reveal"


def build_teaching_instruction(mode: str, wrong_count: int, hint_count: int) -> str:
    """
    Tạo thêm hướng dẫn cho AI dựa trên teaching_mode.
    """
    if mode == "socratic":
        return "[Chế độ: Socratic] Học sinh đang bối rối. Hãy đặt MỘT câu hỏi gợi mở nhỏ để dẫn dắt, TUYỆT ĐỐI không giải bài."
    elif mode == "hint":
        return f"[Chế độ: Hint {hint_count + 1}/{MAX_HINTS}] Học sinh đã sai {wrong_count} lần. Hãy đưa ra gợi ý RÕ RÀNG hơn, cung cấp một phần công thức hoặc bước giải, nhưng vẫn để học sinh tự tính kết quả cuối."
    elif mode == "reveal":
        return f"[Chế độ: Reveal] Học sinh đã bế tắc (sai {wrong_count} lần, dùng hết {MAX_HINTS} gợi ý). Hãy TRÌNH BÀY LỜI GIẢI CHI TIẾT TỪNG BƯỚC cho bài toán này, ĐƯA RA KẾT QUẢ ĐÚNG và kết thúc bằng câu hỏi 'Em đã hiểu rõ từng bước làm này chưa?'"
    return ""


def save_orchestrator_log(
    db: Optional[Session] = None,
    user_query: str = "",
    target_agent: str = "",
    reason: str = "",
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    notify_parent: bool = False,
):
    """Lưu lịch sử quyết định của Orchestrator vào DB (chạy background)."""
    should_close = False
    session = db
    if session is None:
        from database import SessionLocal
        session = SessionLocal()
        should_close = True
    try:
        new_log = models.OrchestratorLog(
            user_query=user_query,
            target_agent=target_agent,
            reason=reason,
            session_id=session_id,
            user_id=user_id,
            notify_parent=notify_parent,
        )
        session.add(new_log)
        session.commit()
    except Exception as e:
        try:
            session.rollback()
        except Exception:
            pass
        print(f"Error saving orchestrator log: {e}")
    finally:
        if should_close and session is not None:
            session.close()


def save_audit_feedback_log(
    db: Optional[Session] = None,
    user_query: str = "",
    predicted_agent: str = "",
    suggested_agent: str = "",
):
    """
    US 10.4 (Task T10.4.2):
    Ghi nhận câu hỏi bị phân luồng sai vào bảng audit_feedback_logs ở trạng thái PENDING.
    
    Cải tiến kiểm soát chất lượng dữ liệu:
    1. Kiểm tra rỗng và cắt tỉa whitespace.
    2. Chống trùng lặp nhãn ban đầu (Anti-Echo Tagging).
    3. Whitelist 4 nhãn Agent hợp lệ.
    4. Chống spam bản ghi trùng lặp (Deduplication) khi câu hỏi đã có sẵn ở trạng thái PENDING.
    5. An toàn luồng/kết nối DB: Tự động khởi tạo và đóng SessionLocal nếu db=None trong BackgroundTasks.
    """
    if not user_query or not user_query.strip():
        return
        
    clean_query = user_query.strip()
    clean_predicted = predicted_agent.replace("_AGENT", "").strip().upper()
    clean_suggested = suggested_agent.replace("_AGENT", "").strip().upper()

    # 1. Chống Echo Tagging
    if clean_suggested == clean_predicted:
        return

    # 2. Whitelist 4 Agent hợp lệ
    from router import VALID_AUDIT_AGENTS
    if clean_suggested not in VALID_AUDIT_AGENTS:
        return

    should_close = False
    session = db
    if session is None:
        from database import SessionLocal
        session = SessionLocal()
        should_close = True

    try:
        # 3. Chống trùng lặp bản ghi PENDING (Deduplication)
        existing = (
            session.query(models.AuditFeedbackLog)
            .filter(
                models.AuditFeedbackLog.user_query == clean_query,
                models.AuditFeedbackLog.predicted_agent == clean_predicted,
                models.AuditFeedbackLog.suggested_agent == clean_suggested,
                models.AuditFeedbackLog.status == "PENDING",
            )
            .first()
        )
        if existing:
            print(f"[ActiveLearning] [INFO] Đã tồn tại bản ghi PENDING cho câu hỏi: '{clean_query[:35]}...', bỏ qua trùng lặp.")
            return

        feedback_log = models.AuditFeedbackLog(
            user_query=clean_query,
            predicted_agent=clean_predicted,
            suggested_agent=clean_suggested,
            status="PENDING",
        )
        session.add(feedback_log)
        session.commit()
        print(f"[ActiveLearning] [SUCCESS] Đã ghi nhận câu hỏi phân luồng sai vào audit_feedback_logs: '{clean_query[:40]}' ({clean_predicted} -> {clean_suggested})")
    except Exception as e:
        session.rollback()
        print(f"[ActiveLearning] Lỗi lưu audit_feedback_logs: {e}")
    finally:
        if should_close and session is not None:
            session.close()


def update_stats_on_answer(db: Session, session_id: str, answer_status: Optional[str]):
    """
    Cập nhật bộ đếm sai/đúng theo R1 & R2:
    - "wrong"   → step_wrong_count += 1, consecutive_wrong_count += 1, cộng phần tăng step_penalty
                  vào accumulated_step_penalty, tính mode TRƯỚC khi tăng hint_count,
                  cập nhật last_teaching_mode (giữ sticky "reveal" nếu đã ở "reveal").
    - "correct" → CHỈ reset step_wrong_count = 0 (KHÔNG reset hint_count, not_understood_count,
                  consecutive_wrong_count, accumulated_step_penalty, hay sticky "reveal").
    - None      → không thay đổi.

    Trả về: (stats, computed_mode)
    """
    stats = get_or_create_session_stats(db, session_id)
    if not answer_status:
        return stats, None

    computed_mode = None
    if answer_status == "wrong":
        cur_step_wrong = _safe_int(getattr(stats, "step_wrong_count", 0), 0)
        cur_consec_wrong = _safe_int(getattr(stats, "consecutive_wrong_count", 0), 0)
        cur_acc_penalty = _safe_int(getattr(stats, "accumulated_step_penalty", 0), 0)
        cur_hint_count = _safe_int(getattr(stats, "hint_count", 0), 0)
        cur_last_mode = _safe_str(getattr(stats, "last_teaching_mode", "socratic"), "socratic")

        prev_step_pen = calculate_step_penalty(cur_step_wrong)
        new_step_wrong = cur_step_wrong + 1
        new_consec_wrong = cur_consec_wrong + 1
        new_step_pen = calculate_step_penalty(new_step_wrong)
        new_acc_penalty = cur_acc_penalty + (new_step_pen - prev_step_pen)

        # Tính mode TRƯỚC khi tăng hint_count — đây là mode thực sự của lượt này
        computed_mode = get_teaching_mode(new_step_wrong, cur_hint_count)
        new_hint_count = cur_hint_count + 1 if computed_mode == "hint" else cur_hint_count

        stats.step_wrong_count = new_step_wrong
        stats.consecutive_wrong_count = new_consec_wrong
        stats.accumulated_step_penalty = new_acc_penalty
        stats.hint_count = new_hint_count
        if cur_last_mode != "reveal":
            stats.last_teaching_mode = computed_mode

        print(
            f"[Stats] Session {session_id}: sai buoc {stats.step_wrong_count} "
            f"(tong sai {stats.consecutive_wrong_count}, phat buoc={stats.accumulated_step_penalty}) "
            f"| hint {stats.hint_count}/{MAX_HINTS} | mode={computed_mode}"
        )
    elif answer_status == "correct":
        print(f"[Stats] Session {session_id}: DUNG buoc -> reset step_wrong_count=0 (giu nguyen hint={_safe_int(getattr(stats, 'hint_count', 0), 0)})")
        stats.step_wrong_count = 0
        computed_mode = "socratic"

    db.commit()
    db.refresh(stats)
    return stats, computed_mode


def _build_byok_failover_callback(db: Session, key_context: Optional[Any]):
    """Tạo callback xử lý lỗi 401/403 (INVALID ngay) và 429 (failover sang key khác fingerprint) cho agent_router."""
    if key_context is None:
        return None

    def _on_error(err: Exception, failed_api_key: str) -> Optional[str]:
        _ = failed_api_key
        if is_auth_error(err):
            if getattr(key_context, "source", None) == "BYOK_PARENT":
                raise AIKeyResolver.handle_auth_failure(db, key_context, str(err))
            return None
        if is_quota_error(err):
            if getattr(key_context, "source", None) == "BYOK_PARENT":
                next_ctx = AIKeyResolver.failover_on_429(db, key_context, str(err))
                if next_ctx is not None:
                    return next_ctx.api_key
                raise _msg_byok_quota_exceeded()
            return None
        return None

    return _on_error


def process_query_with_orchestrator(
    user_query: str,
    session_id: str,
    db: Session,
    background_tasks: BackgroundTasks,
    problem_context: Optional[dict] = None,
    answer_status: Optional[str] = None,
    grade_level: Optional[int] = None,  
    attachment_url: Optional[str] = None,  # US 6.4: URL ảnh Cloudinary
    resolved_api_key: Optional[str] = None,
    key_context: Optional[Any] = None,
):
    """
    Wrapper nối OrchestratorAgent với FastAPI.

    Luồng xử lý:
    1. Lưu tin nhắn vào DB.
    2. Cập nhật bộ đếm sai/đúng (Task #106).
    3. Xác định teaching_mode dựa trên bộ đếm (Task #107):
       - socratic: hỏi gợi mở (mặc định)
       - hint: gợi ý cụ thể sau WRONG_BEFORE_HINT lần sai
       - reveal: tiết lộ đáp án sau MAX_HINTS gợi ý
    4. Gọi AI với instruction phù hợp.
    5. Nếu mode="reveal" hoặc answer_status="correct": yield ask_comprehension.
    """
    history_text = ""
    stats = None
    teaching_mode = "socratic"
    is_hidden_reexplain = _is_hidden_comprehension_prompt(user_query)
    is_switching_problem = False
    wrong_recorded_this_turn = False
    pre_stream_snapshot = None
    turn_stats_updated = False

    session_user_id = None
    if session_id:
        # 1. Lưu tin nhắn của học sinh vào Database
        user_msg = models.Message(session_id=session_id, sender_type="USER", content=user_query, attachment_url=attachment_url)
        db.add(user_msg)
        
        # Cập nhật updated_at của session
        session_obj = db.query(models.Session).filter(models.Session.id == session_id).first()
        if session_obj:
            session_obj.updated_at = func.now()
            session_user_id = session_obj.user_id
            
        db.commit()

        # Task #168 & #169: Cập nhật khoảng active khi học sinh gửi tin nhắn
        try:
            update_session_active_interval(db, session_id)
        except Exception:
            pass

        # Phát hiện đổi bài / gửi ảnh mới giữa phiên (loại trừ HIDDEN_COMPREHENSION_PROMPTS)
        is_switching_problem = (not is_hidden_reexplain) and (
            bool(attachment_url) or _agent._is_new_problem_switch(user_query)
        )

        # 2. Cập nhật bộ đếm (chỉ ghi nhận ngay nếu caller truyền tường minh answer_status)
        if answer_status in ("wrong", "correct"):
            stats, computed_mode = update_stats_on_answer(db, session_id, answer_status)
            turn_stats_updated = True
            if answer_status == "wrong":
                wrong_recorded_this_turn = True
        else:
            stats = get_or_create_session_stats(db, session_id)
            computed_mode = None

        # R1 & R5: Khi chuyển sang bài toán mới (và answer_status != "wrong"),
        # reset đồng bộ toàn bộ 7 trường thống kê bài toán và khởi tạo problem_started_at = now_utc
        if not is_hidden_reexplain and is_switching_problem and stats and answer_status != "wrong":
            stats.consecutive_wrong_count = 0
            stats.step_wrong_count = 0
            stats.accumulated_step_penalty = 0
            stats.hint_count = 0
            stats.not_understood_count = 0
            stats.last_teaching_mode = "socratic"
            stats.problem_started_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(stats)

        # 3. Xác định chế độ dạy học hiện tại
        if computed_mode is not None:
            teaching_mode = computed_mode
        elif stats is not None:
            teaching_mode = get_teaching_mode(
                _safe_int(getattr(stats, "step_wrong_count", 0), 0),
                _safe_int(getattr(stats, "hint_count", 0), 0),
            )

        # R3 sticky reveal: giữ chế độ "reveal" cho bài toán hiện tại khi đã đạt reveal hoặc chưa hiểu >= 5 lần
        if not is_switching_problem and stats:
            cur_last_mode = _safe_str(getattr(stats, "last_teaching_mode", "socratic"), "socratic")
            cur_not_understood = _safe_int(getattr(stats, "not_understood_count", 0), 0)
            if (cur_last_mode == "reveal" or cur_not_understood >= 5) and answer_status != "correct":
                teaching_mode = "reveal"
            if cur_not_understood >= 5 and cur_last_mode != "reveal":
                stats.last_teaching_mode = "reveal"
                db.commit()
                db.refresh(stats)

        # 4. Lấy lịch sử ngữ cảnh (14 tin nhắn = 7 lượt hỏi-đáp để không bị trôi mất đề bài gốc ở lượt chốt bài;
        # đoạn cắt scoped_messages bên dưới sẽ tự lọc chỉ giữ lại bài toán hiện tại)
        chat_history = get_recent_chat_context(db, session_id, limit=14)
        prev_messages = list(chat_history)
        for idx in range(len(prev_messages) - 1, -1, -1):
            if prev_messages[idx]["role"] == "user" and prev_messages[idx]["parts"][0] == user_query:
                prev_messages.pop(idx)
                break

        # Chỉ giữ lại lịch sử thuộc bài toán hiện tại (cắt sau mốc hoàn thành gần nhất nếu có)
        scoped_messages = prev_messages
        if is_switching_problem:
            scoped_messages = []
        else:
            last_done_idx = -1
            for idx, msg in enumerate(prev_messages):
                if msg["role"] != "user":
                    low = (msg["parts"][0] or "").lower()
                    if any(m in low for m in ("hoàn thành xong bài toán", "chúc mừng em", "giải xong bài toán", "em đã hiểu rõ từng bước làm này chưa")):
                        last_done_idx = idx
            if last_done_idx != -1 and last_done_idx < len(prev_messages) - 1:
                scoped_messages = prev_messages[last_done_idx + 1:]

        history_text = "\n".join([f"[{msg['role'].upper()}]: {msg['parts'][0]}" for msg in scoped_messages])

        # 4b. Lấy toàn bộ các ảnh bài toán mà học sinh đã gửi trong phiên học này (tối đa 3 ảnh gần nhất)
        session_images_query = (
            db.query(models.Message.attachment_url)
            .filter(
                models.Message.session_id == session_id,
                models.Message.sender_type == "USER",
                models.Message.attachment_url.isnot(None),
                models.Message.attachment_url != "",
            )
            .order_by(models.Message.created_at.asc())
            .all()
        )
        session_image_urls = []
        for (img_url,) in session_images_query:
            if img_url and img_url not in session_image_urls:
                session_image_urls.append(img_url)

        if len(session_image_urls) > 3:
            session_image_urls = session_image_urls[-3:]
    else:
        session_image_urls = [attachment_url] if attachment_url else []

    # 5. Phân luồng qua Orchestrator (Trụ 1 - StateMachine)
    result = _agent.route_sync(
        latest_message=user_query,
        history_text=history_text,
        problem_context=problem_context,
        student_grade=grade_level,
    )

    selected = result["selected_agent"]
    target_agent = selected if selected.endswith("_AGENT") else selected + "_AGENT"
    reason = result["routing_scratchpad"]
    task_description = result.get("task_description", "")
    emotion_flag = result.get("emotion_flag", "GUIDING")

    # R5: Chỉ gán problem_started_at khi bắt đầu bài toán thực sự (bỏ qua lời chào/vi phạm SAFETY trừ khi có ảnh)
    if (
        session_id
        and stats
        and _safe_dt(getattr(stats, "problem_started_at", None)) is None
        and (target_agent not in ("SAFETY", "SAFETY_AGENT") or bool(attachment_url))
    ):
        stats.problem_started_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(stats)

    # R2 Pre-stream ordering khi caller không truyền tường minh answer_status
    if session_id and stats and not answer_status and not turn_stats_updated:
        if not is_hidden_reexplain and not is_switching_problem and emotion_flag == "WRONG":
            pre_stream_snapshot = {
                "consecutive_wrong_count": _safe_int(getattr(stats, "consecutive_wrong_count", 0), 0),
                "accumulated_step_penalty": _safe_int(getattr(stats, "accumulated_step_penalty", 0), 0),
                "hint_count": _safe_int(getattr(stats, "hint_count", 0), 0),
                "last_teaching_mode": _safe_str(getattr(stats, "last_teaching_mode", "socratic"), "socratic"),
            }
            stats, pre_computed_mode = update_stats_on_answer(db, session_id, "wrong")
            wrong_recorded_this_turn = True
            turn_stats_updated = True
            if teaching_mode != "reveal" and pre_computed_mode:
                teaching_mode = pre_computed_mode
        elif not is_hidden_reexplain and not is_switching_problem and emotion_flag == "CORRECT":
            stats, _ = update_stats_on_answer(db, session_id, "correct")
            turn_stats_updated = True

    # R3: Khi AI thực sự chạy ở mode "reveal" (non-SAFETY hoặc có ảnh), cập nhật stats.last_teaching_mode = "reveal"
    # trước khi phát event: orchestrator để đảm bảo DB ghi nhận đã vào reveal kể cả khi lượt này kết thúc ở is_gemini_comprehension
    if (
        session_id
        and stats
        and teaching_mode == "reveal"
        and (target_agent not in ("SAFETY", "SAFETY_AGENT") or bool(attachment_url))
        and _safe_str(getattr(stats, "last_teaching_mode", "socratic"), "socratic") != "reveal"
    ):
        stats.last_teaching_mode = "reveal"
        db.commit()
        db.refresh(stats)

    # 6. Nhồi thêm chỉ đạo sư phạm vào task_description (Task #107)
    hint_instruction = build_teaching_instruction(
        teaching_mode,
        _safe_int(getattr(stats, "step_wrong_count", 0), 0) if stats else 0,
        _safe_int(getattr(stats, "hint_count", 0), 0) if stats else 0,
    )
    enriched_task_description = f"{hint_instruction}\n\n{task_description}"

    # US 8.1: Kiểm tra xem đề bài học sinh vừa gửi có trùng 100% với bài đã giải trước đó không
    is_exact_duplicate = False
    if session_user_id and session_user_id != "guest-user-id":
        try:
            from deduplication import compute_problem_hash, is_likely_problem_text
            if is_likely_problem_text(user_query):
                query_hash = compute_problem_hash(user_query)
                prev_solved = (
                    db.query(models.IndependenceScore)
                    .filter(
                        models.IndependenceScore.student_id == session_user_id,
                        models.IndependenceScore.problem_hash == query_hash,
                    )
                    .first()
                )
                if prev_solved:
                    is_exact_duplicate = True
                    dup_instruction = (
                        "[CHỈ ĐẠO SƯ PHẠM ĐẶC BIỆT - BÀI TOÁN ĐÃ TỪNG HOÀN THÀNH TRƯỚC ĐÓ]:\n"
                        "Học sinh đang gửi lại một bài toán mà em đã từng giải đúng và hoàn thành trước đó!\n"
                        "YÊU CẦU BẮT BUỘC:\n"
                        "1. Hãy MỞ ĐẦU câu trả lời bằng một lời khen và câu nhắc nhở nhẹ nhàng, ấm áp: "
                        "'Thầy thấy bài toán này em đã từng giải rất tốt rồi đó! Lần này em muốn tự luyện tập lại để ôn tập, hay muốn thầy ra một bài toán nâng cao hơn để thử sức nhé?'.\n"
                        "2. Sau đó nếu học sinh vẫn muốn giải bài này, hãy dẫn dắt Socratic như bình thường."
                    )
                    enriched_task_description = f"{dup_instruction}\n\n{enriched_task_description}"
        except Exception as e:
            print(f"[Deduplication Check Error] {e}")

    print(
        f"[Orchestrator] {target_agent} | mode={teaching_mode} | "
        f"step_wrong={_safe_int(getattr(stats, 'step_wrong_count', 0), 0) if stats else 0} | "
        f"emotion={emotion_flag} | session_images={len(session_image_urls)}"
    )

    # Đánh giá ban đầu của Orchestrator cục bộ
    from agents.orchestrator import OrchestratorAgent
    has_actual_profanity = OrchestratorAgent.has_real_profanity(user_query)

    is_greeting_or_offtopic = (
        emotion_flag == "GUIDING"
        or (reason and any(k in reason.lower() for k in ("greeting", "off-topic", "ngoài lề", "chào hỏi", "shouting", "hú")))
    )
    initial_safety_violation = (
        target_agent in ("SAFETY", "SAFETY_AGENT")
        and not is_greeting_or_offtopic
        and (
            has_actual_profanity
            or (reason and any(k in reason.lower() for k in ("profan", "toxic", "disrespect", "vô lễ", "chửi")))
        )
    )

    # Yield event orchestrator (kèm stats đầy đủ 6 trường, teaching_mode và emotion_flag)
    decision = {
        "target_agent": target_agent,
        "reason": reason,
        "teaching_mode": teaching_mode,
        "emotion_flag": emotion_flag,
        "stats": _serialize_stats(stats),
    }
    yield f"event: orchestrator\ndata: {json.dumps(decision, ensure_ascii=False)}\n\n"

    # Lấy đáp án kỳ vọng từ problem_context nếu có
    expected_answer = ""
    if problem_context:
        expected_answer = str(problem_context.get("answer", problem_context.get("expected_answer", problem_context.get("correctSolution", problem_context.get("correct_solution", "")))))

    # Gọi AI stream với enriched_task_description và bộ sưu tập ảnh phiên học
    full_reply = ""
    meta = {
        "has_comprehension": False,
        "step_correct": False,
        "inferred_emotion": None,
        "suggested_agent": None,
        "safety_confirmed": None,
        "safety_reason": None,
    }
    effective_api_key = resolved_api_key or (getattr(key_context, "api_key", None) if key_context is not None else None)
    failover_cb = _build_byok_failover_callback(db, key_context)

    try:
        for chunk in agent_router(
            target_agent,
            enriched_task_description,
            history_text,
            user_query,
            expected_answer,
            grade_level=grade_level,
            attachment_url=attachment_url,
            meta=meta,
            session_image_urls=session_image_urls,
            resolved_api_key=effective_api_key,
            failover_callback=failover_cb,
        ):
            full_reply += chunk
            yield f"event: message\ndata: {json.dumps({'text': chunk}, ensure_ascii=False)}\n\n"
    except ByokResolutionError as byok_err:
        yield byok_err.to_sse_error_event()
        return

    # US 10.4 & US 8.1: Bóc tách thẻ ẩn khỏi phản hồi trước khi lưu DB
    from router import extract_audit_tag, extract_safety_confirm_tag
    clean_reply, extracted_agent = extract_audit_tag(full_reply)
    clean_reply, extracted_safety_confirmed, extracted_safety_reason = extract_safety_confirm_tag(clean_reply)
    suggested_agent = meta.get("suggested_agent") or extracted_agent

    # Thẩm định an toàn kép (Second-opinion Gatekeeper qua thẻ ẩn Gemini):
    gemini_safety_confirmed = meta.get("safety_confirmed") if meta.get("safety_confirmed") is not None else extracted_safety_confirmed
    gemini_safety_reason = meta.get("safety_reason") or extracted_safety_reason

    final_reason = reason
    if gemini_safety_confirmed is not None:
        if gemini_safety_confirmed:
            # Gemini XÁC NHẬN có vi phạm thực sự
            final_safety_violation = True
            final_reason = f"{reason} | [Gemini-Confirmed]: {gemini_safety_reason or 'Vi phạm ngôn từ'}"
        else:
            # Gemini BÁC BỎ vi phạm (ví dụ học sinh tâm sự bị bắt nạt, trích dẫn bài, đùa vui) -> HỦY GỬI EMAIL
            final_safety_violation = False
            final_reason = f"{reason} | [Gemini-Dismissed]: Không có ác ý / vô hại"
    else:
        final_safety_violation = initial_safety_violation

    # Lưu log ngầm (US 8.1 - T8.7: kèm session_id, user_id, notify_parent) sau khi đã có thẩm định kép
    if background_tasks:
        background_tasks.add_task(
            save_orchestrator_log,
            None,  # Để None để BackgroundTask tự mở & đóng SessionLocal riêng, tránh dùng request-scoped db đã đóng
            user_query,
            target_agent,
            final_reason,
            session_id,
            session_user_id,
            final_safety_violation,
        )
    else:
        save_orchestrator_log(
            db,
            user_query,
            target_agent,
            final_reason,
            session_id,
            session_user_id,
            final_safety_violation,
        )

    # Lưu phản hồi AI sạch vào DB Message (Học sinh & Phụ huynh không thấy thẻ ẩn)
    if clean_reply and session_id:
        ai_msg = models.Message(session_id=session_id, sender_type="AGENT_TUTOR", content=clean_reply)
        db.add(ai_msg)
        
        # Cập nhật updated_at của session
        session_obj = db.query(models.Session).filter(models.Session.id == session_id).first()
        if session_obj:
            session_obj.updated_at = func.now()
            
        db.commit()

        # Task #168: Cập nhật mốc kết thúc câu trả lời AI vào khoảng active
        try:
            update_session_active_interval(db, session_id)
        except Exception:
            pass

    # BẢO VỆ CHỐNG FALSE POSITIVE (CHÀO HỎI & NGOÀI LỀ):
    # Câu chào hỏi / xã giao thuộc trách nhiệm của SAFETY theo kiến trúc hệ thống.
    if is_greeting_or_offtopic and suggested_agent in ('SCAFFOLDING', 'SCAFFOLDING_AGENT'):
        suggested_agent = None

    # US 10.4 (Task T10.4.2): Nếu phát hiện phân luồng sai -> Ghi nhận vào audit_feedback_logs
    if suggested_agent:
        if background_tasks:
            background_tasks.add_task(
                save_audit_feedback_log,
                None,  # Để None để Background Task tự mở SessionLocal riêng, tránh lỗi closed session của FastAPI
                user_query,
                target_agent,
                suggested_agent,
            )
        else:
            save_audit_feedback_log(db, user_query, target_agent, suggested_agent)

    # R1 & R2 Post-stream ordering:
    # 1. Hoàn thành bài toán (has_comprehension hoặc inferred_emotion == "CORRECT") khi KHÔNG phải mode "reveal":
    #    rollback nếu pre-stream ghi nhầm wrong trong lượt này, rồi CHỈ reset step_wrong_count = 0
    #    (giữ nguyên hint_count, not_understood_count, consecutive_wrong_count, accumulated_step_penalty, sticky reveal).
    #    Nếu lượt này đang chạy ở teaching_mode == "reveal": TUYỆT ĐỐI không rollback hay ghi đè thành "correct".
    # 2. Sai phát hiện ở post-stream (nếu chưa ghi nhận sai trong lượt này & không phải hidden/SAFETY).
    # 3. Đúng bước trung gian (step_correct == True) khi KHÔNG phải mode "reveal": CHỈ reset step_wrong_count = 0.
    is_gemini_comprehension = bool(meta.get("has_comprehension", False))
    inferred_emo = meta.get("inferred_emotion")
    if teaching_mode != "reveal" and (is_gemini_comprehension or (inferred_emo == "CORRECT" and emotion_flag != "WARNING")):
        answer_status = "correct"
        emotion_flag = "CORRECT"
        is_gemini_comprehension = True
        if stats:
            if wrong_recorded_this_turn and pre_stream_snapshot is not None:
                stats.consecutive_wrong_count = pre_stream_snapshot["consecutive_wrong_count"]
                stats.accumulated_step_penalty = pre_stream_snapshot["accumulated_step_penalty"]
                stats.hint_count = pre_stream_snapshot["hint_count"]
                stats.last_teaching_mode = pre_stream_snapshot["last_teaching_mode"]
            stats.step_wrong_count = 0
            db.commit()
            db.refresh(stats)
            print(f"[Comprehension Trigger] Gemini xác nhận hoàn thành bài toán -> reset step_wrong_count=0 cho session {session_id}")
    elif (
        not wrong_recorded_this_turn
        and not turn_stats_updated
        and not is_hidden_reexplain
        and not is_switching_problem
        and inferred_emo == "WRONG"
        and emotion_flag != "WARNING"
        and target_agent not in ("SAFETY", "SAFETY_AGENT")
    ):
        emotion_flag = "WRONG"
        if stats:
            cur_step_wrong = _safe_int(getattr(stats, "step_wrong_count", 0), 0)
            cur_consec_wrong = _safe_int(getattr(stats, "consecutive_wrong_count", 0), 0)
            cur_acc_penalty = _safe_int(getattr(stats, "accumulated_step_penalty", 0), 0)
            cur_hint_count = _safe_int(getattr(stats, "hint_count", 0), 0)
            cur_last_mode = _safe_str(getattr(stats, "last_teaching_mode", "socratic"), "socratic")

            prev_step_pen = calculate_step_penalty(cur_step_wrong)
            new_step_wrong = cur_step_wrong + 1
            new_consec_wrong = cur_consec_wrong + 1
            new_step_pen = calculate_step_penalty(new_step_wrong)
            new_acc_penalty = cur_acc_penalty + (new_step_pen - prev_step_pen)

            post_mode = get_teaching_mode(new_step_wrong, cur_hint_count)
            new_hint_count = cur_hint_count + 1 if post_mode == "hint" else cur_hint_count

            stats.step_wrong_count = new_step_wrong
            stats.consecutive_wrong_count = new_consec_wrong
            stats.accumulated_step_penalty = new_acc_penalty
            stats.hint_count = new_hint_count
            if cur_last_mode != "reveal":
                if teaching_mode == "reveal" or _safe_int(getattr(stats, "not_understood_count", 0), 0) >= 5:
                    stats.last_teaching_mode = "reveal"
                elif post_mode == "reveal":
                    stats.last_teaching_mode = "hint"
                else:
                    stats.last_teaching_mode = post_mode
            wrong_recorded_this_turn = True
            db.commit()
    elif (
        teaching_mode != "reveal"
        and not is_hidden_reexplain
        and not is_switching_problem
        and answer_status is None
        and meta.get("step_correct") is True
    ):
        if stats:
            if wrong_recorded_this_turn and pre_stream_snapshot is not None:
                stats.consecutive_wrong_count = pre_stream_snapshot["consecutive_wrong_count"]
                stats.accumulated_step_penalty = pre_stream_snapshot["accumulated_step_penalty"]
                stats.hint_count = pre_stream_snapshot["hint_count"]
                stats.last_teaching_mode = pre_stream_snapshot["last_teaching_mode"]
            stats.step_wrong_count = 0
            db.commit()
            db.refresh(stats)
        if inferred_emo in ("CORRECT", "WRONG", "GUIDING") and emotion_flag != "WARNING":
            emotion_flag = inferred_emo
    elif teaching_mode != "reveal" and inferred_emo in ("WRONG", "GUIDING") and emotion_flag != "WARNING":
        emotion_flag = inferred_emo

    # Trigger hỏi "Đã hiểu / Chưa hiểu" khi:
    # - Gemini phát hiện hoàn thành bài toán (is_gemini_comprehension), HOẶC
    # - Học sinh trả lời đúng (answer_status="correct"), HOẶC
    # - Hệ thống vừa reveal đáp án (teaching_mode="reveal")
    should_ask_comprehension = is_gemini_comprehension or (answer_status == "correct") or (teaching_mode == "reveal")
    if should_ask_comprehension:
        comprehension_event = {
            "trigger": (
                "auto_reveal"
                if teaching_mode == "reveal"
                else ("correct_answer" if (answer_status == "correct" or is_gemini_comprehension) else "auto_reveal")
            ),
            "message": "Hoi hoc sinh da hieu chua",
            "stats": _serialize_stats(stats),
        }
        yield f"event: ask_comprehension\ndata: {json.dumps(comprehension_event, ensure_ascii=False)}\n\n"

    # Gửi emotion về FE để con cú thay đổi cử động
    EMOTION_MAP = {
        "CORRECT":  "correct",
        "WRONG":    "incorrect",
        "GUIDING":  "suggesting",
        "WARNING":  "incorrect",   # Cú lắc đầu khi học sinh dùng ngôn ngữ không phù hợp
    }
    owl_emotion = EMOTION_MAP.get(emotion_flag, "suggesting")
    print(f"[🦉 Owl] emotion_flag={emotion_flag} → owl_emotion={owl_emotion}")
    yield f"event: done\ndata: {json.dumps({'emotion': owl_emotion}, ensure_ascii=False)}\n\n"


def process_comprehension_response(
    session_id: str,
    understood: bool,
    db: Session,
    resolved_api_key: Optional[str] = None,
    key_context: Optional[Any] = None,
):
    """
    Xử lý khi học sinh bấm 'Đã hiểu' hoặc 'Chưa hiểu' (Task #106).
    - understood=True  → ghi nhận, trả về ack.
    - understood=False → tăng not_understood_count, AI giải thích lại theo cách khác.
    """
    stats = get_or_create_session_stats(db, session_id)

    if understood:
        # Task #160 (US 6.1): Kích hoạt tính điểm tự lực và lưu kết quả vào DB
        from routers.independence import save_independence_score
        independence_record = save_independence_score(db=db, session_id=session_id)
        db.refresh(stats)
        print(f"[Stats] Session {session_id}: DA HIEU -> Independence Score: {independence_record.score} ({independence_record.evaluation})")
        result = {
            "message": "Hoc sinh da hieu bai!",
            "independence": {
                "id": independence_record.id,
                "score": independence_record.score,
                "hints_used": independence_record.hints_used,
                "not_understood_count": independence_record.not_understood_count,
                "evaluation": independence_record.evaluation,
                "solving_time_seconds": _safe_int(getattr(independence_record, "solving_time_seconds", 0), 0),
                "time_penalty": _safe_int(getattr(independence_record, "time_penalty", 0), 0),
                "step_penalty": _safe_int(getattr(independence_record, "step_penalty", 0), 0),
                "reveal_penalty": _safe_int(getattr(independence_record, "reveal_penalty", 0), 0),
                "is_reveal": bool(getattr(independence_record, "is_reveal", False)),
            },
            "stats": _serialize_stats(stats),
        }
        yield f"event: comprehension_ack\ndata: {json.dumps(result, ensure_ascii=False)}\n\n"

    else:
        # Tăng bộ đếm "Chưa hiểu"
        cur_not_understood = _safe_int(getattr(stats, "not_understood_count", 0), 0)
        stats.not_understood_count = cur_not_understood + 1
        if stats.not_understood_count >= 5:
            stats.last_teaching_mode = "reveal"
        db.commit()
        db.refresh(stats)
        print(f"[Stats] Session {session_id}: CHUA HIEU lan {stats.not_understood_count}")

        # Lưu event vào DB để AI biết ngữ cảnh
        system_msg = models.Message(
            session_id=session_id,
            sender_type="SYSTEM",
            content=f"[Hoc sinh bam 'Chua hieu' - lan {stats.not_understood_count}]"
        )
        db.add(system_msg)
        db.commit()

        # Lấy lịch sử và cho AI giải thích lại
        chat_history = get_recent_chat_context(db, session_id, limit=6)
        history_text = "\n".join([f"[{msg['role'].upper()}]: {msg['parts'][0]}" for msg in chat_history])

        not_understood_instruction = (
            f"[Chua hieu lan thu {stats.not_understood_count}] "
            "Hoc sinh van chua hieu. "
            "Thay hay giai thich lai bang cach HOAN TOAN KHAC - "
            "dung vi du thuc te, hinh anh cu the, hoac so sanh de hieu hon. "
            "Tuyet doi khong lap lai cach giai thich cu. "
            "Ket thuc bang cau hoi kiem tra: 'Em co hieu khong?'"
        )

        yield f"event: comprehension_start\ndata: {json.dumps({'not_understood_count': stats.not_understood_count}, ensure_ascii=False)}\n\n"

        eff_ctx = key_context
        eff_key = resolved_api_key or (getattr(eff_ctx, "api_key", None) if eff_ctx is not None else None)
        if not eff_key and session_id:
            sess_obj = db.query(models.Session).filter(models.Session.id == session_id).first()
            if sess_obj and sess_obj.user_id and sess_obj.user_id != "guest-user-id":
                eff_ctx = AIKeyResolver.resolve_optional_for_student(db, sess_obj.user_id)
                eff_key = eff_ctx.api_key if eff_ctx else None

        full_reply = ""
        try:
            for chunk in agent_router(
                "SCAFFOLDING_AGENT",
                not_understood_instruction,
                history_text,
                not_understood_instruction,
                resolved_api_key=eff_key,
                failover_callback=_build_byok_failover_callback(db, eff_ctx),
            ):
                full_reply += chunk
                yield f"event: message\ndata: {json.dumps({'text': chunk}, ensure_ascii=False)}\n\n"
        except ByokResolutionError as byok_err:
            yield byok_err.to_sse_error_event()
            return

        if full_reply:
            ai_msg = models.Message(session_id=session_id, sender_type="AGENT_TUTOR", content=full_reply)
            db.add(ai_msg)
            db.commit()

    yield "event: done\ndata: {}\n\n"
