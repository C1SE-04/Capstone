# database.py
import importlib.util
import logging
import os
import pathlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger(__name__)

# Cú pháp: postgresql://<username>:<password>@<host>:<port>/<db_name>
from dotenv import load_dotenv
_env_path = pathlib.Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=_env_path)

RAW_DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if not RAW_DATABASE_URL:
    raise RuntimeError(
        "Thiếu biến môi trường DATABASE_URL. Vui lòng cấu hình trong backend/.env hoặc environment."
    )

# SQLAlchemy 2.x mặc định dùng psycopg3 khi URL là "postgresql://".
# Ép sang psycopg2 để tương thích với psycopg2-binary trong requirements.txt.
DATABASE_URL = RAW_DATABASE_URL
if DATABASE_URL and DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

# Nâng pool_size=20, max_overflow=20, pool_timeout=30 để tránh tràn QueuePool khi 20+ học sinh truy cập đồng thời
engine = create_engine(
    DATABASE_URL,
    pool_size=20,
    max_overflow=20,
    pool_timeout=30,        # Tối đa 30s chờ lấy connection từ pool
    pool_pre_ping=True,     # Kiểm tra connection còn sống trước khi dùng
    connect_args={
        "connect_timeout": 10,  # Timeout kết nối TCP: 10 giây
    },
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _build_async_db_config(raw_url: str) -> tuple[str, dict]:
    """Chuyển đổi URL PostgreSQL sang driver asyncpg và xử lý tham số SSL tương thích Neon."""
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme
    if scheme in ("postgresql", "postgresql+psycopg2", "postgres"):
        scheme = "postgresql+asyncpg"

    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    connect_args: dict = {}
    filtered_pairs: list[tuple[str, str]] = []

    for k, v in query_pairs:
        kl = k.lower()
        if kl == "sslmode":
            if v.lower() in ("require", "verify-ca", "verify-full"):
                connect_args["ssl"] = "require"
            elif v.lower() == "disable":
                connect_args["ssl"] = False
        elif kl == "channel_binding":
            # asyncpg không hỗ trợ query param channel_binding của libpq/psycopg2
            continue
        elif kl == "connect_timeout":
            try:
                connect_args["timeout"] = int(v)
            except ValueError:
                pass
        else:
            filtered_pairs.append((k, v))

    if "timeout" not in connect_args:
        connect_args["timeout"] = 10

    async_url = urlunsplit(
        (scheme, parsed.netloc, parsed.path, urlencode(filtered_pairs), parsed.fragment)
    )
    return async_url, connect_args


ASYNC_DATABASE_URL, _async_connect_args = _build_async_db_config(RAW_DATABASE_URL)

if importlib.util.find_spec("asyncpg") is not None and importlib.util.find_spec("greenlet") is not None:
    try:
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

        async_engine = create_async_engine(
            ASYNC_DATABASE_URL,
            pool_size=20,
            max_overflow=20,
            pool_timeout=30,
            pool_pre_ping=True,
            connect_args=_async_connect_args,
        )

        AsyncSessionLocal = async_sessionmaker(
            bind=async_engine,
            class_=AsyncSession,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
    except ImportError as exc:
        logger.warning(
            "[database] Không thể khởi tạo async_engine (%s); bỏ qua async_engine.",
            exc,
        )
        async_engine = None
        AsyncSessionLocal = None
else:
    missing_pkgs = [
        pkg for pkg in ("asyncpg", "greenlet") if importlib.util.find_spec(pkg) is None
    ]
    logger.warning(
        "[database] Thiếu package %s trong môi trường Python hiện tại; "
        "bỏ qua khởi tạo async_engine (hãy cài 'pip install sqlalchemy[asyncio] asyncpg').",
        ", ".join(missing_pkgs),
    )
    async_engine = None
    AsyncSessionLocal = None

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


async def get_async_db():
    if AsyncSessionLocal is None:
        raise RuntimeError(
            "async_engine chưa khả dụng vì thiếu package 'asyncpg' hoặc 'greenlet'. Hãy cài 'pip install sqlalchemy[asyncio] asyncpg'."
        )
    async with AsyncSessionLocal() as db:
        yield db