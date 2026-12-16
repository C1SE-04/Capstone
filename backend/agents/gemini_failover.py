"""
Helper dùng chung cho các AI Agent (ngoài luồng Chat chính):
  - Đọc cặp (primary_model, backup_model) đồng bộ từ SystemConfigService -> .env -> mặc định.
  - Tự động failover 1 lần sang backup_model (mặc định gemini-3.8-flash) khi model chính lỗi,
    trừ lỗi xác thực API Key (401/403).
"""

import os
from typing import Callable, Optional, TypeVar

T = TypeVar("T")

_DEFAULT_BACKUP_MODEL = "gemini-3.8-flash"
_AUTH_ERROR_TERMS = (
    "unauthenticated",
    "permissiondenied",
    "api_key_invalid",
    "401",
    "403",
)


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


_EMERGENCY_LITE_MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")


def invoke_with_backup(
    primary_model: str,
    backup_model: Optional[str],
    feature_label: str,
    call_fn: Callable[[str], T],
) -> T:
    """Chạy call_fn(primary_model); nếu lỗi không phải 401/403 thì failover sang backup_model và tầng Lite khẩn cấp."""
    tried: set[str] = {primary_model}
    try:
        return call_fn(primary_model)
    except Exception as primary_err:
        err_lower = str(primary_err).lower()
        if any(term in err_lower for term in _AUTH_ERROR_TERMS):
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
            b_err_lower = str(backup_err).lower()
            if any(term in b_err_lower for term in _AUTH_ERROR_TERMS):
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
                    last_exc = em_err
            raise last_exc
