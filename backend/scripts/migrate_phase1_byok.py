"""
Phase 1 BYOK Migration Script (Idempotent - Neon PostgreSQL & SQLite compatible)
================================================================================
Thay đổi schema phục vụ SocraticKid Phase 1:
  1. Tạo bảng `parent_api_keys` (không đặt UNIQUE cho `key_fingerprint`).
  2. Bổ sung vào `users`: `owner_parent_id`, `is_active`, `assigned_api_key_id` + index.
  3. Bổ sung vào `system_settings`: 6 cột cấu hình hướng dẫn lấy API Key (`api_key_guide_*`, `ai_studio_url`).
  4. Khởi tạo singleton row `'current'` trong `system_settings` nếu chưa có.
  5. Backfill `users.owner_parent_id` từ bảng `parent_student_links` hiện có.
  6. Hậu kiểm schema bằng `sqlalchemy.inspect(engine)`.

Chạy trực tiếp:
    cd d:\\Document\\Capstone\\backend
    .\\venv\\Scripts\\python.exe scripts\\migrate_phase1_byok.py
"""

import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import inspect, text
from database import engine

_DDL_PARENT_API_KEYS_PG = """
CREATE TABLE IF NOT EXISTS parent_api_keys (
    id                  VARCHAR         PRIMARY KEY,
    parent_id           VARCHAR         NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label               VARCHAR(100)    NOT NULL,
    encrypted_api_key   TEXT            NOT NULL,
    key_masked          VARCHAR(32)     NOT NULL,
    key_fingerprint     VARCHAR(64)     NOT NULL,
    is_default          BOOLEAN         NOT NULL DEFAULT FALSE,
    status              VARCHAR(24)     NOT NULL DEFAULT 'ACTIVE',
    last_verified_at    TIMESTAMPTZ,
    last_error_message  TEXT,
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ     NOT NULL DEFAULT now()
);
"""

_DDL_PARENT_API_KEYS_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_parent_api_keys_parent_id ON parent_api_keys (parent_id);",
    "CREATE INDEX IF NOT EXISTS ix_parent_api_keys_key_fingerprint ON parent_api_keys (key_fingerprint);",
    "CREATE INDEX IF NOT EXISTS ix_parent_api_keys_parent_default ON parent_api_keys (parent_id, is_default);",
    "CREATE INDEX IF NOT EXISTS ix_parent_api_keys_parent_fp ON parent_api_keys (parent_id, key_fingerprint);",
]

_DDL_USERS_ALTER_PG = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_parent_id VARCHAR REFERENCES users(id) ON DELETE CASCADE;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS assigned_api_key_id VARCHAR REFERENCES parent_api_keys(id) ON DELETE SET NULL;",
    "CREATE INDEX IF NOT EXISTS ix_users_owner_parent_id ON users (owner_parent_id);",
]

_DDL_SYSTEM_SETTINGS_ALTER_PG = [
    "ALTER TABLE system_settings ADD COLUMN IF NOT EXISTS api_key_guide_source VARCHAR(20) NOT NULL DEFAULT 'NONE';",
    "ALTER TABLE system_settings ADD COLUMN IF NOT EXISTS api_key_guide_video_url TEXT;",
    "ALTER TABLE system_settings ADD COLUMN IF NOT EXISTS api_key_guide_video_public_id VARCHAR(255);",
    "ALTER TABLE system_settings ADD COLUMN IF NOT EXISTS api_key_guide_thumbnail_url TEXT;",
    "ALTER TABLE system_settings ADD COLUMN IF NOT EXISTS ai_studio_url VARCHAR(512) NOT NULL DEFAULT 'https://aistudio.google.com/apikey';",
    "ALTER TABLE system_settings ADD COLUMN IF NOT EXISTS api_key_guide_steps JSON;",
    "INSERT INTO system_settings (id) VALUES ('current') ON CONFLICT (id) DO NOTHING;",
]

_SQL_BACKFILL_OWNER_PARENT_PG = """
UPDATE users u
SET owner_parent_id = sub.parent_id
FROM (
    SELECT DISTINCT ON (student_id) student_id, parent_id
    FROM parent_student_links
    ORDER BY student_id, created_at ASC
) sub
WHERE u.id = sub.student_id
  AND u.role = 'STUDENT'
  AND u.owner_parent_id IS NULL
  AND sub.parent_id <> u.id;
"""

REQUIRED_USER_COLUMNS = ("owner_parent_id", "is_active", "assigned_api_key_id")
REQUIRED_PARENT_KEY_COLUMNS = (
    "id",
    "parent_id",
    "label",
    "encrypted_api_key",
    "key_masked",
    "key_fingerprint",
    "is_default",
    "status",
    "last_verified_at",
    "last_error_message",
    "created_at",
    "updated_at",
)
REQUIRED_GUIDE_COLUMNS = (
    "api_key_guide_source",
    "api_key_guide_video_url",
    "api_key_guide_video_public_id",
    "api_key_guide_thumbnail_url",
    "ai_studio_url",
    "api_key_guide_steps",
)


def ensure_phase1_byok_schema(target_engine=None) -> int:
    """
    Áp dụng schema Phase 1 BYOK một cách idempotent.
    Trả về số dòng học sinh đã được backfill `owner_parent_id`.
    """
    eng = target_engine or engine
    dialect = eng.dialect.name
    backfilled_count = 0

    with eng.begin() as conn:
        if dialect == "postgresql":
            conn.execute(text(_DDL_PARENT_API_KEYS_PG))
            for stmt in _DDL_PARENT_API_KEYS_INDEXES:
                conn.execute(text(stmt))
            for stmt in _DDL_USERS_ALTER_PG:
                conn.execute(text(stmt))
            for stmt in _DDL_SYSTEM_SETTINGS_ALTER_PG:
                conn.execute(text(stmt))

            # Kiểm tra bảng parent_student_links có tồn tại trước khi backfill
            has_links = conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = 'parent_student_links');"
                )
            ).scalar()
            if has_links:
                res = conn.execute(text(_SQL_BACKFILL_OWNER_PARENT_PG))
                backfilled_count = res.rowcount or 0
        else:
            # SQLite fallback cho test cô lập
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS parent_api_keys (
                        id VARCHAR PRIMARY KEY,
                        parent_id VARCHAR NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        label VARCHAR(100) NOT NULL,
                        encrypted_api_key TEXT NOT NULL,
                        key_masked VARCHAR(32) NOT NULL,
                        key_fingerprint VARCHAR(64) NOT NULL,
                        is_default BOOLEAN NOT NULL DEFAULT 0,
                        status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE',
                        last_verified_at DATETIME,
                        last_error_message TEXT,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                    );
                    """
                )
            )
            for stmt in _DDL_PARENT_API_KEYS_INDEXES:
                conn.execute(text(stmt))

            existing_user_cols = {
                row[1] for row in conn.execute(text("PRAGMA table_info(users);")).fetchall()
            }
            if "owner_parent_id" not in existing_user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN owner_parent_id VARCHAR REFERENCES users(id) ON DELETE CASCADE;")
                )
            if "is_active" not in existing_user_cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1;"))
            if "assigned_api_key_id" not in existing_user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN assigned_api_key_id VARCHAR REFERENCES parent_api_keys(id) ON DELETE SET NULL;")
                )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_owner_parent_id ON users (owner_parent_id);"))

            has_settings = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='system_settings';")
            ).fetchone()
            if has_settings:
                existing_settings_cols = {
                    row[1] for row in conn.execute(text("PRAGMA table_info(system_settings);")).fetchall()
                }
                sqlite_guide_cols = [
                    ("api_key_guide_source", "VARCHAR(20) NOT NULL DEFAULT 'NONE'"),
                    ("api_key_guide_video_url", "TEXT"),
                    ("api_key_guide_video_public_id", "VARCHAR(255)"),
                    ("api_key_guide_thumbnail_url", "TEXT"),
                    ("ai_studio_url", "VARCHAR(512) NOT NULL DEFAULT 'https://aistudio.google.com/apikey'"),
                    ("api_key_guide_steps", "JSON"),
                ]
                for col_name, col_def in sqlite_guide_cols:
                    if col_name not in existing_settings_cols:
                        conn.execute(text(f"ALTER TABLE system_settings ADD COLUMN {col_name} {col_def};"))
                conn.execute(text("INSERT OR IGNORE INTO system_settings (id) VALUES ('current');"))

            has_links = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='parent_student_links';")
            ).fetchone()
            if has_links:
                res = conn.execute(
                    text(
                        """
                        UPDATE users
                        SET owner_parent_id = (
                            SELECT psl.parent_id
                            FROM parent_student_links psl
                            WHERE psl.student_id = users.id
                              AND psl.parent_id <> users.id
                            ORDER BY psl.created_at ASC
                            LIMIT 1
                        )
                        WHERE role = 'STUDENT'
                          AND owner_parent_id IS NULL
                          AND EXISTS (
                              SELECT 1 FROM parent_student_links psl
                              WHERE psl.student_id = users.id
                                AND psl.parent_id <> users.id
                          );
                        """
                    )
                )
                backfilled_count = res.rowcount or 0

    return backfilled_count


def verify_phase1_byok_schema(target_engine=None) -> dict:
    """Hậu kiểm schema bằng sqlalchemy.inspect(engine)."""
    eng = target_engine or engine
    inspector = inspect(eng)
    tables = set(inspector.get_table_names())

    assert "parent_api_keys" in tables, "Thiếu bảng 'parent_api_keys' sau migration!"
    assert "users" in tables, "Thiếu bảng 'users'!"
    assert "system_settings" in tables, "Thiếu bảng 'system_settings'!"

    user_cols = {c["name"] for c in inspector.get_columns("users")}
    for col in REQUIRED_USER_COLUMNS:
        assert col in user_cols, f"Thiếu cột users.{col} sau migration!"

    parent_key_cols = {c["name"] for c in inspector.get_columns("parent_api_keys")}
    for col in REQUIRED_PARENT_KEY_COLUMNS:
        assert col in parent_key_cols, f"Thiếu cột parent_api_keys.{col} sau migration!"

    # Đảm bảo key_fingerprint KHÔNG có unique index hoặc unique constraint
    for idx in inspector.get_indexes("parent_api_keys"):
        if idx.get("unique") and "key_fingerprint" in (idx.get("column_names") or []):
            raise AssertionError("key_fingerprint trong parent_api_keys không được phép UNIQUE!")
    for uq in inspector.get_unique_constraints("parent_api_keys"):
        if "key_fingerprint" in (uq.get("column_names") or []):
            raise AssertionError("key_fingerprint trong parent_api_keys không được phép có unique constraint!")

    settings_cols = {c["name"] for c in inspector.get_columns("system_settings")}
    for col in REQUIRED_GUIDE_COLUMNS:
        assert col in settings_cols, f"Thiếu cột system_settings.{col} sau migration!"

    return {
        "parent_api_keys_columns": sorted(parent_key_cols),
        "users_added_columns": list(REQUIRED_USER_COLUMNS),
        "system_settings_guide_columns": list(REQUIRED_GUIDE_COLUMNS),
    }


def run_migration() -> None:
    print("=" * 68)
    print("  Phase 1 BYOK Migration: users, parent_api_keys, system_settings")
    print("=" * 68)

    backfilled = ensure_phase1_byok_schema(engine)
    print(f"[1/2] Schema DDL & Backfill hoàn tất (backfilled owner_parent_id: {backfilled} học sinh).")

    summary = verify_phase1_byok_schema(engine)
    print("[2/2] Hậu kiểm sqlalchemy.inspect(engine) thành công:")
    print(f"      - users columns added          : {summary['users_added_columns']}")
    print(f"      - parent_api_keys columns      : {summary['parent_api_keys_columns']}")
    print(f"      - system_settings guide columns: {summary['system_settings_guide_columns']}")
    print("[SUCCESS] Migration Phase 1 BYOK hoàn tất!")


if __name__ == "__main__":
    run_migration()
