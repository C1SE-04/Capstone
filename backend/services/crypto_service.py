"""
Phase 1 BYOK: Dịch vụ Mã hóa & Băm Google Gemini API Key (Fernet AES-128-CBC + HMAC-SHA256).
=========================================================================================
- Đọc khóa mã hóa từ biến môi trường `API_KEY_ENCRYPTION_SECRET`.
- Nếu `API_KEY_ENCRYPTION_SECRET` chưa cấu hình:
  + Trong môi trường production (`ENVIRONMENT=production`): fail-fast nếu thiếu cả `SECRET_KEY`
    (và cảnh báo rõ nếu thiếu `API_KEY_ENCRYPTION_SECRET`).
  + Trong dev/test: dẫn xuất deterministically từ `SECRET_KEY` qua PBKDF2-HMAC-SHA256 kèm warning log.
- Tuyệt đối không ghi raw API Key vào log hoặc exception.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from functools import lru_cache
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger("crypto_service")

_PBKDF2_SALT = b"SocraticKid::Phase1::BYOK::FernetKey::v1"
_PBKDF2_ITERATIONS = 100_000
_MIN_GEMINI_KEY_LENGTH = 20
_DEV_FALLBACK_SEED = "socratickid-dev-local-fallback-seed-do-not-use-in-prod"
_warned_missing_secret = False


def _derive_fernet_key_from_secret(secret: str) -> bytes:
    """Dẫn xuất khóa Fernet 32-byte URL-safe base64 từ chuỗi bí mật bất kỳ bằng PBKDF2-HMAC-SHA256."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_PBKDF2_SALT,
        iterations=_PBKDF2_ITERATIONS,
    )
    raw_key = kdf.derive(secret.encode("utf-8"))
    return base64.urlsafe_b64encode(raw_key)


def _normalize_to_fernet_key(secret: str) -> bytes:
    """
    Nếu `secret` đã là Fernet key URL-safe base64 32-byte hợp lệ thì dùng trực tiếp;
    ngược lại dẫn xuất chuẩn qua PBKDF2.
    """
    candidate = secret.strip().encode("utf-8")
    try:
        decoded = base64.urlsafe_b64decode(candidate)
        if len(decoded) == 32:
            # Kiểm tra khởi tạo Fernet hợp lệ
            Fernet(candidate)
            return candidate
    except Exception:
        pass
    return _derive_fernet_key_from_secret(secret.strip())


@lru_cache(maxsize=4)
def _cached_fernet(secret_value: str, is_derived: bool) -> Fernet:
    if is_derived:
        key_bytes = _derive_fernet_key_from_secret(secret_value)
    else:
        key_bytes = _normalize_to_fernet_key(secret_value)
    return Fernet(key_bytes)


def _get_fernet() -> Fernet:
    """Lấy Fernet instance theo cấu hình môi trường hiện hành."""
    global _warned_missing_secret

    enc_secret = (os.getenv("API_KEY_ENCRYPTION_SECRET") or "").strip()
    if enc_secret:
        return _cached_fernet(enc_secret, False)

    env_name = (os.getenv("ENVIRONMENT") or os.getenv("ENV") or "").strip().lower()
    app_secret = (os.getenv("SECRET_KEY") or "").strip()

    if env_name == "production" and not app_secret:
        raise RuntimeError(
            "CRITICAL: ENVIRONMENT=production nhưng thiếu cả API_KEY_ENCRYPTION_SECRET và SECRET_KEY."
        )

    if app_secret:
        if not _warned_missing_secret:
            logger.warning(
                "[CryptoService] ⚠️ API_KEY_ENCRYPTION_SECRET chưa được thiết lập. "
                "Đang dẫn xuất khóa Fernet từ SECRET_KEY qua PBKDF2 (hãy thiết lập API_KEY_ENCRYPTION_SECRET cho production)."
            )
            _warned_missing_secret = True
        return _cached_fernet(app_secret, True)

    if not _warned_missing_secret:
        logger.warning(
            "[CryptoService] ⚠️ Thiếu cả API_KEY_ENCRYPTION_SECRET và SECRET_KEY trong môi trường dev. "
            "Đang dùng khóa phát triển tạm thời."
        )
        _warned_missing_secret = True
    return _cached_fernet(_DEV_FALLBACK_SEED, True)


def validate_gemini_key_format(plain_key: str) -> str:
    """
    Làm sạch và kiểm tra sơ bộ định dạng Google Gemini API Key:
    - Strip whitespace đầu/cuối.
    - Không rỗng, không chứa khoảng trắng/xuống dòng bên trong, độ dài tối thiểu 20 ký tự.
    """
    if not isinstance(plain_key, str):
        raise ValueError("API Key phải là chuỗi ký tự hợp lệ.")

    cleaned = plain_key.strip()
    if not cleaned:
        raise ValueError("API Key không được để trống.")

    if any(ch.isspace() for ch in cleaned):
        raise ValueError("API Key không được chứa khoảng trắng hoặc ký tự xuống dòng.")

    if len(cleaned) < _MIN_GEMINI_KEY_LENGTH:
        raise ValueError(
            f"API Key không hợp lệ (độ dài tối thiểu {_MIN_GEMINI_KEY_LENGTH} ký tự)."
        )

    return cleaned


def encrypt_api_key(plain_key: str) -> str:
    """Mã hóa API Key bằng Fernet (AES-128-CBC + HMAC-SHA256), trả về ciphertext UTF-8."""
    cleaned = validate_gemini_key_format(plain_key)
    fernet = _get_fernet()
    token = fernet.encrypt(cleaned.encode("utf-8"))
    return token.decode("utf-8")


def decrypt_api_key(cipher_text: str) -> str:
    """Giải mã ciphertext Fernet thành API Key gốc."""
    if not cipher_text or not isinstance(cipher_text, str):
        raise ValueError("Ciphertext API Key không hợp lệ.")
    fernet = _get_fernet()
    try:
        plain_bytes = fernet.decrypt(cipher_text.strip().encode("utf-8"))
        return plain_bytes.decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Không thể giải mã API Key (sai khóa mã hóa hoặc dữ liệu bị hỏng).") from exc


def mask_api_key(plain_key: str) -> str:
    """
    Che mờ phần giữa API Key để hiển thị an toàn cho người dùng.
    - Ví dụ: "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz12x9Qw" -> "AIzaSy••••••x9Qw"
    - Nếu độ dài <= 10: trả "AI••••••" (hoặc 2 ký tự đầu + "••••••").
    """
    if not plain_key or not isinstance(plain_key, str):
        return "AI••••••"
    cleaned = plain_key.strip()
    if len(cleaned) <= 10:
        prefix = cleaned[:2] if len(cleaned) >= 2 else "AI"
        return f"{prefix}••••••"
    return f"{cleaned[:6]}••••••{cleaned[-4:]}"


def fingerprint_api_key(plain_key: str, parent_id: Optional[str] = None) -> str:
    """
    Tính SHA-256 hex digest (64 ký tự) của `plain_key.strip()`.
    Lưu ý: Không trộn `parent_id` vào hash để:
    - Phát hiện cùng một key được nhập lại nhiều lần trong kho phụ huynh (`is_shared_key`),
    - Cho phép failover bỏ qua các bản ghi khác ID nhưng trùng `key_fingerprint`.
    """
    if not plain_key or not isinstance(plain_key, str):
        raise ValueError("API Key không hợp lệ để tạo fingerprint.")
    cleaned = plain_key.strip()
    if not cleaned:
        raise ValueError("API Key rỗng không thể tạo fingerprint.")
    _ = parent_id  # giữ tham số tùy chọn theo contract
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
