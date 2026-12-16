"""
Migration script: Bổ sung các cột Thẻ Flashcard AI vào bảng problem_bookmarks.
Các cột được thêm (idempotent, IF NOT EXISTS):
  - problem_statement (TEXT)   : Đề bài toán sạch chuẩn hóa LaTeX do Gemini Flashcard đúc kết
  - key_takeaway      (TEXT)   : Bí kíp / công thức cốt lõi do Gemini Flashcard đúc kết
  - final_answer      (VARCHAR): Đáp số chốt cuối cùng
  - topic_tag         (VARCHAR): Nhãn chuyên đề/dạng toán

Cách chạy:
    cd backend
    python scripts/migrate_bookmark_flashcard.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from dotenv import load_dotenv
load_dotenv()

from sqlalchemy import text
from database import engine


def ensure_bookmark_flashcard_columns() -> None:
    """Đảm bảo 4 cột Flashcard tồn tại trên bảng problem_bookmarks (an toàn cả PostgreSQL & SQLite)."""
    dialect = engine.dialect.name
    columns_to_add = [
        ("problem_statement", "TEXT"),
        ("key_takeaway", "TEXT"),
        ("final_answer", "VARCHAR"),
        ("topic_tag", "VARCHAR"),
    ]
    with engine.begin() as conn:
        if dialect == "postgresql":
            for col_name, col_type in columns_to_add:
                conn.execute(
                    text(f"ALTER TABLE problem_bookmarks ADD COLUMN IF NOT EXISTS {col_name} {col_type};")
                )
        else:
            existing = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(problem_bookmarks);")).fetchall()
            }
            for col_name, col_type in columns_to_add:
                if col_name not in existing:
                    conn.execute(
                        text(f"ALTER TABLE problem_bookmarks ADD COLUMN {col_name} {col_type};")
                    )


def run_migration() -> None:
    print("=" * 60)
    print("[START] Migration: Flashcard AI columns on problem_bookmarks")
    print("=" * 60)
    ensure_bookmark_flashcard_columns()
    print("[SUCCESS] Đã đảm bảo đầy đủ các cột problem_statement, key_takeaway, final_answer, topic_tag!")


if __name__ == "__main__":
    run_migration()
