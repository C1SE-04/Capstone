import re
import uuid
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import func, cast, Date, or_

import auth
import models
import schemas
from database import get_db
from models import User, ParentStudentLink, ParentApiKey
from dependencies import get_current_user, require_role
from services.rate_limiter_service import enforce_parent_metrics_rate_limit

router = APIRouter(
    prefix="/family",
    tags=["Family"]
)

MAX_STUDENTS_PER_PARENT = 5


def _validate_student_username(raw_username: str) -> str:
    username = (raw_username or "").strip().lower()
    if len(username) < 3 or len(username) > 20:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Tên đăng nhập phải từ 3 đến 20 ký tự.",
        )
    if not re.match(r"^[a-z0-9_.-]+$", username):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Tên đăng nhập chỉ được chứa chữ cái, số, dấu gạch dưới (_), dấu chấm (.) hoặc gạch ngang (-).",
        )
    return username


def _build_student_response(
    student: User,
    link: Optional[ParentStudentLink],
    assigned_key: Optional[ParentApiKey],
) -> dict:
    return {
        "student_id": student.id,
        "email": student.email or student.username or "",
        "username": student.username,
        "nickname": link.student_nickname if link else None,
        "grade": student.grade,
        "is_active": bool(getattr(student, "is_active", True)),
        "assigned_api_key_id": student.assigned_api_key_id,
        "assigned_api_key_label": assigned_key.label if assigned_key else None,
        "assigned_api_key_status": assigned_key.status if assigned_key else None,
        "owner_parent_id": student.owner_parent_id,
        "created_at": student.created_at or (link.created_at if link else None),
    }


def _verify_parent_student_ownership(
    db: Session,
    parent_id: str,
    student_id: str,
    strict_owner_for_delete: bool = False,
) -> tuple[User, Optional[ParentStudentLink]]:
    student = db.query(User).filter(User.id == student_id).first()
    if not student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy tài khoản học sinh.",
        )

    link = (
        db.query(ParentStudentLink)
        .filter(
            ParentStudentLink.parent_id == parent_id,
            ParentStudentLink.student_id == student_id,
        )
        .first()
    )

    if strict_owner_for_delete:
        # Nếu đã có owner_parent_id, chỉ đúng chủ sở hữu mới được xóa; legacy (owner_parent_id is None) fallback ParentStudentLink
        if student.owner_parent_id:
            if student.owner_parent_id != parent_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Bạn không có quyền xóa tài khoản học sinh này.",
                )
        elif not link:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền xóa tài khoản học sinh này.",
            )
    else:
        if student.owner_parent_id != parent_id and not link:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền quản lý tài khoản học sinh này.",
            )

    return student, link


@router.post("/students", response_model=schemas.LinkedStudentResponse, status_code=status.HTTP_201_CREATED)
def create_student_account(
    payload: schemas.StudentCreateRequest,
    current_user: dict = Depends(require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Phase 1 BYOK: Phụ huynh tạo tài khoản Học sinh trực tiếp (tối đa 5 con/phụ huynh).
    Ghi đồng bộ User.owner_parent_id và ParentStudentLink.
    """
    parent_id = current_user["id"]

    # 1. Kiểm tra giới hạn tối đa 5 học sinh / phụ huynh
    owned_ids = {
        row[0]
        for row in db.query(User.id)
        .filter(User.owner_parent_id == parent_id, User.role == "STUDENT")
        .all()
    }
    linked_ids = {
        row[0]
        for row in db.query(ParentStudentLink.student_id)
        .filter(ParentStudentLink.parent_id == parent_id)
        .all()
    }
    if len(owned_ids | linked_ids) >= MAX_STUDENTS_PER_PARENT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Mỗi tài khoản Phụ huynh chỉ được tạo tối đa {MAX_STUDENTS_PER_PARENT} tài khoản học sinh.",
        )

    # 2. Validate username & kiểm tra trùng (case-insensitive)
    clean_username = _validate_student_username(payload.username)
    existing_user = (
        db.query(User)
        .filter(func.lower(User.username) == clean_username)
        .first()
    )
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tên đăng nhập đã tồn tại, vui lòng chọn tên khác.",
        )

    # 3. Validate grade (4..9) & password
    if payload.grade not in range(4, 10):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Khối lớp học sinh phải từ lớp 4 đến lớp 9.",
        )
    password = (payload.password or "").strip()
    if len(password) < 6:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Mật khẩu phải có ít nhất 6 ký tự.",
        )

    # 4. Kiểm tra assigned_api_key_id nếu được truyền (phải thuộc kho của chính phụ huynh)
    assigned_key: Optional[ParentApiKey] = None
    if payload.assigned_api_key_id:
        assigned_key = (
            db.query(ParentApiKey)
            .filter(
                ParentApiKey.id == payload.assigned_api_key_id,
                ParentApiKey.parent_id == parent_id,
            )
            .first()
        )
        if not assigned_key:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Không tìm thấy API Key được chọn trong kho của bạn.",
            )

    # 5. Tạo User (STUDENT) & ParentStudentLink đồng bộ
    student = User(
        id=uuid.uuid4().hex,
        username=clean_username,
        email=None,
        hashed_password=auth.hash_password(password),
        role="STUDENT",
        grade=payload.grade,
        email_verified=False,
        session_version=1,
        owner_parent_id=parent_id,
        is_active=True,
        assigned_api_key_id=assigned_key.id if assigned_key else None,
    )
    db.add(student)
    db.flush()

    nickname_val = payload.nickname.strip() if payload.nickname and payload.nickname.strip() else None
    link = ParentStudentLink(
        parent_id=parent_id,
        student_id=student.id,
        student_nickname=nickname_val,
    )
    db.add(link)
    db.commit()
    db.refresh(student)
    db.refresh(link)

    return _build_student_response(student, link, assigned_key)


@router.get("/students", response_model=List[schemas.LinkedStudentResponse])
def get_linked_students(
    current_user: dict = Depends(require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Phụ huynh xem danh sách học sinh thuộc quyền quản lý (owner_parent_id hoặc ParentStudentLink).
    """
    parent_id = current_user["id"]

    links = (
        db.query(ParentStudentLink)
        .filter(ParentStudentLink.parent_id == parent_id)
        .all()
    )
    link_map = {l.student_id: l for l in links}

    if link_map:
        students = (
            db.query(User)
            .filter(
                or_(
                    User.owner_parent_id == parent_id,
                    User.id.in_(list(link_map.keys())),
                )
            )
            .order_by(User.created_at.asc())
            .all()
        )
    else:
        students = (
            db.query(User)
            .filter(User.owner_parent_id == parent_id)
            .order_by(User.created_at.asc())
            .all()
        )

    key_ids = {s.assigned_api_key_id for s in students if s.assigned_api_key_id}
    key_map = {}
    if key_ids:
        keys = db.query(ParentApiKey).filter(ParentApiKey.id.in_(list(key_ids))).all()
        key_map = {k.id: k for k in keys}

    return [
        _build_student_response(
            student=s,
            link=link_map.get(s.id),
            assigned_key=key_map.get(s.assigned_api_key_id) if s.assigned_api_key_id else None,
        )
        for s in students
    ]


@router.put("/students/{student_id}", response_model=schemas.LinkedStudentResponse)
def update_student_account(
    student_id: str,
    payload: schemas.StudentUpdateRequest,
    current_user: dict = Depends(require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Phụ huynh cập nhật biệt danh, khối lớp, API Key gán riêng hoặc khóa/mở khóa tài khoản con.
    Khi is_active chuyển sang False -> tăng session_version và thu hồi toàn bộ RefreshToken.
    """
    parent_id = current_user["id"]
    student, link = _verify_parent_student_ownership(db, parent_id, student_id)

    fields_set = payload.model_fields_set

    if "nickname" in fields_set:
        clean_nick = payload.nickname.strip() if payload.nickname and payload.nickname.strip() else None
        if link:
            link.student_nickname = clean_nick
        else:
            link = ParentStudentLink(
                parent_id=parent_id,
                student_id=student.id,
                student_nickname=clean_nick,
            )
            db.add(link)

    if "grade" in fields_set and payload.grade is not None:
        if payload.grade not in range(4, 10):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Khối lớp học sinh phải từ lớp 4 đến lớp 9.",
            )
        if student.grade != payload.grade:
            student.grade = payload.grade
            student.session_version = (student.session_version or 1) + 1

    if "assigned_api_key_id" in fields_set:
        if payload.assigned_api_key_id:
            assigned_key = (
                db.query(ParentApiKey)
                .filter(
                    ParentApiKey.id == payload.assigned_api_key_id,
                    ParentApiKey.parent_id == parent_id,
                )
                .first()
            )
            if not assigned_key:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Không tìm thấy API Key được chọn trong kho của bạn.",
                )
            student.assigned_api_key_id = assigned_key.id
        else:
            student.assigned_api_key_id = None

    if "is_active" in fields_set and payload.is_active is not None:
        was_active = getattr(student, "is_active", True) is not False
        new_active = bool(payload.is_active)
        student.is_active = new_active
        if was_active and not new_active:
            student.session_version = (student.session_version or 1) + 1
            db.query(models.RefreshToken).filter(
                models.RefreshToken.user_id == student.id,
                models.RefreshToken.revoked.is_(False),
            ).update({"revoked": True}, synchronize_session=False)

    db.commit()
    db.refresh(student)
    if link:
        db.refresh(link)

    assigned_key = None
    if student.assigned_api_key_id:
        assigned_key = db.query(ParentApiKey).filter(ParentApiKey.id == student.assigned_api_key_id).first()

    return _build_student_response(student, link, assigned_key)


@router.delete("/students/{student_id}")
def delete_student_account(
    student_id: str,
    current_user: dict = Depends(require_role(["MONITOR"])),
    db: Session = Depends(get_db),
):
    """
    Phụ huynh xóa tài khoản học sinh thuộc quyền sở hữu.
    Xóa tường minh các bảng con trước khi xóa User để tránh lỗi FK / NotNullViolation.
    """
    parent_id = current_user["id"]
    _verify_parent_student_ownership(db, parent_id, student_id, strict_owner_for_delete=True)

    session_ids = [
        row[0]
        for row in db.query(models.Session.id)
        .filter(models.Session.user_id == student_id)
        .all()
    ]
    bookmark_ids = [
        row[0]
        for row in db.query(models.ProblemBookmark.id)
        .filter(models.ProblemBookmark.student_id == student_id)
        .all()
    ]
    playlist_ids = [
        row[0]
        for row in db.query(models.BookmarkPlaylist.id)
        .filter(models.BookmarkPlaylist.student_id == student_id)
        .all()
    ]

    if bookmark_ids:
        db.query(models.BookmarkPlaylistItem).filter(
            models.BookmarkPlaylistItem.bookmark_id.in_(bookmark_ids)
        ).delete(synchronize_session=False)
    if playlist_ids:
        db.query(models.BookmarkPlaylistItem).filter(
            models.BookmarkPlaylistItem.playlist_id.in_(playlist_ids)
        ).delete(synchronize_session=False)

    # Nullify SET NULL logs trước khi xóa Session & User
    if session_ids:
        db.query(models.OrchestratorLog).filter(
            models.OrchestratorLog.session_id.in_(session_ids)
        ).update({"session_id": None}, synchronize_session=False)
    db.query(models.OrchestratorLog).filter(
        models.OrchestratorLog.user_id == student_id
    ).update({"user_id": None}, synchronize_session=False)
    db.query(models.SystemError).filter(
        models.SystemError.user_id == student_id
    ).update({"user_id": None}, synchronize_session=False)

    # Xóa các bảng phụ thuộc theo đúng thứ tự lá -> gốc
    if session_ids:
        db.query(models.SessionActiveInterval).filter(
            models.SessionActiveInterval.session_id.in_(session_ids)
        ).delete(synchronize_session=False)
        db.query(models.SessionStats).filter(
            models.SessionStats.session_id.in_(session_ids)
        ).delete(synchronize_session=False)
        db.query(models.IndependenceScore).filter(
            models.IndependenceScore.session_id.in_(session_ids)
        ).delete(synchronize_session=False)
        db.query(models.ProblemBookmark).filter(
            models.ProblemBookmark.session_id.in_(session_ids)
        ).delete(synchronize_session=False)
        db.query(models.Message).filter(
            models.Message.session_id.in_(session_ids)
        ).delete(synchronize_session=False)

    db.query(models.SessionActiveInterval).filter(
        models.SessionActiveInterval.user_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.IndependenceScore).filter(
        models.IndependenceScore.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.ProblemBookmark).filter(
        models.ProblemBookmark.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.BookmarkPlaylist).filter(
        models.BookmarkPlaylist.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.Session).filter(
        models.Session.user_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.ParentAiInsight).filter(
        models.ParentAiInsight.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.UserUnlockedBadge).filter(
        models.UserUnlockedBadge.user_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.StudentBadge).filter(
        models.StudentBadge.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.ParentAlertLog).filter(
        models.ParentAlertLog.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.RefreshToken).filter(
        models.RefreshToken.user_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.ParentStudentLink).filter(
        models.ParentStudentLink.student_id == student_id
    ).delete(synchronize_session=False)
    db.query(models.User).filter(
        models.User.id == student_id
    ).delete(synchronize_session=False)

    db.commit()
    return {"success": True, "message": "Đã xóa tài khoản học sinh thành công.", "student_id": student_id}


@router.post("/students/{student_id}/reset-password", response_model=schemas.ParentResetStudentPasswordResponse)
def family_reset_student_password(
    student_id: str,
    payload: schemas.ParentResetStudentPasswordInput,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    US 11.2 (Task 3): API Phụ huynh cấp lại mật khẩu cho con (alias /family/students/{student_id}/reset-password).
    """
    from routers.auth import parent_reset_student_password
    return parent_reset_student_password(
        student_id=student_id,
        payload=payload,
        current_user=current_user,
        db=db,
    )


# US 5.2: GET /family/students/{student_id}/metrics
# Tối ưu: dùng COUNT + GROUP BY ngay tại DB, tránh N+1, tận dụng index thời gian
@router.get("/students/{student_id}/metrics", response_model=schemas.StudentMetricsResponse)
def get_student_metrics(
    student_id: str,
    week_start: str = Query(
        default=None,
        description="Ngày bắt đầu tuần cần xem (ISO: YYYY-MM-DD). Mặc định là tuần hiện tại."
    ),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_parent_metrics_rate_limit),
):
    """
    Phụ huynh lấy metrics tổng hợp của học sinh theo tuần.
    
    Tối ưu hóa:
    - COUNT tin nhắn + GROUP BY ngày bằng 1 câu SQL duy nhất (không N+1)
    - Lọc theo khoảng thời gian (7 ngày) để tận dụng composite index sẵn có
    - Toàn bộ aggregation thực hiện tại NeonDB, Python chỉ format kết quả
    """
    from datetime import date, timedelta

    if current_user.get("role") != "MONITOR":
        raise HTTPException(status_code=403, detail="Chỉ phụ huynh mới có thể xem metrics.")

    # Kiểm tra phụ huynh có sở hữu hoặc liên kết với học sinh này không
    student = db.query(User).filter(User.id == student_id).first()
    is_owner = student is not None and student.owner_parent_id == current_user["id"]
    link = db.query(ParentStudentLink).filter(
        ParentStudentLink.parent_id == current_user["id"],
        ParentStudentLink.student_id == student_id,
    ).first()
    if not is_owner and not link:
        raise HTTPException(status_code=403, detail="Bạn không có quyền xem dữ liệu của học sinh này.")

    # --- Tính khoảng thời gian tuần ---
    if week_start:
        try:
            w_start = date.fromisoformat(week_start)
        except ValueError:
            raise HTTPException(status_code=422, detail="Định dạng week_start không hợp lệ (YYYY-MM-DD).")
    else:
        today = date.today()
        # Lấy thứ 2 của tuần hiện tại
        w_start = today - timedelta(days=today.weekday())

    w_end = w_start + timedelta(days=6)  # Thứ 2 → Chủ nhật

    # -------------------------------------------------------------------
    # QUERY TỐI ƯU #1: Đếm tin nhắn mỗi ngày bằng JOIN + COUNT + GROUP BY
    # Tận dụng index: ix_sessions_user_updated (user_id) và ix_messages_session_created (created_at)
    # Thay thế cho cách cũ: fetch all sessions → loop → fetch messages từng session (N+1)
    # -------------------------------------------------------------------
    daily_rows = (
        db.query(
            cast(models.Message.created_at, Date).label("day"),
            func.count(models.Message.id).label("msg_count"),
            func.count(func.distinct(models.Session.id)).label("session_count"),
        )
        .join(models.Session, models.Message.session_id == models.Session.id)
        .filter(
            models.Session.user_id == student_id,
            # Lọc theo khoảng thời gian → NeonDB dùng index ix_messages_session_created
            models.Message.created_at >= w_start,
            models.Message.created_at <= w_end,
        )
        .group_by(cast(models.Message.created_at, Date))
        .order_by(cast(models.Message.created_at, Date))
        .all()
    )

    # -------------------------------------------------------------------
    # QUERY TỐI ƯU #2: Tổng hợp toàn tuần bằng 1 câu COUNT duy nhất
    # Không cần sum Python-side — DB tính sẵn
    # -------------------------------------------------------------------
    totals = (
        db.query(
            func.count(models.Message.id).label("total_messages"),
            func.count(func.distinct(models.Session.id)).label("total_sessions"),
        )
        .join(models.Session, models.Message.session_id == models.Session.id)
        .filter(
            models.Session.user_id == student_id,
            models.Message.created_at >= w_start,
            models.Message.created_at <= w_end,
        )
        .one()
    )

    total_messages = totals.total_messages or 0
    total_sessions = totals.total_sessions or 0
    active_days = len(daily_rows)
    avg_per_day = round(total_messages / active_days, 1) if active_days > 0 else 0.0

    # Format daily breakdown cho FE vẽ biểu đồ
    daily = [
        schemas.DailyMetric(
            date=str(row.day),
            message_count=row.msg_count,
            session_count=row.session_count,
        )
        for row in daily_rows
    ]

    return schemas.StudentMetricsResponse(
        student_id=student_id,
        week_start=str(w_start),
        week_end=str(w_end),
        total_messages=total_messages,
        total_sessions=total_sessions,
        avg_messages_per_day=avg_per_day,
        daily=daily,
    )
