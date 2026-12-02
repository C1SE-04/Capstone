# auth.py
import hashlib
import os
import pathlib
import secrets
import warnings
from datetime import datetime, timedelta
from dotenv import load_dotenv
from jose import jwt
from passlib.context import CryptContext

_env_path = pathlib.Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=_env_path)

_env_secret = os.getenv("SECRET_KEY", "").strip()
if not _env_secret:
    if os.getenv("ENVIRONMENT", "").strip().lower() == "production":
        raise RuntimeError(
            "Thiếu biến môi trường SECRET_KEY bắt buộc trong môi trường production."
        )
    warnings.warn(
        "[auth] Chưa cấu hình SECRET_KEY trong .env; dùng khóa tạm ngẫu nhiên cho phiên hiện tại.",
        RuntimeWarning,
    )
    _env_secret = secrets.token_urlsafe(32)

SECRET_KEY = _env_secret
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
REFRESH_TOKEN_EXPIRE_DAYS = 7

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

def create_refresh_token() -> str:
    return secrets.token_urlsafe(64)  # Tạo refresh token ngẫu nhiên 64 ký tự

def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()