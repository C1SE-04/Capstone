"""
Helper dùng chung cho các AI Agent (ngoài luồng Chat chính):
  - Đọc cặp (primary_model, backup_model) đồng bộ từ SystemConfigService -> .env -> mặc định.
  - Tự động failover sang backup_model (mặc định gemini-3.8-flash) khi model chính lỗi,
    NHƯNG tuyệt đối không nuốt lỗi xác thực API Key (401/403) và propagate lỗi 429 đúng cách
    cho BYOK multi-key failover.
"""

import os
from typing import Callable, Optional, TypeVar

from services.ai_gateway_service import is_auth_error, is_quota_error

T = TypeVar("T")

_DEFAULT_BACKUP_MODEL = "gemini-3.8-flash"
_EMERGENCY_LITE_MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")


def resolve_agent_models(
    config_key: str,
    env_var: str,
    default_primary: str,
    default_backup: str = _DEFAULT_BACKUP_MODEL,
) -> tuple[str, Optional[str]]:
    """Trả về (primary_model, backup_model) theo thứ tự ưu tiên: DB/Redis -> env -> mặc định."""
    sys_config: Optional[dict] = None
    try:
        from services.system_config_service import get_system_settings
        sys_config = get_system_settings()
    except Exception:
        sys_config = None

    primary = (
        (sys_config.get(config_key) if isinstance(sys_config, dict) else None)
        or os.getenv(env_var)
        or os.getenv("GEMINI_MODEL")
        or default_primary
    )
    backup = (
        (sys_config.get("backup_model") if isinstance(sys_config, dict) else None)
        or os.getenv("GEMINI_BACKUP_MODEL")
        or default_backup
    )
    if not backup or backup == primary:
        return primary, None
    return primary, backup


def invoke_with_backup(
    primary_model: str,
    backup_model: Optional[str],
    feature_label: str,
    call_fn: Callable[[str], T],
    skip_model_fallback_on_429: bool = False,
) -> T:
    """
    Chạy `call_fn(primary_model)`:
    - Nếu lỗi xác thực 401/403 -> re-raise ngay (không thử model khác).
    - Nếu lỗi 429 và `skip_model_fallback_on_429=True` -> re-raise ngay để tầng BYOK đổi API Key khác.
    - Nếu lỗi 429 hoặc lỗi khác -> thử backup_model & tầng Lite khẩn cấp; nếu vẫn lỗi thì re-raise lỗi cuối
      (ưu tiên giữ nguyên ngoại lệ 429/401/403 nếu gặp phải).
    """
    tried: set[str] = {primary_model}
    try:
        return call_fn(primary_model)
    except Exception as primary_err:
        if is_auth_error(primary_err):
            raise
        if skip_model_fallback_on_429 and is_quota_error(primary_err):
            raise
        if not backup_model or backup_model == primary_model:
            raise

        print(
            f"[AI Failover - {feature_label}] {primary_model} gặp lỗi ({primary_err}); "
            f"chuyển mạch sang backup_model={backup_model}"
        )
        try:
            from middleware.gemini_telemetry import _is_429_exception
            from middleware.telemetry_middleware import push_failover_event
            push_failover_event(is_429=_is_429_exception(primary_err))
        except Exception:
            pass

        tried.add(backup_model)
        try:
            return call_fn(backup_model)
        except Exception as backup_err:
            if is_auth_error(backup_err):
                raise
            if skip_model_fallback_on_429 and is_quota_error(backup_err):
                raise
            last_exc: Exception = backup_err
            for emergency_model in _EMERGENCY_LITE_MODELS:
                if emergency_model in tried:
                    continue
                tried.add(emergency_model)
                print(
                    f"[AI Failover - {feature_label}] backup_model={backup_model} cũng lỗi ({backup_err}); "
                    f"cứu hộ khẩn cấp sang {emergency_model}"
                )
                try:
                    return call_fn(emergency_model)
                except Exception as em_err:
                    if is_auth_error(em_err):
                        raise
                    last_exc = em_err
            if is_quota_error(primary_err) and not is_quota_error(last_exc):
                raise primary_err
            raise last_exc
