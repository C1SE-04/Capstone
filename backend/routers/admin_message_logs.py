# routers/admin_message_logs.py
# US 10.4 (Task T10.4.7): Nhật ký Tin nhắn — hiển thị toàn bộ tin nhắn thực của học sinh
# kèm agent được chọn, lý do điều phối, và thông tin phụ huynh

from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import Optional
from datetime import date, datetime, timezone

import dependencies
from database import get_db
from schemas import (
    MessageLogItem,
    MessageLogListResponse,
    MessageLogStats,
    MessageLogConversationItem,
    MessageLogConversationResponse,
)

router = APIRouter(
    prefix="/api/admin",
    tags=["Admin - Nhật ký Tin nhắn"],
)

# ─────────────────────────────────────────────────────────────────────────────
# Helper: Build filter SQL fragments
# ─────────────────────────────────────────────────────────────────────────────

def _build_filters(
    agent: Optional[str],
    search: Optional[str],
    student_id: Optional[str],
    date_from: Optional[date],
    date_to: Optional[date],
) -> tuple[str, dict]:
    """Trả về (WHERE clause phụ, params dict) để inject vào query chính."""
    conditions = []
    params: dict = {}

    if agent and agent.strip():
        # Hỗ trợ cả "SCAFFOLDING", "SCAFFOLDING_AGENT" và "UNLOGGED" (tin cũ chưa có log)
        agent_val = agent.upper().strip()
        if agent_val in ("UNLOGGED", "NULL", "CHUA_LOG", "CHUA_GHI_LOG", "UNKNOWN_AGENT"):
            conditions.append("ol.target_agent IS NULL")
        else:
            if not agent_val.endswith("_AGENT"):
                agent_val += "_AGENT"
            conditions.append("ol.target_agent = :agent_filter")
            params["agent_filter"] = agent_val

    if search and search.strip():
        conditions.append("m.content ILIKE :search_kw")
        params["search_kw"] = f"%{search.strip()}%"

    if student_id and student_id.strip():
        conditions.append("u.id = :student_id")
        params["student_id"] = student_id.strip()

    if date_from:
        conditions.append("m.created_at >= :date_from")
        params["date_from"] = datetime(date_from.year, date_from.month, date_from.day, 0, 0, 0, tzinfo=timezone.utc)

    if date_to:
        conditions.append("m.created_at < :date_to_excl")
        # Lấy đến cuối ngày date_to
        params["date_to_excl"] = datetime(date_to.year, date_to.month, date_to.day + 1, 0, 0, 0, tzinfo=timezone.utc)

    where_extra = (" AND " + " AND ".join(conditions)) if conditions else ""
    return where_extra, params


# ─────────────────────────────────────────────────────────────────────────────
# BASE QUERY — messages JOIN sessions JOIN users LEFT JOIN LATERAL orchestrator_logs
# ─────────────────────────────────────────────────────────────────────────────

_BASE_SELECT = """
    SELECT
        m.id::text                 AS msg_id,
        m.content                  AS student_question,
        m.created_at               AS msg_time,
        u.id::text                 AS user_id,
        u.username                 AS student_name,
        u.email                    AS student_email,
        u.grade,
        s.id::text                 AS session_id,
        s.title                    AS session_title,
        ol.id::text                AS log_id,
        ol.target_agent,
        ol.reason                  AS routing_reason,
        ol.notify_parent
    FROM messages m
    JOIN sessions s   ON m.session_id = s.id
    JOIN users u      ON s.user_id = u.id
    LEFT JOIN LATERAL (
        SELECT id, target_agent, reason, notify_parent
        FROM orchestrator_logs ol2
        WHERE ol2.session_id = m.session_id
          AND ol2.user_query  = m.content
        ORDER BY ol2.created_at DESC
        LIMIT 1
    ) ol ON TRUE
    WHERE m.sender_type = 'USER'
      AND u.role = 'STUDENT'
"""


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/message-logs  — Danh sách tin nhắn có phân trang & filter
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/message-logs", response_model=MessageLogListResponse)
async def get_message_logs(
    page: int = Query(1, ge=1, description="Trang hiện tại (bắt đầu từ 1)"),
    page_size: int = Query(20, ge=5, le=100, description="Số dòng mỗi trang"),
    agent: Optional[str] = Query(None, description="Lọc theo agent: SCAFFOLDING | MISCONCEPTION | SAFETY | KNOWLEDGE_TRACING"),
    search: Optional[str] = Query(None, description="Tìm theo nội dung câu hỏi"),
    student_id: Optional[str] = Query(None, description="Lọc theo ID học sinh"),
    date_from: Optional[date] = Query(None, description="Từ ngày (YYYY-MM-DD)"),
    date_to: Optional[date] = Query(None, description="Đến ngày (YYYY-MM-DD)"),
    db: Session = Depends(get_db),
    _: dict = Depends(dependencies.require_role(["ADMIN"])),
):
    where_extra, params = _build_filters(agent, search, student_id, date_from, date_to)
    offset = (page - 1) * page_size

    # Fast path: khi không lọc theo agent, tránh LEFT JOIN LATERAL tương quan trên toàn bảng messages
    if not (agent and agent.strip()):
        count_sql = text(f"""
            SELECT COUNT(*)
            FROM messages m
            JOIN sessions s ON m.session_id = s.id
            JOIN users u    ON s.user_id = u.id
            WHERE m.sender_type = 'USER'
              AND u.role = 'STUDENT'
              {where_extra}
        """)
        total: int = db.execute(count_sql, params).scalar() or 0

        data_sql = text(f"""
            SELECT
                m.id::text        AS msg_id,
                m.content         AS student_question,
                m.created_at      AS msg_time,
                u.id::text        AS user_id,
                u.username        AS student_name,
                u.email           AS student_email,
                u.grade,
                s.id::text        AS session_id,
                s.title           AS session_title
            FROM messages m
            JOIN sessions s ON m.session_id = s.id
            JOIN users u    ON s.user_id = u.id
            WHERE m.sender_type = 'USER'
              AND u.role = 'STUDENT'
              {where_extra}
            ORDER BY m.created_at DESC
            OFFSET :offset LIMIT :page_size
        """)
        page_params = {**params, "offset": offset, "page_size": page_size}
        rows = db.execute(data_sql, page_params).mappings().all()

        # Batch-load orchestrator_logs chỉ cho tối đa 20 session_id của trang hiện tại
        log_map: dict[tuple[str, str], dict] = {}
        page_sids = list({str(r["session_id"]) for r in rows})
        if page_sids:
            logs_sql = text("""
                SELECT
                    ol.id::text AS log_id,
                    ol.session_id::text AS session_id,
                    ol.user_query,
                    ol.target_agent,
                    ol.reason AS routing_reason,
                    ol.notify_parent
                FROM orchestrator_logs ol
                WHERE ol.session_id = ANY(:sids)
                ORDER BY ol.created_at DESC
            """)
            for lr in db.execute(logs_sql, {"sids": page_sids}).mappings().all():
                key = (str(lr["session_id"]), lr["user_query"] or "")
                if key not in log_map:
                    log_map[key] = lr

        items = []
        for r in rows:
            sid = str(r["session_id"])
            q_txt = r["student_question"] or ""
            matched = log_map.get((sid, q_txt))
            items.append(
                MessageLogItem(
                    msg_id=str(r["msg_id"]),
                    student_question=q_txt,
                    msg_time=r["msg_time"],
                    user_id=str(r["user_id"]),
                    student_name=r["student_name"] or "",
                    student_email=r["student_email"],
                    grade=r["grade"],
                    session_id=sid,
                    session_title=r["session_title"],
                    log_id=str(matched["log_id"]) if matched and matched["log_id"] else None,
                    target_agent=matched["target_agent"] if matched else None,
                    routing_reason=matched["routing_reason"] if matched else None,
                    notify_parent=matched["notify_parent"] if matched else None,
                )
            )

        return MessageLogListResponse(
            success=True,
            total=total,
            page=page,
            page_size=page_size,
            items=items,
        )

    # Filtered path (khi có lọc agent cụ thể)
    count_sql = text(f"SELECT COUNT(*) FROM ({_BASE_SELECT}{where_extra}) AS sub")
    total: int = db.execute(count_sql, params).scalar() or 0

    data_sql = text(
        f"{_BASE_SELECT}{where_extra}"
        f" ORDER BY m.created_at DESC"
        f" OFFSET :offset LIMIT :page_size"
    )
    params["offset"] = offset
    params["page_size"] = page_size

    rows = db.execute(data_sql, params).mappings().all()

    items = [
        MessageLogItem(
            msg_id=str(r["msg_id"]),
            student_question=r["student_question"] or "",
            msg_time=r["msg_time"],
            user_id=str(r["user_id"]),
            student_name=r["student_name"] or "",
            student_email=r["student_email"],
            grade=r["grade"],
            session_id=str(r["session_id"]),
            session_title=r["session_title"],
            log_id=str(r["log_id"]) if r["log_id"] else None,
            target_agent=r["target_agent"],
            routing_reason=r["routing_reason"],
            notify_parent=r["notify_parent"],
        )
        for r in rows
    ]

    return MessageLogListResponse(
        success=True,
        total=total,
        page=page,
        page_size=page_size,
        items=items,
    )


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/message-logs/stats  — KPI cards
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/message-logs/stats", response_model=MessageLogStats)
async def get_message_log_stats(
    db: Session = Depends(get_db),
    _: dict = Depends(dependencies.require_role(["ADMIN"])),
):
    # Gộp tổng tin nhắn hôm nay và tổng tất cả thành 1 query
    msg_counts_sql = text("""
        SELECT
            COUNT(*) AS total_all,
            COALESCE(SUM(CASE WHEN m.created_at >= CURRENT_DATE THEN 1 ELSE 0 END), 0) AS total_today
        FROM messages m
        JOIN sessions s ON m.session_id = s.id
        JOIN users u ON s.user_id = u.id
        WHERE m.sender_type = 'USER'
          AND u.role = 'STUDENT'
    """)
    cnt_row = db.execute(msg_counts_sql).mappings().first()
    total_all: int = int(cnt_row["total_all"] or 0) if cnt_row else 0
    total_today: int = int(cnt_row["total_today"] or 0) if cnt_row else 0

    # Phân bổ theo agent bằng hash-join DISTINCT ON (nhanh hơn nhiều so với LEFT JOIN LATERAL)
    dist_sql = text("""
        WITH latest_logs AS (
            SELECT DISTINCT ON (session_id, user_query)
                session_id,
                user_query,
                target_agent
            FROM orchestrator_logs
            ORDER BY session_id, user_query, created_at DESC
        )
        SELECT
            COALESCE(ol.target_agent, 'UNLOGGED') AS agent,
            COUNT(*) AS cnt
        FROM messages m
        JOIN sessions s ON m.session_id = s.id
        JOIN users u ON s.user_id = u.id
        LEFT JOIN latest_logs ol
            ON ol.session_id = m.session_id
           AND ol.user_query = m.content
        WHERE m.sender_type = 'USER'
          AND u.role = 'STUDENT'
        GROUP BY COALESCE(ol.target_agent, 'UNLOGGED')
    """)
    dist_rows = db.execute(dist_sql).mappings().all()
    agent_distribution: dict[str, int] = {r["agent"]: r["cnt"] for r in dist_rows}

    # Gộp cảnh báo phụ huynh hôm nay và phiên học hôm nay
    alert_sessions_sql = text("""
        SELECT
            (SELECT COUNT(*) FROM orchestrator_logs WHERE notify_parent = TRUE AND created_at >= CURRENT_DATE) AS parent_alerts_today,
            (SELECT COUNT(DISTINCT s.id) FROM sessions s JOIN users u ON s.user_id = u.id WHERE u.role = 'STUDENT' AND s.created_at >= CURRENT_DATE) AS sessions_today
    """)
    extra_row = db.execute(alert_sessions_sql).mappings().first()
    parent_alerts_today: int = int(extra_row["parent_alerts_today"] or 0) if extra_row else 0
    sessions_today: int = int(extra_row["sessions_today"] or 0) if extra_row else 0

    return MessageLogStats(
        total_today=total_today,
        total_all=total_all,
        agent_distribution=agent_distribution,
        parent_alerts_today=parent_alerts_today,
        sessions_today=sessions_today,
    )


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/message-logs/{msg_id}/conversation  — Chi tiết cuộc hội thoại
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/message-logs/{msg_id}/conversation", response_model=MessageLogConversationResponse)
async def get_message_conversation(
    msg_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(dependencies.require_role(["ADMIN"])),
):
    # Lấy session_id của tin nhắn
    session_sql = text("""
        SELECT m.session_id, s.title, u.username, u.email, u.grade
        FROM messages m
        JOIN sessions s ON m.session_id = s.id
        JOIN users u ON s.user_id = u.id
        WHERE m.id = :msg_id
        LIMIT 1
    """)
    meta = db.execute(session_sql, {"msg_id": msg_id}).mappings().first()
    if not meta:
        raise HTTPException(status_code=404, detail="Không tìm thấy tin nhắn")

    session_id = meta["session_id"]

    # Lấy toàn bộ messages trong session đó
    conv_sql = text("""
        SELECT
            m.id          AS msg_id,
            m.sender_type,
            m.content,
            m.created_at,
            m.attachment_url
        FROM messages m
        WHERE m.session_id = :session_id
        ORDER BY m.created_at ASC
    """)
    conv_rows = db.execute(conv_sql, {"session_id": session_id}).mappings().all()

    messages_out = [
        MessageLogConversationItem(
            msg_id=str(r["msg_id"]),
            sender_type=r["sender_type"],
            content=r["content"] or "",
            created_at=r["created_at"],
            attachment_url=r["attachment_url"],
        )
        for r in conv_rows
    ]

    return MessageLogConversationResponse(
        success=True,
        session_id=str(session_id),
        session_title=meta["title"],
        student_name=meta["username"],
        student_email=meta["email"],
        grade=meta["grade"],
        messages=messages_out,
    )

