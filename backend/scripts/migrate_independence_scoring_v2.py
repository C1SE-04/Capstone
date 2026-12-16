"""
Migration script (idempotent) cho Independence Scoring V2 (R1-R5):
- Bổ sung 4 cột vào bảng `session_stats`:
  `step_wrong_count`, `accumulated_step_penalty`, `last_teaching_mode`, `problem_started_at`
- Bổ sung 5 cột vào bảng `independence_scores`:
  `solving_time_seconds`, `time_penalty`, `step_penalty`, `reveal_penalty`, `is_reveal`

Chạy:
    cd backend
    .\\venv\\Scripts\\python.exe scripts/migrate_independence_scoring_v2.py
"""

import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import inspect, text
from database import engine

SESSION_STATS_COLUMNS = [
    ("step_wrong_count", "INTEGER DEFAULT 0 NOT NULL"),
    ("accumulated_step_penalty", "INTEGER DEFAULT 0 NOT NULL"),
    ("last_teaching_mode", "VARCHAR(32) DEFAULT 'socratic' NOT NULL"),
    ("problem_started_at", "TIMESTAMPTZ"),
]

INDEPENDENCE_SCORES_COLUMNS = [
    ("solving_time_seconds", "INTEGER DEFAULT 0 NOT NULL"),
    ("time_penalty", "INTEGER DEFAULT 0 NOT NULL"),
    ("step_penalty", "INTEGER DEFAULT 0 NOT NULL"),
    ("reveal_penalty", "INTEGER DEFAULT 0 NOT NULL"),
    ("is_reveal", "BOOLEAN DEFAULT FALSE NOT NULL"),
]


def ensure_independence_v2_columns() -> None:
    """Đảm bảo 9 cột Independence Scoring V2 tồn tại trên session_stats và independence_scores (PostgreSQL & SQLite)."""
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if dialect == "postgresql":
            for col_name, col_def in SESSION_STATS_COLUMNS:
                conn.execute(
                    text(f"ALTER TABLE session_stats ADD COLUMN IF NOT EXISTS {col_name} {col_def};")
                )
            for col_name, col_def in INDEPENDENCE_SCORES_COLUMNS:
                conn.execute(
                    text(f"ALTER TABLE independence_scores ADD COLUMN IF NOT EXISTS {col_name} {col_def};")
                )
        else:
            existing_ss = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(session_stats);")).fetchall()
            }
            for col_name, col_def in SESSION_STATS_COLUMNS:
                if col_name not in existing_ss:
                    conn.execute(text(f"ALTER TABLE session_stats ADD COLUMN {col_name} {col_def};"))

            existing_ind = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(independence_scores);")).fetchall()
            }
            for col_name, col_def in INDEPENDENCE_SCORES_COLUMNS:
                if col_name not in existing_ind:
                    conn.execute(text(f"ALTER TABLE independence_scores ADD COLUMN {col_name} {col_def};"))


def run_migration():
    print("=" * 64)
    print("  Migration: Independence Scoring V2 (session_stats & independence_scores)")
    print("=" * 64)

    ensure_independence_v2_columns()

    inspector = inspect(engine)
    session_stats_cols = {c["name"] for c in inspector.get_columns("session_stats")}
    independence_cols = {c["name"] for c in inspector.get_columns("independence_scores")}

    for col_name, _ in SESSION_STATS_COLUMNS:
        assert col_name in session_stats_cols, (
            f"Lỗi: Không tìm thấy cột session_stats.{col_name} sau migration!"
        )

    for col_name, _ in INDEPENDENCE_SCORES_COLUMNS:
        assert col_name in independence_cols, (
            f"Lỗi: Không tìm thấy cột independence_scores.{col_name} sau migration!"
        )

    print("[SUCCESS] Migration Independence Scoring V2 hoàn tất và đã xác minh schema DB.")


if __name__ == "__main__":
    run_migration()
