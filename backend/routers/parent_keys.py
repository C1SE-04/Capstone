import json
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

import dependencies
import models
import schemas
from database import get_db
from redis_client import get_redis
from services.system_config_service import (
    API_KEY_GUIDE_CACHE_KEY,
    CACHE_TTL_SECONDS,
    DEFAULT_API_KEY_GUIDE_STEPS,
    get_system_settings,
)

try:
    from services.crypto_service import (
        decrypt_api_key,
        encrypt_api_key,
        fingerprint_api_key,
        mask_api_key,
        validate_gemini_key_format,
    )
except ImportError:  # pragma: no cover - fallback khi module được tạo song song
    decrypt_api_key = None
    encrypt_api_key = None
    fingerprint_api_key = None
    mask_api_key = None
    validate_gemini_key_format = None

try:
    from services.ai_gateway_service import AIGatewayService
except ImportError:  # pragma: no cover - fallback khi module được tạo song song
    AIGatewayService = None

try:
    from services.ai_gateway_service import sanitize_error_message as _imported_sanitize_error_message
except ImportError:  # pragma: no cover - fallback khi gateway chưa export helper
    _imported_sanitize_error_message = None


router = APIRouter(tags=["Parent API Keys & Guides"])


def _get_crypto_helpers():
    if (
        validate_gemini_key_format is not None
        and encrypt_api_key is not None
        and decrypt_api_key is not None
        and mask_api_key is not None
        and fingerprint_api_key is not None
    ):
        return (
            validate_gemini_key_format,
            encrypt_api_key,
            decrypt_api_key,
            mask_api_key,
            fingerprint_api_key,
        )
    from services.crypto_service import (
        decrypt_api_key as _dec,
        encrypt_api_key as _enc,
        fingerprint_api_key as _fp,
        mask_api_key as _mask,
        validate_gemini_key_format as _val,
    )
    return _val, _enc, _dec, _mask, _fp


def _get_ai_gateway():
    if AIGatewayService is not None:
        return AIGatewayService
    from services.ai_gateway_service import AIGatewayService as _GW
    return _GW


def _local_sanitize_error_message(message: Optional[str]) -> str:
    if not message:
        return ""
    text = str(message)
    text = re.sub(r"AIza[0-9A-Za-z_\-]{6,}", "AIza••••[REDACTED]", text)
    text = re.sub(
        r"(?:(?<=^)|(?<=[\s?&\"']))(key=|api_key=|x-goog-api-key\s*[=:]\s*)([^\s&\"'<>]+)",
        r"\1[REDACTED]",
        text,
        flags=re.IGNORECASE,
    )
    return text


def _sanitize_error_message(message: Optional[str], raw_key: Optional[str] = None) -> Optional[str]:
    if message is None:
        return None
    text = str(message)
    if _imported_sanitize_error_message is not None:
        text = _imported_sanitize_error_message(text)
    else:
        try:
            import services.ai_gateway_service as _gw_mod
            gw_fn = getattr(_gw_mod, "sanitize_error_message", None)
            if callable(gw_fn):
                text = gw_fn(text)
        except ImportError:
            pass

    if raw_key:
        cleaned_raw = raw_key.strip()
        if len(cleaned_raw) >= 8 and cleaned_raw in text:
            text = text.replace(cleaned_raw, "[REDACTED_API_KEY]")

    return _local_sanitize_error_message(text)


def _fetch_parent_students_context(
    parent_id: str,
    db: Session,
) -> tuple[Dict[str, List[schemas.ParentApiKeyAssignedStudent]], int]:
    """Lấy danh sách học sinh thuộc phụ huynh, nhóm theo assigned_api_key_id."""
    links = (
        db.query(models.ParentStudentLink)
        .filter(models.ParentStudentLink.parent_id == parent_id)
        .all()
    )
    nick_map = {l.student_id: l.student_nickname for l in links}
    linked_ids = list(nick_map.keys())

    if linked_ids:
        students = (
            db.query(models.User)
            .filter(
                models.User.role == "STUDENT",
                or_(
                    models.User.owner_parent_id == parent_id,
                    models.User.id.in_(linked_ids),
                ),
            )
            .all()
        )
    else:
        students = (
            db.query(models.User)
            .filter(
                models.User.role == "STUDENT",
                models.User.owner_parent_id == parent_id,
            )
            .all()
        )

    by_key: Dict[str, List[schemas.ParentApiKeyAssignedStudent]] = defaultdict(list)
    for student in students:
        if student.assigned_api_key_id:
            by_key[student.assigned_api_key_id].append(
                schemas.ParentApiKeyAssignedStudent(
                    student_id=student.id,
                    username=student.username,
                    nickname=nick_map.get(student.id),
                )
            )
    return by_key, len(students)


def _serialize_parent_keys(
    keys: List[models.ParentApiKey],
    parent_id: str,
    db: Session,
) -> List[schemas.ParentApiKeyResponse]:
    if not keys:
        return []

    by_key, _ = _fetch_parent_students_context(parent_id, db)
    fp_counts = Counter(k.key_fingerprint for k in keys if k.key_fingerprint)

    items: List[schemas.ParentApiKeyResponse] = []
    for k in keys:
        assigned = by_key.get(k.id, [])
        is_shared = (fp_counts.get(k.key_fingerprint, 0) > 1) or (len(assigned) > 1)
        items.append(
            schemas.ParentApiKeyResponse(
                id=k.id,
                label=k.label,
                key_masked=k.key_masked,
                key_fingerprint=k.key_fingerprint,
                is_default=bool(k.is_default),
                status=k.status,
                last_verified_at=k.last_verified_at,
                last_error_message=_sanitize_error_message(k.last_error_message),
                is_shared_key=is_shared,
                assigned_students=assigned,
                created_at=k.created_at,
                updated_at=k.updated_at,
            )
        )
    return items


def _serialize_single_parent_key(
    key_obj: models.ParentApiKey,
    parent_id: str,
    db: Session,
) -> schemas.ParentApiKeyResponse:
    all_keys = (
        db.query(models.ParentApiKey)
        .filter(models.ParentApiKey.parent_id == parent_id)
        .all()
    )
    for item in _serialize_parent_keys(all_keys, parent_id, db):
        if item.id == key_obj.id:
            return item
    # Fallback trực tiếp nếu vừa commit
    return schemas.ParentApiKeyResponse(
        id=key_obj.id,
        label=key_obj.label,
        key_masked=key_obj.key_masked,
        key_fingerprint=key_obj.key_fingerprint,
        is_default=bool(key_obj.is_default),
        status=key_obj.status,
        last_verified_at=key_obj.last_verified_at,
        last_error_message=_sanitize_error_message(key_obj.last_error_message),
        is_shared_key=False,
        assigned_students=[],
        created_at=key_obj.created_at,
        updated_at=key_obj.updated_at,
    )


def _validate_and_verify_new_key(raw_key: str) -> tuple[str, str, Optional[str]]:
    """
    Validate format và Test-on-Save với AIGatewayService.verify_api_key.
    Trả về (clean_key, status, error_message).
    """
    validate_fn, _, _, _, _ = _get_crypto_helpers()
    try:
        clean_key = validate_fn(raw_key)
    except ValueError as err:
        safe_val_err = (_sanitize_error_message(str(err), raw_key=raw_key) or "").strip()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error_code": "INVALID_API_KEY_FORMAT",
                "message": safe_val_err or "Định dạng API Key không hợp lệ.",
            },
        )

    try:
        preferred_model = (get_system_settings().get("primary_model") or "").strip() or "gemini-3.5-flash-lite"
    except Exception:
        preferred_model = "gemini-3.5-flash-lite"

    gateway = _get_ai_gateway()
    ok, error_code, error_message = gateway.verify_api_key(clean_key, model_name=preferred_model)

    if ok:
        return clean_key, "ACTIVE", None

    safe_err_msg = (_sanitize_error_message(error_message, raw_key=clean_key) or "").strip()

    if error_code == "ERR_BYOK_QUOTA_EXCEEDED":
        return (
            clean_key,
            "QUOTA_EXCEEDED",
            safe_err_msg or "API Key hợp lệ nhưng hiện đang hết lượt miễn phí trong ngày.",
        )

    if error_code == "ERR_BYOK_INVALID":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error_code": "ERR_BYOK_INVALID",
                "message": safe_err_msg
                or "Chìa khóa AI không hợp lệ hoặc đã bị thu hồi. Vui lòng kiểm tra lại trên Google AI Studio.",
            },
        )

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "error_code": error_code or "ERR_BYOK_VERIFY_FAILED",
            "message": safe_err_msg
            or "Không thể kết nối Google AI để kiểm tra Chìa khóa AI lúc này. Vui lòng thử lại sau.",
        },
    )


@router.get("/parent/api-keys", response_model=schemas.ParentApiKeyListResponse)
def list_parent_api_keys(
    current_user: dict = Depends(dependencies.require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Lấy danh sách Google API Key trong kho gia đình của Phụ huynh.
    Tuyệt đối KHÔNG bao giờ trả về key gốc hoặc key giải mã.
    """
    parent_id = current_user["id"]
    keys = (
        db.query(models.ParentApiKey)
        .filter(models.ParentApiKey.parent_id == parent_id)
        .order_by(models.ParentApiKey.is_default.desc(), models.ParentApiKey.created_at.desc())
        .all()
    )
    items = _serialize_parent_keys(keys, parent_id, db)
    return schemas.ParentApiKeyListResponse(items=items, total=len(items))


@router.post(
    "/parent/api-keys",
    response_model=schemas.ParentApiKeyResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_parent_api_key(
    payload: schemas.ParentApiKeyCreateRequest,
    current_user: dict = Depends(dependencies.require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Thêm Google API Key mới vào kho gia đình:
    - Không chặn nhập trùng key (trả is_shared_key=True nếu trùng fingerprint).
    - Test-on-Save qua AIGatewayService.verify_api_key (từ chối 401/403).
    - Mã hóa Fernet trước khi lưu DB.
    - Key đầu tiên tự động đặt is_default=True.
    """
    parent_id = current_user["id"]
    clean_label = (payload.label or "").strip()
    if not clean_label:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Tên gợi nhớ cho Chìa khóa AI không được để trống.",
        )

    clean_key, key_status, last_error = _validate_and_verify_new_key(payload.api_key)
    _, encrypt_fn, _, mask_fn, fp_fn = _get_crypto_helpers()

    encrypted_key = encrypt_fn(clean_key)
    masked_key = mask_fn(clean_key)
    key_fp = fp_fn(clean_key)

    existing_keys = (
        db.query(models.ParentApiKey)
        .filter(models.ParentApiKey.parent_id == parent_id)
        .all()
    )
    if not existing_keys:
        should_be_default = True
    elif payload.is_default is True:
        should_be_default = True
        db.query(models.ParentApiKey).filter(
            models.ParentApiKey.parent_id == parent_id,
            models.ParentApiKey.is_default.is_(True),
        ).update({"is_default": False}, synchronize_session=False)
    else:
        should_be_default = False

    now = datetime.now(timezone.utc)
    new_key = models.ParentApiKey(
        id=uuid.uuid4().hex,
        parent_id=parent_id,
        label=clean_label,
        encrypted_api_key=encrypted_key,
        key_masked=masked_key,
        key_fingerprint=key_fp,
        is_default=should_be_default,
        status=key_status,
        last_verified_at=now,
        last_error_message=last_error,
    )
    db.add(new_key)
    db.commit()
    db.refresh(new_key)

    return _serialize_single_parent_key(new_key, parent_id, db)


@router.post("/parent/api-keys/{key_id}/verify", response_model=schemas.ParentApiKeyVerifyResponse)
def verify_parent_api_key(
    key_id: str,
    current_user: dict = Depends(dependencies.require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """Kiểm tra lại kết nối trực tiếp tới Google Gemini cho 1 API Key trong kho."""
    parent_id = current_user["id"]
    key_obj = (
        db.query(models.ParentApiKey)
        .filter(
            models.ParentApiKey.id == key_id,
            models.ParentApiKey.parent_id == parent_id,
        )
        .first()
    )
    if not key_obj:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy Chìa khóa AI trong kho gia đình.",
        )

    _, _, decrypt_fn, _, _ = _get_crypto_helpers()
    now = datetime.now(timezone.utc)

    try:
        plain_key = decrypt_fn(key_obj.encrypted_api_key)
    except Exception:
        key_obj.status = "INVALID"
        key_obj.last_verified_at = now
        key_obj.last_error_message = "Không thể giải mã API Key. Vui lòng cập nhật lại key mới."
        db.commit()
        return schemas.ParentApiKeyVerifyResponse(
            success=False,
            key_id=key_obj.id,
            status=key_obj.status,
            message=key_obj.last_error_message,
            last_verified_at=key_obj.last_verified_at,
        )

    try:
        preferred_model = (get_system_settings().get("primary_model") or "").strip() or "gemini-3.5-flash-lite"
    except Exception:
        preferred_model = "gemini-3.5-flash-lite"

    gateway = _get_ai_gateway()
    ok, error_code, error_message = gateway.verify_api_key(plain_key, model_name=preferred_model)

    safe_err_msg = (_sanitize_error_message(error_message, raw_key=plain_key) or "").strip()

    if ok:
        key_obj.status = "ACTIVE"
        key_obj.last_verified_at = now
        key_obj.last_error_message = None
        message = "Chìa khóa AI đang hoạt động tốt!"
    elif error_code == "ERR_BYOK_QUOTA_EXCEEDED":
        key_obj.status = "QUOTA_EXCEEDED"
        key_obj.last_verified_at = now
        key_obj.last_error_message = safe_err_msg or "Chìa khóa AI đã hết lượt miễn phí trong ngày."
        message = key_obj.last_error_message
    elif error_code == "ERR_BYOK_INVALID":
        key_obj.status = "INVALID"
        key_obj.last_verified_at = now
        key_obj.last_error_message = safe_err_msg or "Chìa khóa AI không hợp lệ hoặc đã bị thu hồi."
        message = key_obj.last_error_message
    else:
        # Lỗi kiểm tra tạm thời (VD: ERR_BYOK_VERIFY_FAILED / timeout mạng): giữ nguyên trạng thái trước đó
        key_obj.last_verified_at = now
        key_obj.last_error_message = (
            safe_err_msg or "Không thể kiểm tra kết nối tới Google AI lúc này. Vui lòng thử lại sau."
        )
        message = key_obj.last_error_message

    db.commit()
    db.refresh(key_obj)

    return schemas.ParentApiKeyVerifyResponse(
        success=ok,
        key_id=key_obj.id,
        status=key_obj.status,
        message=message,
        last_verified_at=key_obj.last_verified_at,
    )


@router.put("/parent/api-keys/{key_id}", response_model=schemas.ParentApiKeyResponse)
def update_parent_api_key(
    key_id: str,
    payload: schemas.ParentApiKeyUpdateRequest,
    current_user: dict = Depends(dependencies.require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """Cập nhật nhãn, thay thế Google API Key mới (có Test-on-Save) hoặc đặt làm mặc định."""
    parent_id = current_user["id"]
    key_obj = (
        db.query(models.ParentApiKey)
        .filter(
            models.ParentApiKey.id == key_id,
            models.ParentApiKey.parent_id == parent_id,
        )
        .first()
    )
    if not key_obj:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy Chìa khóa AI trong kho gia đình.",
        )

    fields_set = payload.model_fields_set

    if "label" in fields_set and payload.label is not None:
        clean_label = payload.label.strip()
        if not clean_label:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tên gợi nhớ cho Chìa khóa AI không được để trống.",
            )
        key_obj.label = clean_label

    if "api_key" in fields_set and payload.api_key is not None:
        clean_key, key_status, last_error = _validate_and_verify_new_key(payload.api_key)
        _, encrypt_fn, _, mask_fn, fp_fn = _get_crypto_helpers()
        key_obj.encrypted_api_key = encrypt_fn(clean_key)
        key_obj.key_masked = mask_fn(clean_key)
        key_obj.key_fingerprint = fp_fn(clean_key)
        key_obj.status = key_status
        key_obj.last_verified_at = datetime.now(timezone.utc)
        key_obj.last_error_message = last_error

    if "is_default" in fields_set and payload.is_default is True:
        db.query(models.ParentApiKey).filter(
            models.ParentApiKey.parent_id == parent_id,
            models.ParentApiKey.id != key_id,
            models.ParentApiKey.is_default.is_(True),
        ).update({"is_default": False}, synchronize_session=False)
        key_obj.is_default = True

    db.commit()
    db.refresh(key_obj)

    return _serialize_single_parent_key(key_obj, parent_id, db)


@router.delete("/parent/api-keys/{key_id}")
def delete_parent_api_key(
    key_id: str,
    current_user: dict = Depends(dependencies.require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Xóa 1 API Key khỏi kho:
    - Gỡ gán (assigned_api_key_id = NULL) cho các học sinh đang trỏ tới key này.
    - Nếu xóa key mặc định, tự động đẩy 1 key ACTIVE khác (hoặc key còn lại mới nhất) lên làm mặc định.
    """
    parent_id = current_user["id"]
    key_obj = (
        db.query(models.ParentApiKey)
        .filter(
            models.ParentApiKey.id == key_id,
            models.ParentApiKey.parent_id == parent_id,
        )
        .first()
    )
    if not key_obj:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy Chìa khóa AI trong kho gia đình.",
        )

    was_default = bool(key_obj.is_default)

    # Gỡ gán cho học sinh đang trỏ tới key này
    db.query(models.User).filter(
        models.User.assigned_api_key_id == key_id
    ).update({"assigned_api_key_id": None}, synchronize_session=False)

    db.delete(key_obj)
    db.flush()

    if was_default:
        replacement = (
            db.query(models.ParentApiKey)
            .filter(
                models.ParentApiKey.parent_id == parent_id,
                models.ParentApiKey.status == "ACTIVE",
            )
            .order_by(models.ParentApiKey.created_at.desc())
            .first()
        )
        if not replacement:
            replacement = (
                db.query(models.ParentApiKey)
                .filter(models.ParentApiKey.parent_id == parent_id)
                .order_by(models.ParentApiKey.created_at.desc())
                .first()
            )
        if replacement:
            replacement.is_default = True

    db.commit()
    return {
        "success": True,
        "message": "Đã xóa Chìa khóa AI khỏi kho gia đình.",
        "deleted_key_id": key_id,
    }


@router.get("/guides/api-key", response_model=schemas.ApiKeyGuideResponse)
async def get_api_key_guide(
    current_user: dict = Depends(dependencies.require_role(["MONITOR", "ADMIN"])),
    db: Session = Depends(get_db),
):
    """
    Lấy nội dung hướng dẫn lấy Google API Key cho Phụ huynh (Video Cloudinary / YouTube + 4 bước text).
    Chỉ cho phép MONITOR và ADMIN (chặn STUDENT 403). Đọc từ Redis cache, fallback DB system_settings.
    """
    try:
        redis_client = await get_redis()
        if redis_client:
            cached_raw = await redis_client.get(API_KEY_GUIDE_CACHE_KEY)
            if cached_raw:
                parsed = json.loads(cached_raw) if isinstance(cached_raw, str) else cached_raw
                if isinstance(parsed, dict):
                    return schemas.ApiKeyGuideResponse(**parsed)
    except Exception:
        pass

    settings = get_system_settings(db)
    steps = settings.get("api_key_guide_steps")
    if not isinstance(steps, list) or len(steps) == 0:
        steps = list(DEFAULT_API_KEY_GUIDE_STEPS)

    guide_data = {
        "source": settings.get("api_key_guide_source") or "NONE",
        "video_url": settings.get("api_key_guide_video_url"),
        "video_public_id": settings.get("api_key_guide_video_public_id"),
        "thumbnail_url": settings.get("api_key_guide_thumbnail_url"),
        "ai_studio_url": settings.get("ai_studio_url") or "https://aistudio.google.com/apikey",
        "steps": steps,
        "updated_at": settings.get("last_updated_at"),
    }

    try:
        redis_client = await get_redis()
        if redis_client:
            await redis_client.set(
                API_KEY_GUIDE_CACHE_KEY,
                json.dumps(guide_data, ensure_ascii=False),
                ex=CACHE_TTL_SECONDS,
            )
    except Exception:
        pass

    return schemas.ApiKeyGuideResponse(**guide_data)
