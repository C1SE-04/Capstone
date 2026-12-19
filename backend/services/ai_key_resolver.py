"""
Phase 1 BYOK: AI Key Resolver (`AIKeyResolver`)
=============================================
Phân giải chính xác API Key cho từng đối tượng và ngữ cảnh:
  - Guest (`session_id.startswith("guest-")` hoặc `existing_session.user_id == "guest-user-id"` khi chưa đăng nhập):
    Dùng `GEMINI_API_KEY` hệ thống. Chặn học sinh đã đăng nhập lách Guest (`403 BYOK_REQUIRED_FOR_STUDENT`).
  - Student (`STUDENT`):
    Kiểm tra `is_active == True` (`403 ACCOUNT_LOCKED` nếu bị khóa).
    Khe cắm Phase 2 cho gói `PLUS`/`PRO` (`MANAGED_AI_API_KEY`).
    Tìm phụ huynh qua `owner_parent_id` (fallback `ParentStudentLink`).
    Thứ tự ứng viên: `assigned_api_key_id` (không `INVALID`) -> `is_default` (không `INVALID`) -> các key `ACTIVE` khác có `key_fingerprint` khác.
    Xử lý lỗi runtime:
      * `401/403`: đánh dấu DB `INVALID`, gửi email cảnh báo Phụ huynh (Redis cooldown theo `key_id`, non-blocking) & trả `ERR_BYOK_INVALID` ngay (không failover).
      * `429`: đánh dấu DB `QUOTA_EXCEEDED` và failover sang key `ACTIVE` tiếp theo có `key_fingerprint` khác; nếu hết -> `ERR_BYOK_QUOTA_EXCEEDED`.
  - Monitor (`MONITOR`): dùng kho key của chính phụ huynh đó (cho AI Insights).
  - Admin (`ADMIN`) & `ErrorDiagnosisService`: dùng `GEMINI_API_KEY` hệ thống.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

import models
from services.ai_gateway_service import sanitize_error_message
from services.crypto_service import decrypt_api_key

logger = logging.getLogger("ai_key_resolver")

_ALERT_COOLDOWN_SECONDS = 3600  # 1 giờ cooldown gửi email cảnh báo cho mỗi key_id
_in_memory_alert_cooldown: dict[str, float] = {}
_alert_cooldown_lock = threading.Lock()


class ByokResolutionError(Exception):
    """Lỗi nghiệp vụ chuẩn hóa khi phân giải hoặc sử dụng BYOK API Key."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        action_required: Optional[str] = None,
        parent_notified: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.action_required = action_required
        self.parent_notified = parent_notified

    def to_detail(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error_code": self.error_code,
            "message": self.message,
        }
        if self.action_required:
            payload["action_required"] = self.action_required
        if self.parent_notified or self.error_code == "ERR_BYOK_INVALID":
            payload["parent_notified"] = bool(self.parent_notified)
        return payload

    def to_http_exception(self) -> HTTPException:
        return HTTPException(status_code=self.status_code, detail=self.to_detail())

    def to_sse_error_event(self) -> str:
        return f"event: error\ndata: {json.dumps(self.to_detail(), ensure_ascii=False)}\n\n"


@dataclass
class KeyCandidate:
    key_id: str
    parent_id: str
    label: str
    key_masked: str
    key_fingerprint: str
    status: str
    is_default: bool
    plain_api_key: str


@dataclass
class ResolvedKeyContext:
    api_key: str
    source: str  # "SYSTEM_GUEST" | "SYSTEM_ADMIN" | "BYOK_PARENT" | "MANAGED_PLUS_PRO"
    key_id: Optional[str] = None
    key_fingerprint: Optional[str] = None
    parent_id: Optional[str] = None
    student_id: Optional[str] = None
    candidates: list[KeyCandidate] = field(default_factory=list)
    tried_fingerprints: set[str] = field(default_factory=set)

    def can_failover_429(self) -> bool:
        if self.source != "BYOK_PARENT":
            return False
        for cand in self.candidates:
            if cand.key_fingerprint not in self.tried_fingerprints and cand.status == "ACTIVE":
                return True
        return False


def _msg_no_api_key() -> ByokResolutionError:
    return ByokResolutionError(
        status_code=402,
        error_code="ERR_NO_API_KEY",
        message=(
            "Bố/mẹ chưa thêm Chìa khóa AI (Google API Key) cho gia đình. "
            "Con hãy nhờ bố/mẹ vào mục Chìa khóa AI để thêm nhé!"
        ),
        action_required="ADD_API_KEY",
    )


def _msg_byok_invalid(parent_notified: bool = True) -> ByokResolutionError:
    return ByokResolutionError(
        status_code=402,
        error_code="ERR_BYOK_INVALID",
        message=(
            "Chìa khóa AI của gia đình không hợp lệ hoặc đã bị thu hồi. "
            "Con hãy nhờ bố/mẹ kiểm tra lại Chìa khóa AI nhé!"
        ),
        action_required="UPDATE_API_KEY",
        parent_notified=parent_notified,
    )


def _msg_byok_quota_exceeded() -> ByokResolutionError:
    return ByokResolutionError(
        status_code=429,
        error_code="ERR_BYOK_QUOTA_EXCEEDED",
        message=(
            "Chìa khóa AI hôm nay đã dùng hết lượt miễn phí rồi. "
            "Con hãy nghỉ ngơi một chút hoặc nhờ bố/mẹ thêm Chìa khóa AI từ Gmail khác nhé!"
        ),
        action_required="WAIT_OR_ADD_KEY",
    )


def _acquire_alert_cooldown(key_id: str) -> bool:
    """
    Kiểm tra & đánh dấu Redis cooldown cho cảnh báo key INVALID theo `key_id`.
    Trả True nếu được phép gửi email ngay; False nếu đang trong cooldown.
    """
    if not key_id:
        return False

    redis_key = f"byok_invalid_alert:{key_id}"
    try:
        from services.system_config_service import _get_sync_redis

        client = _get_sync_redis()
        if client is not None:
            # SET NX EX nguyên tử (hoạt động trên cả redis-py và upstash_redis)
            try:
                was_set = client.set(redis_key, "1", ex=_ALERT_COOLDOWN_SECONDS, nx=True)
                return bool(was_set)
            except TypeError:
                if client.get(redis_key):
                    return False
                client.set(redis_key, "1", ex=_ALERT_COOLDOWN_SECONDS)
                return True
    except Exception as err:
        logger.debug(f"[AIKeyResolver] Redis alert cooldown fallback memory: {err}")

    now = time.time()
    with _alert_cooldown_lock:
        exp = _in_memory_alert_cooldown.get(redis_key, 0.0)
        if exp > now:
            return False
        _in_memory_alert_cooldown[redis_key] = now + _ALERT_COOLDOWN_SECONDS
        return True


def _send_parent_invalid_key_email_async(
    parent_email: str,
    parent_name: str,
    key_label: str,
    key_masked: str,
    error_detail: str,
) -> None:
    """Gửi email cảnh báo phụ huynh không đồng bộ (non-blocking) khi API Key bị 401/403."""
    if not parent_email or not parent_email.strip():
        return

    def _worker() -> None:
        try:
            from services.email_service import send_email

            safe_detail = sanitize_error_message(error_detail)[:300]
            subject = f"[SocraticKid] Chìa khóa AI ({key_label}) cần được kiểm tra lại"
            text_content = (
                f"Kính gửi Quý Phụ huynh {parent_name},\n\n"
                f"Hệ thống SocraticKid vừa ghi nhận Chìa khóa AI '{key_label}' ({key_masked}) "
                f"không còn hợp lệ hoặc đã bị thu hồi từ Google AI Studio.\n"
                f"Chi tiết kỹ thuật: {safe_detail}\n\n"
                f"Vui lòng đăng nhập Bảng điều khiển Phụ huynh -> mục Chìa khóa AI để kiểm tra hoặc cập nhật khóa mới cho con tiếp tục học tập nhé!"
            )
            html_content = f"""
            <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #333; max-width: 580px; margin: 0 auto; padding: 20px; border: 1px solid #fecaca; border-radius: 12px; background-color: #fffafb;">
                <h2 style="color: #b91c1c; margin-top: 0;">Cảnh báo Chìa khóa AI (Google API Key)</h2>
                <p>Kính gửi Quý Phụ huynh <strong>{parent_name}</strong>,</p>
                <p>Chìa khóa AI <strong>{key_label}</strong> (<code>{key_masked}</code>) vừa bị Google từ chối (401/403 — không hợp lệ hoặc đã bị thu hồi).</p>
                <p>Con của Quý Phụ huynh tạm thời chưa thể tiếp tục trò chuyện với Gia sư AI cho đến khi Chìa khóa AI được cập nhật.</p>
                <p>Vui lòng mở <strong>Bảng điều khiển Phụ huynh &rarr; Chìa khóa AI</strong> trên SocraticKid để kiểm tra lại hoặc thêm chìa khóa mới.</p>
            </div>
            """
            send_email(
                to_email=parent_email.strip(),
                subject=subject,
                text_content=text_content,
                html_content=html_content,
                category="BYOK_INVALID_ALERT",
            )
        except Exception as exc:
            logger.warning(f"[AIKeyResolver] Lỗi gửi email cảnh báo key INVALID: {exc}")

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


class AIKeyResolver:
    """Bộ phân giải API Key đa vai trò cho Phase 1 BYOK & sẵn khe cắm Phase 2."""

    @staticmethod
    def resolve_parent_id_for_student(db: Session, student: models.User) -> Optional[str]:
        """Tìm `parent_id` sở hữu học sinh: ưu tiên `owner_parent_id`, fallback `ParentStudentLink`."""
        owner_id = getattr(student, "owner_parent_id", None)
        if owner_id:
            return owner_id

        link = (
            db.query(models.ParentStudentLink)
            .filter(models.ParentStudentLink.student_id == student.id)
            .order_by(models.ParentStudentLink.created_at.asc())
            .first()
        )
        return link.parent_id if link else None

    @staticmethod
    def _resolve_managed_subscription_key(student: models.User) -> Optional[ResolvedKeyContext]:
        """
        Khe cắm Phase 2 cho gói trả phí PLUS/PRO:
        Nếu tương lai `User` có `subscription_tier` thuộc `('PLUS', 'PRO')` và hệ thống có
        `MANAGED_AI_API_KEY`, dùng key managed của nền tảng thay vì yêu cầu BYOK.
        """
        tier = (getattr(student, "subscription_tier", None) or "").strip().upper()
        managed_key = (os.getenv("MANAGED_AI_API_KEY") or "").strip()
        if tier in ("PLUS", "PRO") and managed_key:
            return ResolvedKeyContext(
                api_key=managed_key,
                source="MANAGED_PLUS_PRO",
                student_id=student.id,
            )
        return None

    @classmethod
    def _build_candidates_for_parent(
        cls,
        db: Session,
        parent_id: str,
        assigned_api_key_id: Optional[str] = None,
    ) -> tuple[list[KeyCandidate], int, int]:
        """
        Trả về `(active_candidates, invalid_count, quota_exceeded_count)` theo thứ tự ưu tiên:
          1. `assigned_api_key_id` (nếu `status == 'ACTIVE'`)
          2. Key `is_default == True` (nếu `status == 'ACTIVE'`)
          3. Các key `ACTIVE` khác trong kho phụ huynh
        Các key bị `INVALID` không bao giờ được chọn.
        Các key có `status == 'QUOTA_EXCEEDED'` được đếm để phân biệt `ERR_BYOK_QUOTA_EXCEEDED` vs `ERR_NO_API_KEY`.
        """
        all_keys: list[models.ParentApiKey] = (
            db.query(models.ParentApiKey)
            .filter(models.ParentApiKey.parent_id == parent_id)
            .order_by(
                models.ParentApiKey.is_default.desc(),
                models.ParentApiKey.created_at.asc(),
            )
            .all()
        )
        if not all_keys:
            return [], 0, 0

        invalid_count = sum(1 for k in all_keys if k.status == "INVALID")
        quota_count = sum(1 for k in all_keys if k.status == "QUOTA_EXCEEDED")

        # Xây danh sách thứ tự ưu tiên
        ordered_orm: list[models.ParentApiKey] = []
        seen_ids: set[str] = set()

        def _append_if_usable(k: Optional[models.ParentApiKey]) -> None:
            if k is None or k.id in seen_ids:
                return
            if k.status == "ACTIVE":
                ordered_orm.append(k)
                seen_ids.add(k.id)

        if assigned_api_key_id:
            assigned_row = next((k for k in all_keys if k.id == assigned_api_key_id), None)
            _append_if_usable(assigned_row)

        default_row = next((k for k in all_keys if k.is_default), None)
        _append_if_usable(default_row)

        for k in all_keys:
            _append_if_usable(k)

        candidates: list[KeyCandidate] = []
        for k in ordered_orm:
            try:
                plain = decrypt_api_key(k.encrypted_api_key)
            except Exception as err:
                invalid_count += 1
                logger.error(
                    f"[AIKeyResolver] Không thể giải mã ParentApiKey id={k.id}: {sanitize_error_message(str(err))}"
                )
                continue
            candidates.append(
                KeyCandidate(
                    key_id=k.id,
                    parent_id=k.parent_id,
                    label=k.label,
                    key_masked=k.key_masked,
                    key_fingerprint=k.key_fingerprint,
                    status=k.status,
                    is_default=bool(k.is_default),
                    plain_api_key=plain,
                )
            )

        return candidates, invalid_count, quota_count

    @classmethod
    def _resolve_from_parent_vault(
        cls,
        db: Session,
        parent_id: str,
        student: Optional[models.User] = None,
    ) -> ResolvedKeyContext:
        assigned_id = getattr(student, "assigned_api_key_id", None) if student else None
        candidates, invalid_count, quota_count = cls._build_candidates_for_parent(
            db, parent_id=parent_id, assigned_api_key_id=assigned_id
        )

        if not candidates:
            if quota_count > 0:
                raise _msg_byok_quota_exceeded()
            if invalid_count > 0:
                raise _msg_byok_invalid(parent_notified=False)
            raise _msg_no_api_key()

        first = candidates[0]
        return ResolvedKeyContext(
            api_key=first.plain_api_key,
            source="BYOK_PARENT",
            key_id=first.key_id,
            key_fingerprint=first.key_fingerprint,
            parent_id=parent_id,
            student_id=student.id if student else None,
            candidates=candidates,
            tried_fingerprints={first.key_fingerprint},
        )

    @classmethod
    def resolve_for_student(cls, db: Session, student: models.User) -> ResolvedKeyContext:
        """Phân giải key cho học sinh (có check is_active, Phase 2 hook, và kho key phụ huynh)."""
        if getattr(student, "is_active", True) is False:
            raise ByokResolutionError(
                status_code=403,
                error_code="ACCOUNT_LOCKED",
                message="Tài khoản học tập của con đang được bố/mẹ tạm khóa.",
            )

        managed_ctx = cls._resolve_managed_subscription_key(student)
        if managed_ctx is not None:
            return managed_ctx

        parent_id = cls.resolve_parent_id_for_student(db, student)
        if not parent_id:
            raise _msg_no_api_key()

        return cls._resolve_from_parent_vault(db, parent_id=parent_id, student=student)

    @classmethod
    def resolve_for_monitor(cls, db: Session, parent_id: str) -> ResolvedKeyContext:
        """Phân giải key từ kho BYOK của chính phụ huynh (dùng cho AI Insights)."""
        return cls._resolve_from_parent_vault(db, parent_id=parent_id, student=None)

    @classmethod
    def resolve_for_admin(cls) -> ResolvedKeyContext:
        """Admin luôn dùng `GEMINI_API_KEY` hệ thống."""
        sys_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        if not sys_key:
            raise ByokResolutionError(
                status_code=500,
                error_code="ERR_SYSTEM_KEY_MISSING",
                message="Chưa cấu hình GEMINI_API_KEY hệ thống.",
            )
        return ResolvedKeyContext(api_key=sys_key, source="SYSTEM_ADMIN")

    @classmethod
    def resolve_for_guest(cls) -> ResolvedKeyContext:
        """Guest (/try) dùng `GEMINI_API_KEY` hệ thống."""
        sys_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        if not sys_key:
            raise ByokResolutionError(
                status_code=500,
                error_code="ERR_SYSTEM_KEY_MISSING",
                message="Chưa cấu hình GEMINI_API_KEY hệ thống.",
            )
        return ResolvedKeyContext(api_key=sys_key, source="SYSTEM_GUEST")

    @classmethod
    def resolve_for_chat(
        cls,
        db: Session,
        current_user: Optional[dict],
        session_id: str,
        existing_session: Optional[models.Session] = None,
    ) -> ResolvedKeyContext:
        """
        Phân giải API Key cho luồng `/chat/orchestrator`:
        1. Nếu `current_user` là `STUDENT` nhưng `session_id` bắt đầu bằng `guest-` -> `403 BYOK_REQUIRED_FOR_STUDENT`.
        2. Nếu `current_user is None`:
           - `session_id.startswith("guest-")` hoặc `existing_session.user_id == "guest-user-id"` -> Guest (`GEMINI_API_KEY` hệ thống).
           - Nếu `existing_session` gắn với user thật -> phân giải theo user đó.
        3. Nếu `current_user` là `ADMIN` -> System key.
        4. Nếu `current_user` là `MONITOR` -> Kho key của chính phụ huynh.
        5. Nếu `current_user` là `STUDENT` -> Kho key phụ huynh sở hữu (kiểm tra `is_active`).
        """
        sid = session_id or ""
        if current_user is not None:
            role = (current_user.get("role") or "").upper()
            uid = current_user.get("id")

            if role == "STUDENT" and sid.startswith("guest-"):
                raise ByokResolutionError(
                    status_code=403,
                    error_code="BYOK_REQUIRED_FOR_STUDENT",
                    message="Tài khoản học sinh đã đăng nhập không được sử dụng chế độ Khách (Guest).",
                )

            if role == "ADMIN":
                return cls.resolve_for_admin()

            if role == "MONITOR":
                return cls.resolve_for_monitor(db, parent_id=uid)

            if role == "GUEST":
                return cls.resolve_for_guest()

            # STUDENT (hoặc role khác gắn user trong DB)
            student = db.query(models.User).filter(models.User.id == uid).first() if uid else None
            if not student:
                raise _msg_no_api_key()
            return cls.resolve_for_student(db, student)

        # current_user is None (chưa đăng nhập): chỉ cho phép chế độ Guest
        if sid.startswith("guest-") or (existing_session is not None and existing_session.user_id == "guest-user-id"):
            return cls.resolve_for_guest()

        raise ByokResolutionError(
            status_code=401,
            error_code="AUTHENTICATION_REQUIRED",
            message="Authentication required for this session",
        )

    @classmethod
    def resolve_optional_for_student(
        cls,
        db: Session,
        student_id: Optional[str],
    ) -> Optional[ResolvedKeyContext]:
        """
        Phân giải không ném exception dùng cho các luồng phụ (Bookmarks/Flashcard, Deduplication/Title, GET Insights):
        Trả về `None` nếu học sinh là Guest, chưa có phụ huynh hoặc chưa có key hợp lệ,
        giúp hệ thống fallback về heuristic mượt mà.
        """
        if not student_id or student_id == "guest-user-id":
            return None
        try:
            student = db.query(models.User).filter(models.User.id == student_id).first()
            if not student:
                return None
            return cls.resolve_for_student(db, student)
        except ByokResolutionError:
            return None
        except Exception as err:
            logger.debug(f"[AIKeyResolver] resolve_optional_for_student bỏ qua lỗi: {err}")
            return None

    @classmethod
    def resolve_optional_for_monitor(
        cls,
        db: Session,
        parent_id: Optional[str],
    ) -> Optional[ResolvedKeyContext]:
        """Phân giải không ném exception từ kho BYOK của Phụ huynh (trả None nếu chưa có key ACTIVE)."""
        if not parent_id:
            return None
        try:
            return cls.resolve_for_monitor(db, parent_id)
        except ByokResolutionError:
            return None
        except Exception as err:
            logger.debug(f"[AIKeyResolver] resolve_optional_for_monitor bỏ qua lỗi: {err}")
            return None

    @classmethod
    def execute_byok_with_fallback(
        cls,
        db: Session,
        key_context: Optional[ResolvedKeyContext],
        ai_call_fn,
        fallback_fn,
    ):
        """
        Thực thi `ai_call_fn(api_key)` với `key_context` (hỗ trợ 401/403 INVALID & 429 failover sang key khác).
        Nếu `key_context` là None hoặc tất cả key đều lỗi/hết quota, gọi `fallback_fn(reason)` an toàn.
        """
        from services.ai_gateway_service import is_auth_error, is_quota_error

        if key_context is None or not (key_context.api_key or "").strip():
            return fallback_fn("Chưa có Chìa khóa AI khả dụng của Phụ huynh.")

        effective_key = key_context.api_key
        max_attempts = max(1, len(key_context.candidates)) if key_context.source == "BYOK_PARENT" else 1
        last_reason = "Không thể kết nối Gemini API."

        for _ in range(max_attempts):
            try:
                return ai_call_fn(effective_key)
            except Exception as err:
                last_reason = str(err)
                if key_context.source == "BYOK_PARENT":
                    if is_auth_error(err):
                        cls.handle_auth_failure(db, key_context, last_reason)
                        break
                    if is_quota_error(err):
                        next_ctx = cls.failover_on_429(db, key_context, last_reason)
                        if next_ctx is not None:
                            effective_key = next_ctx.api_key
                            continue
                        break
                break

        return fallback_fn(last_reason)

    @classmethod
    def handle_auth_failure(
        cls,
        db: Session,
        key_context: Optional[ResolvedKeyContext],
        error_message: str = "",
    ) -> ByokResolutionError:
        """
        Xử lý khi Google trả về 401/403 đối với BYOK key đang dùng:
        - Cập nhật `ParentApiKey.status = "INVALID"`, `last_error_message`, `last_verified_at`.
        - Gửi email cảnh báo cho phụ huynh (có Redis cooldown theo `key_id`, non-blocking).
        - Trả về `ByokResolutionError(402, "ERR_BYOK_INVALID", ..., parent_notified=...)`.
        """
        if not key_context or key_context.source != "BYOK_PARENT" or not key_context.key_id:
            return _msg_byok_invalid(parent_notified=False)

        notified = False
        try:
            key_row = (
                db.query(models.ParentApiKey)
                .filter(models.ParentApiKey.id == key_context.key_id)
                .first()
            )
            if key_row:
                sanitized_err = sanitize_error_message(error_message or "401/403 Invalid or revoked API Key")[:500]
                key_row.status = "INVALID"
                key_row.last_verified_at = datetime.now(timezone.utc)
                key_row.last_error_message = sanitized_err
                db.commit()

                if _acquire_alert_cooldown(key_row.id):
                    parent = (
                        db.query(models.User)
                        .filter(models.User.id == key_row.parent_id)
                        .first()
                    )
                    if parent and parent.email:
                        parent_name = parent.username or parent.email.split("@")[0]
                        _send_parent_invalid_key_email_async(
                            parent_email=parent.email,
                            parent_name=parent_name,
                            key_label=key_row.label,
                            key_masked=key_row.key_masked,
                            error_detail=key_row.last_error_message or "",
                        )
                        notified = True
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            logger.error(f"[AIKeyResolver] Lỗi cập nhật trạng thái INVALID cho key {key_context.key_id}: {exc}")

        return _msg_byok_invalid(parent_notified=notified)

    @classmethod
    def failover_on_429(
        cls,
        db: Session,
        key_context: Optional[ResolvedKeyContext],
        error_message: str = "",
    ) -> Optional[ResolvedKeyContext]:
        """
        Xử lý khi Google trả về 429 RESOURCE_EXHAUSTED đối với BYOK key đang dùng:
        - Cập nhật `ParentApiKey.status = "QUOTA_EXCEEDED"` trong DB.
        - Đánh dấu `key_fingerprint` hiện tại đã thử.
        - Chọn key `ACTIVE` tiếp theo trong `candidates` có `key_fingerprint` KHÁC (không thử lặp cùng fingerprint).
        - Trả về `key_context` đã cập nhật nếu còn key dự phòng, hoặc `None` nếu đã hết key.
        """
        if not key_context or key_context.source != "BYOK_PARENT":
            return None

        if key_context.key_fingerprint:
            key_context.tried_fingerprints.add(key_context.key_fingerprint)

        if key_context.key_id:
            try:
                key_row = (
                    db.query(models.ParentApiKey)
                    .filter(models.ParentApiKey.id == key_context.key_id)
                    .first()
                )
                if key_row:
                    key_row.status = "QUOTA_EXCEEDED"
                    key_row.last_verified_at = datetime.now(timezone.utc)
                    key_row.last_error_message = sanitize_error_message(error_message or "429 RESOURCE_EXHAUSTED")[:500]
                    db.commit()
            except Exception as exc:
                try:
                    db.rollback()
                except Exception:
                    pass
                logger.error(f"[AIKeyResolver] Lỗi cập nhật QUOTA_EXCEEDED cho key {key_context.key_id}: {exc}")

        for cand in key_context.candidates:
            if cand.key_fingerprint in key_context.tried_fingerprints:
                continue
            if cand.status != "ACTIVE":
                continue

            key_context.tried_fingerprints.add(cand.key_fingerprint)
            key_context.api_key = cand.plain_api_key
            key_context.key_id = cand.key_id
            key_context.key_fingerprint = cand.key_fingerprint
            logger.info(
                f"[AIKeyResolver] Failover 429 sang key_id={cand.key_id} (label={cand.label}) cho parent={key_context.parent_id}"
            )
            return key_context

        return None
