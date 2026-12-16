"""
Bộ test nghiệm thu R1–R5 (Milestone 3): Cơ chế tính Điểm Tự Lực, vòng đời bộ đếm SessionStats,
trừ điểm cộng dồn theo bước, trọng số Chưa hiểu / Reveal, cửa sổ chống spam 24h, thời gian giải bài
và tích hợp luồng chat/orchestrator/comprehension.
"""

import json
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient

import dependencies
import models
from database import SessionLocal
from main import app
from agents.independence_evaluator import (
    calculate_independence_score as eval_calculate_score,
    calculate_step_penalty,
    calculate_time_penalty,
    evaluate_independence,
)
from deduplication import check_problem_deduplication, compute_problem_hash
from routers.independence import (
    calculate_independence_score as router_calculate_score,
    save_independence_score,
)
from schemas import ProblemClassificationResult

TEST_STUDENT_ID = f"test-r1-r5-student-{uuid.uuid4().hex[:8]}"
TEST_USERNAME = f"std_r1r5_{uuid.uuid4().hex[:6]}"


def _mock_current_user():
    return {
        "id": TEST_STUDENT_ID,
        "username": TEST_USERNAME,
        "email": f"{TEST_STUDENT_ID}@socratickid.local",
        "role": "STUDENT",
        "grade": 5,
    }


@pytest.fixture(scope="module")
def test_client():
    prev_override = app.dependency_overrides.get(dependencies.get_current_user)
    app.dependency_overrides[dependencies.get_current_user] = _mock_current_user
    client = TestClient(app)

    db = SessionLocal()
    try:
        user = models.User(
            id=TEST_STUDENT_ID,
            username=TEST_USERNAME,
            email=f"{TEST_STUDENT_ID}@socratickid.local",
            hashed_password="mocked_password",
            role="STUDENT",
            grade=5,
        )
        db.add(user)
        db.commit()
    finally:
        db.close()

    try:
        yield client
    finally:
        db = SessionLocal()
        try:
            db.query(models.IndependenceScore).filter(
                models.IndependenceScore.student_id == TEST_STUDENT_ID
            ).delete()
            session_ids_q = db.query(models.Session.id).filter(
                models.Session.user_id == TEST_STUDENT_ID
            )
            db.query(models.OrchestratorLog).filter(
                models.OrchestratorLog.session_id.in_(session_ids_q)
            ).delete(synchronize_session=False)
            db.query(models.SessionActiveInterval).filter(
                models.SessionActiveInterval.session_id.in_(session_ids_q)
            ).delete(synchronize_session=False)
            db.query(models.Message).filter(
                models.Message.session_id.in_(session_ids_q)
            ).delete(synchronize_session=False)
            db.query(models.SessionStats).filter(
                models.SessionStats.session_id.in_(session_ids_q)
            ).delete(synchronize_session=False)
            db.query(models.Session).filter(
                models.Session.user_id == TEST_STUDENT_ID
            ).delete()
            db.query(models.User).filter(models.User.id == TEST_STUDENT_ID).delete()
            db.commit()
        finally:
            db.close()

        if prev_override is not None:
            app.dependency_overrides[dependencies.get_current_user] = prev_override
        else:
            app.dependency_overrides.pop(dependencies.get_current_user, None)


@pytest.fixture
def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


def _create_session(db, title: str = "Bài toán R1-R5") -> models.Session:
    sess = models.Session(
        id=uuid.uuid4().hex,
        user_id=TEST_STUDENT_ID,
        title=title,
    )
    db.add(sess)
    db.commit()
    return sess


def _mock_new_topic_result(title: str = "[Lớp 5] Số học – Tìm x"):
    return ProblemClassificationResult(
        category="NEW_TOPIC",
        confidence_score=0.95,
        reasoning="Bài toán mới.",
        is_repeated_query=False,
        repeat_count=1,
        gentle_reminder=None,
        pedagogical_recommendation="Ghi nhận bài mới.",
        friendly_parent_title=title,
    )


# ==============================================================================
# R2: Công thức trừ điểm cộng dồn theo bước gợi ý & chống trừ trùng hint
# ==============================================================================


@pytest.mark.parametrize(
    "step_wrong_count,expected_penalty",
    [
        (-2, 0),
        (0, 0),
        (1, 1),
        (2, 3),
        (3, 5),
        (4, 5),
        (10, 5),
    ],
)
def test_r2_calculate_step_penalty_formula(step_wrong_count, expected_penalty):
    """Kiểm chứng hàm calculate_step_penalty: 0->0, 1->1, 2->3, >=3->5."""
    assert calculate_step_penalty(step_wrong_count) == expected_penalty


def test_r2_multi_step_accumulation_without_hint_double_counting():
    """
    R2: Khi truyền step_penalty (tích lũy qua nhiều bước), không cộng thêm hints_used * 5.
    Ví dụ: Bước 1 sai 3 lần (đưa hint, trừ 5đ) + Bước 2 sai 2 lần (trừ thêm 3đ) = 8đ.
    """
    step1 = calculate_step_penalty(3)
    step2 = calculate_step_penalty(2)
    total_step_penalty = step1 + step2
    assert total_step_penalty == 8

    ev = evaluate_independence(
        hints_used=1,
        not_understood_count=0,
        solving_time_seconds=120,
        step_penalty=total_step_penalty,
    )
    assert ev.step_penalty == 8
    assert ev.hint_penalty == 0
    assert ev.score == 92

    router_res = router_calculate_score(
        hints_used=1,
        not_understood_count=0,
        solving_time_seconds=120,
        step_penalty=total_step_penalty,
    )
    assert router_res["score"] == 92
    assert router_res["step_penalty"] == 8
    assert router_res["hint_penalty"] == 0


def test_r2_backward_compatible_when_step_penalty_is_none():
    """Khi caller cũ không truyền step_penalty (None), fallback về hints_used * 5."""
    ev = evaluate_independence(hints_used=2, not_understood_count=0, step_penalty=None)
    assert ev.hint_penalty == 10
    assert ev.step_penalty == 0
    assert ev.score == 90


def test_r2_save_independence_uses_accumulated_step_penalty_and_legacy_fallback(
    test_client, db_session
):
    """
    save_independence_score:
    - Dùng stats.accumulated_step_penalty nếu > 0 (không trừ trùng hint_count).
    - Fallback hint_count * 5 nếu stats cũ có accumulated_step_penalty == 0 và hint_count > 0.
    """
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        s1 = _create_session(db_session, "R2 accumulated")
        stats1 = models.SessionStats(
            session_id=s1.id,
            consecutive_wrong_count=4,
            step_wrong_count=1,
            accumulated_step_penalty=6,  # VD bước 1 sai 3 lần (5đ) + bước 2 sai 1 lần (1đ)
            hint_count=1,
            not_understood_count=0,
        )
        db_session.add(stats1)
        db_session.commit()

        rec1 = save_independence_score(
            db=db_session,
            session_id=s1.id,
            student_id=TEST_STUDENT_ID,
            problem_text_input=f"Tính A = 10 + 20 ({uuid.uuid4().hex[:6]})",
            solving_time_seconds=60,
        )
        assert rec1.step_penalty == 6
        assert rec1.score == 94

        s2 = _create_session(db_session, "R2 legacy fallback")
        stats2 = models.SessionStats(
            session_id=s2.id,
            consecutive_wrong_count=0,
            step_wrong_count=0,
            accumulated_step_penalty=0,
            hint_count=2,
            not_understood_count=0,
        )
        db_session.add(stats2)
        db_session.commit()

        rec2 = save_independence_score(
            db=db_session,
            session_id=s2.id,
            student_id=TEST_STUDENT_ID,
            problem_text_input=f"Tính B = 30 + 40 ({uuid.uuid4().hex[:6]})",
            solving_time_seconds=60,
        )
        assert rec2.score == 90


def test_r2_post_independence_api_accepts_new_fields(test_client, db_session):
    """POST /independence hỗ trợ truyền step_penalty, solving_time_seconds, is_reveal."""
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, "POST /independence R2-R5")
        resp = test_client.post(
            "/independence",
            json={
                "session_id": sess.id,
                "hints_used": 1,
                "not_understood_count": 2,
                "solving_time_seconds": 1000,
                "step_penalty": 5,
                "is_reveal": False,
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()["data"]
        # 100 - 5 (step) - 10 (2 * 5 chưa hiểu) - 5 (1000s > 900s) = 80
        assert data["score"] == 80
        assert data["step_penalty"] == 5
        assert data["time_penalty"] == 5
        assert data["reveal_penalty"] == 0
        assert data["is_reveal"] is False
        assert data["solving_time_seconds"] == 1000


# ==============================================================================
# R3: Trọng số nút "Chưa hiểu" (-5đ) & mức phạt trạng thái reveal (-40đ, sàn 30đ)
# ==============================================================================


@pytest.mark.parametrize(
    "not_understood,is_reveal,step_penalty,expected_score,expected_reveal_pen,expected_is_reveal",
    [
        (0, False, 0, 100, 0, False),
        (1, False, 0, 95, 0, False),
        (4, False, 0, 80, 0, False),
        (5, False, 0, 35, 40, True),    # 100 - 25 - 40 = 35
        (0, True, 0, 60, 40, True),     # 100 - 0 - 40 = 60
        (5, True, 0, 35, 40, True),     # Thỏa cả 2 điều kiện chỉ trừ 40đ đúng 1 lần
        (6, True, 5, 30, 40, True),     # 100 - 5 - 30 - 40 = 25 -> sàn 30đ
    ],
)
def test_r3_not_understood_and_reveal_penalty(
    not_understood,
    is_reveal,
    step_penalty,
    expected_score,
    expected_reveal_pen,
    expected_is_reveal,
):
    """Kiểm chứng R3: -5đ/lần Chưa hiểu, -40đ cho reveal hoặc >=5 lần Chưa hiểu (chỉ 1 lần), sàn 30đ."""
    ev = evaluate_independence(
        hints_used=0,
        not_understood_count=not_understood,
        solving_time_seconds=120,
        step_penalty=step_penalty,
        is_reveal=is_reveal,
    )
    router_res = router_calculate_score(
        hints_used=0,
        not_understood_count=not_understood,
        solving_time_seconds=120,
        step_penalty=step_penalty,
        is_reveal=is_reveal,
    )

    assert ev.struggle_penalty == not_understood * 5
    assert ev.reveal_penalty == expected_reveal_pen
    assert ev.is_reveal is expected_is_reveal
    assert ev.score == expected_score

    assert router_res["struggle_penalty"] == ev.struggle_penalty
    assert router_res["reveal_penalty"] == expected_reveal_pen
    assert router_res["is_reveal"] is expected_is_reveal
    assert router_res["score"] == expected_score


def test_r3_r1_save_independence_reads_reveal_mode_and_resets_all_7_stats(
    test_client, db_session
):
    """
    R3 + R1: Khi SessionStats.last_teaching_mode == 'reveal', save_independence_score
    trừ thẳng 40đ, lưu is_reveal=True, reveal_penalty=40, và reset đồng bộ cả 7 trường SessionStats.
    """
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, "R3 reveal + R1 full reset")
        stats = models.SessionStats(
            session_id=sess.id,
            consecutive_wrong_count=5,
            step_wrong_count=2,
            accumulated_step_penalty=8,
            hint_count=2,
            not_understood_count=2,
            last_teaching_mode="reveal",
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
        )
        db_session.add(stats)
        db_session.commit()

        rec = save_independence_score(
            db=db_session,
            session_id=sess.id,
            student_id=TEST_STUDENT_ID,
            problem_text_input=f"Tìm x biết 5x - 10 = 15 ({uuid.uuid4().hex[:6]})",
        )
        # raw = 100 - 8 (step) - 10 (2*5 chưa hiểu) - 40 (reveal) - 0 (120s) = 42
        assert rec.score == 42
        assert rec.step_penalty == 8
        assert rec.reveal_penalty == 40
        assert rec.is_reveal is True

        db_session.refresh(stats)
        assert stats.consecutive_wrong_count == 0
        assert stats.step_wrong_count == 0
        assert stats.accumulated_step_penalty == 0
        assert stats.hint_count == 0
        assert stats.not_understood_count == 0
        assert stats.last_teaching_mode == "socratic"
        assert stats.problem_started_at is None


# ==============================================================================
# R4: Giới hạn cửa sổ chống spam bài trùng (24 giờ gần nhất)
# ==============================================================================


def test_r4_24h_window_allows_review_after_25_hours_without_penalty(
    test_client, db_session
):
    """
    R4: Bài đã giải cách đây 25 giờ (> 24h) không bị phạt trùng lặp:
    - check_problem_deduplication trả về ISOMORPHIC_PRACTICE, repeat_count=1, is_repeated_query=False (0 token Gemini).
    - save_independence_score trả về repeat_count=1, max_score=100, is_duplicate=False, score=100.
    """
    problem = f"Tìm x biết 2x + 7 = 19 ({uuid.uuid4().hex[:6]})"
    prob_hash = compute_problem_hash(problem)
    s_old = _create_session(db_session, "R4 25h ago")

    old_record = models.IndependenceScore(
        session_id=s_old.id,
        student_id=TEST_STUDENT_ID,
        score=100,
        hints_used=0,
        not_understood_count=0,
        problem_text=problem,
        problem_hash=prob_hash,
        category="NEW_TOPIC",
        is_duplicate=False,
        friendly_parent_title="[Lớp 5] Đại số – Tìm x",
        created_at=datetime.now(timezone.utc) - timedelta(hours=25),
    )
    db_session.add(old_record)
    db_session.commit()

    with patch("deduplication.classify_problem") as mock_classify:
        dedup_res = check_problem_deduplication(
            db=db_session,
            student_id=TEST_STUDENT_ID,
            current_problem=problem,
            grade=5,
        )
        mock_classify.assert_not_called()
        assert dedup_res.category == "ISOMORPHIC_PRACTICE"
        assert dedup_res.is_repeated_query is False
        assert dedup_res.repeat_count == 1
        assert dedup_res.gentle_reminder is None
        assert dedup_res.friendly_parent_title == "[Lớp 5] Đại số – Tìm x"

        s_review = _create_session(db_session, "R4 review after 25h")
        saved = save_independence_score(
            db=db_session,
            session_id=s_review.id,
            student_id=TEST_STUDENT_ID,
            custom_hints=0,
            custom_not_understood=0,
            solving_time_seconds=60,
            problem_text_input=problem,
        )
        mock_classify.assert_not_called()
        assert saved.repeat_count == 1
        assert saved.max_score == 100
        assert saved.is_duplicate is False
        assert saved.repeat_warning is None
        assert saved.score == 100


def test_r4_24h_window_penalizes_repeat_within_2_hours_and_ignores_older_than_24h(
    test_client, db_session
):
    """
    R4: Bài giải lại trong vòng 2 giờ (< 24h) bị tính repeat_count chỉ dựa trên các lần trong 24h:
    - Nếu có 1 lần cách đây 25h + 1 lần cách đây 2h -> repeat_count = 2 (KHÔNG phải 3), max_score = 90.
    """
    problem = f"Tính diện tích tam giác đáy 10cm cao 6cm ({uuid.uuid4().hex[:6]})"
    prob_hash = compute_problem_hash(problem)
    now = datetime.now(timezone.utc)

    s_25h = _create_session(db_session, "R4 25h")
    s_2h = _create_session(db_session, "R4 2h")

    db_session.add_all(
        [
            models.IndependenceScore(
                session_id=s_25h.id,
                student_id=TEST_STUDENT_ID,
                score=100,
                problem_text=problem,
                problem_hash=prob_hash,
                category="NEW_TOPIC",
                is_duplicate=False,
                friendly_parent_title="[Lớp 5] Hình học – Diện tích tam giác",
                created_at=now - timedelta(hours=25),
            ),
            models.IndependenceScore(
                session_id=s_2h.id,
                student_id=TEST_STUDENT_ID,
                score=100,
                problem_text=problem,
                problem_hash=prob_hash,
                category="ISOMORPHIC_PRACTICE",
                is_duplicate=False,
                friendly_parent_title="[Lớp 5] Hình học – Diện tích tam giác",
                created_at=now - timedelta(hours=2),
            ),
        ]
    )
    db_session.commit()

    with patch("deduplication.classify_problem") as mock_classify:
        dedup_res = check_problem_deduplication(
            db=db_session,
            student_id=TEST_STUDENT_ID,
            current_problem=problem,
            grade=5,
        )
        mock_classify.assert_not_called()
        assert dedup_res.category == "EXACT_DUPLICATE"
        assert dedup_res.is_repeated_query is True
        assert dedup_res.repeat_count == 2

        s_now = _create_session(db_session, "R4 repeat now")
        saved = save_independence_score(
            db=db_session,
            session_id=s_now.id,
            student_id=TEST_STUDENT_ID,
            custom_hints=0,
            custom_not_understood=0,
            solving_time_seconds=60,
            problem_text_input=problem,
        )
        mock_classify.assert_not_called()
        assert saved.repeat_count == 2
        assert saved.max_score == 90
        assert saved.is_duplicate is True
        assert saved.score == 90
        assert "90đ" in (saved.repeat_warning or "")


# ==============================================================================
# R5: Trừ điểm theo thời gian (>15p, >30p) & đồng bộ evaluator <-> router + DB
# ==============================================================================


@pytest.mark.parametrize(
    "seconds,expected_time_penalty,expected_score",
    [
        (0, 0, 100),
        (900, 0, 100),
        (901, 5, 95),
        (1800, 5, 95),
        (1801, 10, 90),
        (3600, 10, 90),
    ],
)
def test_r5_time_penalty_consistency_between_router_and_evaluator(
    seconds, expected_time_penalty, expected_score
):
    """Kiểm chứng ranh giới 900s / 901s / 1800s / 1801s nhất quán giữa router và evaluator."""
    assert calculate_time_penalty(seconds) == expected_time_penalty

    ev = evaluate_independence(solving_time_seconds=seconds)
    ev_dict = eval_calculate_score(solving_time_seconds=seconds)
    router_dict = router_calculate_score(solving_time_seconds=seconds)

    assert ev.time_penalty == expected_time_penalty
    assert ev.score == expected_score
    assert ev_dict["penalties"]["time_penalty"] == expected_time_penalty
    assert ev_dict["score"] == expected_score
    assert router_dict["time_penalty"] == expected_time_penalty
    assert router_dict["score"] == expected_score
    assert router_dict["level"] == ev.level


@pytest.mark.parametrize(
    "elapsed_seconds,expected_time_penalty,expected_score",
    [
        (300, 0, 100),
        (1000, 5, 95),
        (2000, 10, 90),
    ],
)
def test_r5_save_independence_calculates_time_from_problem_started_at(
    test_client, db_session, elapsed_seconds, expected_time_penalty, expected_score
):
    """save_independence_score tự tính solving_time_seconds từ SessionStats.problem_started_at."""
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, f"R5 started_at {elapsed_seconds}s")
        stats = models.SessionStats(
            session_id=sess.id,
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=elapsed_seconds),
        )
        db_session.add(stats)
        db_session.commit()

        rec = save_independence_score(
            db=db_session,
            session_id=sess.id,
            student_id=TEST_STUDENT_ID,
            problem_text_input=f"Tính C = {elapsed_seconds} + 1 ({uuid.uuid4().hex[:6]})",
        )
        assert rec.solving_time_seconds >= elapsed_seconds - 5
        assert rec.time_penalty == expected_time_penalty
        assert rec.score == expected_score


def test_r5_save_independence_explicit_time_overrides_problem_started_at_and_message_fallback(
    test_client, db_session
):
    """
    Thứ tự ưu tiên R5:
    1) Tham số tường minh solving_time_seconds ghi đè problem_started_at.
    2) Khi problem_started_at is None, fallback tin nhắn USER đầu tiên SAU IndependenceScore gần nhất.
    """
    now = datetime.now(timezone.utc)
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        # Case 1: Explicit override
        s1 = _create_session(db_session, "R5 explicit override")
        db_session.add(
            models.SessionStats(
                session_id=s1.id,
                problem_started_at=now - timedelta(seconds=2500),
            )
        )
        db_session.commit()

        rec1 = save_independence_score(
            db=db_session,
            session_id=s1.id,
            student_id=TEST_STUDENT_ID,
            solving_time_seconds=100,
            problem_text_input=f"Tìm y biết y + 1 = 2 ({uuid.uuid4().hex[:6]})",
        )
        assert rec1.solving_time_seconds == 100
        assert rec1.time_penalty == 0
        assert rec1.score == 100

        # Case 2: Message fallback respecting previous IndependenceScore boundary
        s2 = _create_session(db_session, "R5 message fallback")
        db_session.add(
            models.Message(
                id=uuid.uuid4().hex,
                session_id=s2.id,
                sender_type="USER",
                content="Bài toán cũ",
                created_at=now - timedelta(seconds=2500),
            )
        )
        db_session.add(
            models.IndependenceScore(
                session_id=s2.id,
                student_id=TEST_STUDENT_ID,
                score=100,
                problem_text="Bài toán cũ",
                problem_hash=compute_problem_hash("Bài toán cũ"),
                created_at=now - timedelta(seconds=1500),
            )
        )
        db_session.add(
            models.Message(
                id=uuid.uuid4().hex,
                session_id=s2.id,
                sender_type="USER",
                content="Bài toán mới trong cùng phiên",
                created_at=now - timedelta(seconds=1000),
            )
        )
        db_session.commit()

        rec2 = save_independence_score(
            db=db_session,
            session_id=s2.id,
            student_id=TEST_STUDENT_ID,
            problem_text_input=f"Bài toán mới {uuid.uuid4().hex[:6]}",
        )
        assert 990 <= rec2.solving_time_seconds <= 1020
        assert rec2.time_penalty == 5
        assert rec2.score == 95


# ==============================================================================
# Giai đoạn 2 (M2): Orchestrator Bridge, Chat Router & Router Step-Correct Sync
# ==============================================================================

import json
from unittest.mock import AsyncMock, MagicMock
import orchestrator_bridge
from router import _detect_step_correct


def _parse_sse_events(chunks: list[str]) -> list[tuple[str, dict]]:
    parsed = []
    for raw in chunks:
        ev_name = "message"
        data_obj = {}
        for line in raw.splitlines():
            if line.startswith("event: "):
                ev_name = line[7:].strip()
            elif line.startswith("data: "):
                try:
                    data_obj = json.loads(line[6:])
                except Exception:
                    data_obj = {"raw": line[6:]}
        parsed.append((ev_name, data_obj))
    return parsed


def _run_bridge_turn(
    db,
    session_id: str,
    user_query: str,
    *,
    answer_status=None,
    attachment_url=None,
    route_result=None,
    router_meta_updates=None,
    reply_text: str = "Thầy hướng dẫn bước tiếp theo nhé.",
):
    route_payload = route_result or {
        "selected_agent": "SCAFFOLDING_AGENT",
        "routing_scratchpad": "test routing",
        "task_description": "test task",
        "emotion_flag": "GUIDING",
    }

    def fake_agent_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None and router_meta_updates:
            meta.update(router_meta_updates)
        yield reply_text

    bg = MagicMock()
    with patch("orchestrator_bridge._agent.route_sync", return_value=route_payload), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_agent_router):
        chunks = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query=user_query,
                session_id=session_id,
                db=db,
                background_tasks=bg,
                answer_status=answer_status,
                grade_level=5,
                attachment_url=attachment_url,
            )
        )
    return _parse_sse_events(chunks)


# ------------------------------------------------------------------------------
# R1 (M2): Không reset hint_count / not_understood_count trước khi bấm "Đã hiểu"
# ------------------------------------------------------------------------------


def test_r1_m2_hint_and_not_understood_preserved_until_understood_then_full_reset(
    test_client, db_session
):
    """
    R1: Sai 3 lần (hint_count=1) + bấm Chưa hiểu 2 lần -> trả lời đúng (answer_status='correct' /
    has_comprehension=True) KHÔNG reset hint_count hay not_understood_count, chỉ reset step_wrong_count=0.
    Chỉ sau khi gọi POST /chat/comprehension (understood=True) mới lưu hints_used=1, not_understood_count=2
    và reset đồng bộ cả 7 trường SessionStats.
    """
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, "R1 full lifecycle")
        pid = uuid.uuid4().hex[:6]

        # 3 lần sai ở bước 1 -> hint_count = 1, accumulated_step_penalty = 5
        for i in range(3):
            _run_bridge_turn(
                db_session,
                sess.id,
                f"em đoán sai {i} ({pid})",
                answer_status="wrong",
            )

        # Học sinh bấm "Chưa hiểu" 2 lần qua POST /chat/comprehension
        for _ in range(2):
            r_no = test_client.post(
                "/chat/comprehension",
                json={"session_id": sess.id, "understood": False},
            )
            assert r_no.status_code == 200

        # Trả lời đúng (kèm Gemini comprehension) -> KHÔNG được reset hint_count / not_understood_count
        events = _run_bridge_turn(
            db_session,
            sess.id,
            f"đáp án đúng bài {pid}",
            answer_status="correct",
            router_meta_updates={"has_comprehension": True},
            reply_text="Chính xác rồi! Em đã hoàn thành bài toán.",
        )

        stats = db_session.query(models.SessionStats).filter(
            models.SessionStats.session_id == sess.id
        ).first()
        db_session.refresh(stats)
        assert stats.step_wrong_count == 0
        assert stats.hint_count == 1
        assert stats.not_understood_count == 2
        assert stats.accumulated_step_penalty == 5
        assert stats.consecutive_wrong_count == 3

        ask_events = [d for ev, d in events if ev == "ask_comprehension"]
        assert len(ask_events) == 1
        assert ask_events[0]["stats"]["hint_count"] == 1
        assert ask_events[0]["stats"]["not_understood_count"] == 2
        assert ask_events[0]["stats"]["step_wrong_count"] == 0

        # Bấm "Đã hiểu" -> lưu IndependenceScore chính xác và reset đồng bộ 7 trường
        r_yes = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": True},
        )
        assert r_yes.status_code == 200, r_yes.text
        body = r_yes.json()
        # 100 - 5 (step) - 10 (2*5 chưa hiểu) = 85
        assert body["independence"]["hints_used"] == 1
        assert body["independence"]["not_understood_count"] == 2
        assert body["independence"]["step_penalty"] == 5
        assert body["independence"]["score"] == 85

        assert body["stats"] == {
            "consecutive_wrong_count": 0,
            "step_wrong_count": 0,
            "accumulated_step_penalty": 0,
            "hint_count": 0,
            "not_understood_count": 0,
            "last_teaching_mode": "socratic",
        }
        db_session.refresh(stats)
        assert stats.consecutive_wrong_count == 0
        assert stats.step_wrong_count == 0
        assert stats.accumulated_step_penalty == 0
        assert stats.hint_count == 0
        assert stats.not_understood_count == 0
        assert stats.last_teaching_mode == "socratic"
        assert stats.problem_started_at is None


def test_r1_m2_problem_switch_resets_all_7_stats_even_when_only_not_understood_or_reveal(
    test_client, db_session
):
    """
    R1: Chuyển sang bài mới (is_switching_problem=True) reset đồng bộ 7 trường,
    kể cả khi chỉ có not_understood_count > 0 hoặc last_teaching_mode == 'reveal'.
    """
    sess = _create_session(db_session, "R1 problem switch")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=0,
        step_wrong_count=0,
        accumulated_step_penalty=0,
        hint_count=0,
        not_understood_count=3,
        last_teaching_mode="reveal",
        problem_started_at=datetime.now(timezone.utc) - timedelta(minutes=20),
    )
    db_session.add(stats)
    db_session.commit()

    # Gửi ảnh bài mới -> trigger is_switching_problem=True
    events = _run_bridge_turn(
        db_session,
        sess.id,
        "Giải giúp em bài mới này với",
        attachment_url="https://res.cloudinary.com/demo/image/upload/sample.jpg",
    )

    orch_ev = [d for ev, d in events if ev == "orchestrator"][0]
    assert orch_ev["teaching_mode"] == "socratic"
    assert orch_ev["stats"] == {
        "consecutive_wrong_count": 0,
        "step_wrong_count": 0,
        "accumulated_step_penalty": 0,
        "hint_count": 0,
        "not_understood_count": 0,
        "last_teaching_mode": "socratic",
    }

    db_session.refresh(stats)
    assert stats.not_understood_count == 0
    assert stats.last_teaching_mode == "socratic"
    # problem_started_at được reset rồi khởi tạo mới cho bài toán mới (gần hiện tại, không còn -20 phút)
    assert stats.problem_started_at is not None
    assert (datetime.now(timezone.utc) - stats.problem_started_at.replace(tzinfo=timezone.utc)
            if stats.problem_started_at.tzinfo is None
            else datetime.now(timezone.utc) - stats.problem_started_at).total_seconds() < 30


def test_r1_m2_hidden_comprehension_prompt_no_switch_no_penalty_and_bypasses_cooldown(
    test_client, db_session
):
    """
    R1 + Chat Cooldown: HIDDEN_COMPREHENSION_PROMPTS không trigger is_switching_problem,
    không cộng phạt sai nếu emotion='WRONG', và /chat/orchestrator bỏ qua 5s Socratic cooldown
    (vẫn giữ STUDENT_LIMIT & GLOBAL_SYSTEM_LIMIT).
    """
    sess = _create_session(db_session, "R1 hidden prompt")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=2,
        step_wrong_count=1,
        accumulated_step_penalty=3,
        hint_count=1,
        not_understood_count=2,
        last_teaching_mode="socratic",
    )
    db_session.add(stats)
    db_session.commit()

    hidden_prompt = orchestrator_bridge.HIDDEN_COMPREHENSION_PROMPTS[0]
    with patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=True):
        _run_bridge_turn(
            db_session,
            sess.id,
            hidden_prompt,
            route_result={
                "selected_agent": "SCAFFOLDING_AGENT",
                "routing_scratchpad": "hidden",
                "task_description": "reexplain",
                "emotion_flag": "WRONG",
            },
            router_meta_updates={"inferred_emotion": "WRONG"},
        )

    db_session.refresh(stats)
    assert stats.not_understood_count == 2
    assert stats.hint_count == 1
    assert stats.accumulated_step_penalty == 3
    assert stats.step_wrong_count == 1

    # Kiểm tra /chat/orchestrator bỏ qua check_socratic_cooldown cho hidden prompt nhưng chặn câu hỏi thường
    with patch(
        "routers.chat.RateLimiterService.check_socratic_cooldown",
        new=AsyncMock(return_value=(False, 4.0, 1.0)),
    ) as mock_cooldown, patch(
        "routers.chat.RateLimiterService.check_sliding_window",
        new=AsyncMock(return_value=(True, {"retry_after": 0, "reset_at": 0})),
    ) as mock_window, patch(
        "routers.chat.system_config_service.get_system_settings",
        return_value={"student_rate_limit": 30, "global_gemini_rpm_limit": 60},
    ), patch(
        "orchestrator_bridge.process_query_with_orchestrator",
        return_value=iter(["event: done\ndata: {}\n\n"]),
    ):
        resp_hidden = test_client.post(
            "/chat/orchestrator",
            json={"session_id": sess.id, "prompt": hidden_prompt},
        )
        assert resp_hidden.status_code == 200
        mock_cooldown.assert_not_awaited()
        assert mock_window.await_count == 2  # Vẫn kiểm tra STUDENT_LIMIT & GLOBAL_SYSTEM_LIMIT

        resp_normal = test_client.post(
            "/chat/orchestrator",
            json={"session_id": sess.id, "prompt": "em thử trả lời 5"},
        )
        assert resp_normal.status_code == 429
        mock_cooldown.assert_awaited_once()


# ------------------------------------------------------------------------------
# R2 (M2): Cộng dồn từng bước, qua bước reset step_wrong_count, chống đếm trùng & rollback
# ------------------------------------------------------------------------------


def test_r2_m2_step_accumulation_cross_step_reset_and_final_score_94(
    test_client, db_session
):
    """
    R2: Bước 1 sai 1 (1), sai 2 (3), sai 3 (5, mode='hint', hint_count=1);
    qua bước 2 (meta['step_correct']=True) -> step_wrong_count=0, giữ accumulated_step_penalty=5 & hint_count=1;
    Bước 2 sai 1 -> accumulated_step_penalty=6;
    Lưu điểm -> score == 94 (không cộng thêm -10đ/hint hay -5đ/hint).
    """
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, "R2 multi-step bridge")

        # Bước 1: sai lần 1, 2, 3 qua emotion_flag='WRONG' (answer_status=None như FE thực tế)
        ev1 = _run_bridge_turn(
            db_session,
            sess.id,
            "bước 1 sai lần 1",
            route_result={"selected_agent": "MISCONCEPTION", "routing_scratchpad": "w1", "task_description": "t", "emotion_flag": "WRONG"},
        )
        ev2 = _run_bridge_turn(
            db_session,
            sess.id,
            "bước 1 sai lần 2",
            route_result={"selected_agent": "MISCONCEPTION", "routing_scratchpad": "w2", "task_description": "t", "emotion_flag": "WRONG"},
        )
        ev3 = _run_bridge_turn(
            db_session,
            sess.id,
            "bước 1 sai lần 3",
            route_result={"selected_agent": "MISCONCEPTION", "routing_scratchpad": "w3", "task_description": "t", "emotion_flag": "WRONG"},
        )

        o1 = [d for e, d in ev1 if e == "orchestrator"][0]
        o2 = [d for e, d in ev2 if e == "orchestrator"][0]
        o3 = [d for e, d in ev3 if e == "orchestrator"][0]
        assert (o1["teaching_mode"], o1["stats"]["accumulated_step_penalty"], o1["stats"]["hint_count"]) == ("socratic", 1, 0)
        assert (o2["teaching_mode"], o2["stats"]["accumulated_step_penalty"], o2["stats"]["hint_count"]) == ("socratic", 3, 0)
        assert (o3["teaching_mode"], o3["stats"]["accumulated_step_penalty"], o3["stats"]["hint_count"]) == ("hint", 5, 1)

        # Qua bước 2 nhờ meta["step_correct"] = True
        _run_bridge_turn(
            db_session,
            sess.id,
            "bước 1 đúng rồi ạ",
            router_meta_updates={"step_correct": True, "inferred_emotion": "GUIDING"},
            reply_text="Rất tốt! Tiếp theo em tính bước 2 nhé?",
        )

        stats = db_session.query(models.SessionStats).filter(
            models.SessionStats.session_id == sess.id
        ).first()
        db_session.refresh(stats)
        assert stats.step_wrong_count == 0
        assert stats.accumulated_step_penalty == 5
        assert stats.hint_count == 1

        # Bước 2 sai lần 1 -> accumulated_step_penalty = 6
        ev4 = _run_bridge_turn(
            db_session,
            sess.id,
            "bước 2 sai lần 1",
            route_result={"selected_agent": "MISCONCEPTION", "routing_scratchpad": "w4", "task_description": "t", "emotion_flag": "WRONG"},
        )
        o4 = [d for e, d in ev4 if e == "orchestrator"][0]
        assert o4["teaching_mode"] == "socratic"
        assert o4["stats"]["step_wrong_count"] == 1
        assert o4["stats"]["accumulated_step_penalty"] == 6
        assert o4["stats"]["hint_count"] == 1

        # Lưu điểm -> score = 100 - 6 = 94
        rec = save_independence_score(
            db=db_session,
            session_id=sess.id,
            student_id=TEST_STUDENT_ID,
            problem_text_input=f"Tìm x biết 3(x + 2) = 21 ({uuid.uuid4().hex[:6]})",
            solving_time_seconds=60,
        )
        assert rec.step_penalty == 6
        assert rec.hints_used == 1
        assert rec.score == 94


def test_r2_m2_no_double_counting_and_rollback_on_gemini_correct_override(db_session):
    """
    R2:
    1) route_sync='WRONG' + meta['inferred_emotion']='WRONG' trong cùng 1 lượt -> chỉ tính 1 lần sai.
    2) route_sync='WRONG' (ghi tạm trước stream) nhưng Gemini override CORRECT -> rollback penalty/hint/mode.
    """
    sess = _create_session(db_session, "R2 double-count & rollback")

    # 1. Anti-double-counting
    _run_bridge_turn(
        db_session,
        sess.id,
        "em chọn 9",
        route_result={"selected_agent": "MISCONCEPTION", "routing_scratchpad": "w", "task_description": "t", "emotion_flag": "WRONG"},
        router_meta_updates={"inferred_emotion": "WRONG"},
    )
    stats = db_session.query(models.SessionStats).filter(
        models.SessionStats.session_id == sess.id
    ).first()
    db_session.refresh(stats)
    assert stats.step_wrong_count == 1
    assert stats.consecutive_wrong_count == 1
    assert stats.accumulated_step_penalty == 1

    # 2. Rollback khi pre-stream ghi WRONG nhưng post-stream Gemini xác nhận CORRECT
    _run_bridge_turn(
        db_session,
        sess.id,
        "x = 5",
        route_result={"selected_agent": "MISCONCEPTION", "routing_scratchpad": "false wrong", "task_description": "t", "emotion_flag": "WRONG"},
        router_meta_updates={"has_comprehension": True, "inferred_emotion": "CORRECT"},
        reply_text="Hoàn toàn chính xác! Đáp số là x = 5.",
    )
    db_session.refresh(stats)
    assert stats.step_wrong_count == 0
    assert stats.consecutive_wrong_count == 1
    assert stats.accumulated_step_penalty == 1
    assert stats.hint_count == 0
    assert stats.last_teaching_mode == "socratic"


def test_r2_m2_post_stream_wrong_does_not_mark_reveal_when_ai_did_not_reveal(db_session):
    """
    R2/R3: Nếu lượt chat chạy với teaching_mode != 'reveal' (VD socratic) nhưng hậu-stream
    inferred_emotion == 'WRONG' đẩy bộ đếm đến ngưỡng get_teaching_mode == 'reveal',
    KHÔNG được gán stats.last_teaching_mode = 'reveal' và KHÔNG phát ask_comprehension khi AI chưa hề reveal.
    """
    sess = _create_session(db_session, "R2 post-stream no false reveal")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=4,
        step_wrong_count=2,
        accumulated_step_penalty=3,
        hint_count=2,
        last_teaching_mode="hint",
    )
    db_session.add(stats)
    db_session.commit()

    # Pre-stream route_sync trả GUIDING -> teaching_mode = get_teaching_mode(2, 2) = "socratic"
    events = _run_bridge_turn(
        db_session,
        sess.id,
        "em tính ra 99",
        route_result={"selected_agent": "SCAFFOLDING_AGENT", "routing_scratchpad": "g", "task_description": "t", "emotion_flag": "GUIDING"},
        router_meta_updates={"inferred_emotion": "WRONG"},
        reply_text="Kết quả này chưa đúng, em kiểm tra lại bước nhân nhé?",
    )

    db_session.refresh(stats)
    assert stats.step_wrong_count == 3
    assert stats.accumulated_step_penalty == 5
    assert stats.last_teaching_mode == "hint"  # Không bị gán nhầm "reveal"
    assert not any(ev == "ask_comprehension" for ev, _ in events)


@pytest.mark.parametrize(
    "case_name,kwargs,expected",
    [
        (
            "praise_step_correct_true",
            dict(
                cleaned_text="Rất tốt! Tiếp theo em tính $\\square$ nhé?",
                raw_text="Rất tốt! Tiếp theo em tính $\\square$ nhé?",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SCAFFOLDING",
                user_query="x + 5 = 7",
                history_text="[USER]: 2(x+5)=14\n[MODEL]: ...",
                is_asking_for_example=False,
            ),
            True,
        ),
        (
            "tagged_step_correct_true",
            dict(
                cleaned_text="Ta có bước tiếp theo là $\\square$.",
                raw_text="Ta có bước tiếp theo là $\\square$. <!-- STUDENT_STATUS: STEP_CORRECT -->",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SCAFFOLDING",
                user_query="14 : 2 = 7",
                history_text="[USER]: ...\n[MODEL]: ...",
                is_asking_for_example=False,
            ),
            True,
        ),
        (
            "block_safety",
            dict(
                cleaned_text="Rất tốt, chào em!",
                raw_text="Rất tốt, chào em!",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SAFETY",
                user_query="chào thầy",
                history_text="[USER]: hi",
                is_asking_for_example=False,
            ),
            False,
        ),
        (
            "block_asking_example",
            dict(
                cleaned_text="Rất tốt, thầy cho ví dụ tương tự nhé?",
                raw_text="Rất tốt, thầy cho ví dụ tương tự nhé?",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SCAFFOLDING",
                user_query="cho em xin ví dụ",
                history_text="[USER]: ...\n[MODEL]: ...",
                is_asking_for_example=True,
            ),
            False,
        ),
        (
            "block_err_feedback",
            dict(
                cleaned_text="Đúng rồi phần đầu nhưng phần sau chưa đúng, em kiểm tra lại nhé?",
                raw_text="Đúng rồi phần đầu nhưng phần sau chưa đúng, em kiểm tra lại nhé?",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SCAFFOLDING",
                user_query="x = 9",
                history_text="[USER]: ...\n[MODEL]: ...",
                is_asking_for_example=False,
            ),
            False,
        ),
        (
            "block_hidden_prompt",
            dict(
                cleaned_text="Rất tốt, thầy giải thích lại cách dễ hiểu hơn nhé?",
                raw_text="Rất tốt, thầy giải thích lại cách dễ hiểu hơn nhé?",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SCAFFOLDING",
                user_query=orchestrator_bridge.HIDDEN_COMPREHENSION_PROMPTS[0],
                history_text="[USER]: ...\n[MODEL]: ...",
                is_asking_for_example=False,
            ),
            False,
        ),
        (
            "block_first_turn_empty_history",
            dict(
                cleaned_text="Rất tốt! Em bắt đầu bước 1 nhé?",
                raw_text="Rất tốt! Em bắt đầu bước 1 nhé?",
                inferred_emotion="GUIDING",
                is_comprehension=False,
                clean_target_agent="SCAFFOLDING",
                user_query="giải giúp em 2x = 4",
                history_text="",
                is_asking_for_example=False,
            ),
            False,
        ),
    ],
)
def test_r2_m2_router_detect_step_correct_guards(case_name, kwargs, expected):
    """Kiểm chứng bộ guard của router._detect_step_correct."""
    assert _detect_step_correct(**kwargs) is expected


# ------------------------------------------------------------------------------
# R3 (M2): Chưa hiểu 5 lần -> sticky reveal & -40đ qua /chat/comprehension + bridge
# ------------------------------------------------------------------------------


def test_r3_m2_five_not_understood_triggers_sticky_reveal_and_40_penalty(
    test_client, db_session
):
    """
    R3:
    - Bấm POST /chat/comprehension (understood=False) 4 lần -> last_teaching_mode vẫn 'socratic'.
    - Lần thứ 5 -> last_teaching_mode chuyển thành 'reveal'.
    - process_query_with_orchestrator ép teaching_mode='reveal' sticky dù step_wrong_count=0, hint_count=0
      và phát ask_comprehension (trigger='auto_reveal').
    - Khi bấm 'Đã hiểu' (understood=True) -> trừ 5*5 = 25đ (chưa hiểu) + 40đ (reveal) = 65đ -> score = 35đ.
    """
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, "R3 5x not understood")

        for idx in range(1, 5):
            r = test_client.post(
                "/chat/comprehension",
                json={"session_id": sess.id, "understood": False},
            )
            assert r.status_code == 200
            data = r.json()
            assert data["stats"]["not_understood_count"] == idx
            assert data["stats"]["last_teaching_mode"] == "socratic"

        r5 = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": False},
        )
        assert r5.status_code == 200
        d5 = r5.json()
        assert d5["stats"]["not_understood_count"] == 5
        assert d5["stats"]["last_teaching_mode"] == "reveal"

        # Lượt hidden prompt kế tiếp phải ép sticky teaching_mode='reveal' và phát ask_comprehension
        events = _run_bridge_turn(
            db_session,
            sess.id,
            orchestrator_bridge.HIDDEN_COMPREHENSION_PROMPTS[1],
            reply_text="Thầy trình bày chi tiết từng bước: x = 5.",
        )
        orch_ev = [d for ev, d in events if ev == "orchestrator"][0]
        assert orch_ev["teaching_mode"] == "reveal"
        assert orch_ev["stats"]["not_understood_count"] == 5
        assert orch_ev["stats"]["last_teaching_mode"] == "reveal"

        ask_ev = [d for ev, d in events if ev == "ask_comprehension"]
        assert len(ask_ev) == 1
        assert ask_ev[0]["trigger"] == "auto_reveal"

        # Bấm "Đã hiểu" -> trừ đúng 1 lần 40đ reveal + 5*5=25đ chưa hiểu -> 35đ
        r_yes = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": True},
        )
        assert r_yes.status_code == 200, r_yes.text
        ind = r_yes.json()["independence"]
        assert ind["not_understood_count"] == 5
        assert ind["reveal_penalty"] == 40
        assert ind["is_reveal"] is True
        assert ind["score"] == 35
        assert r_yes.json()["stats"]["not_understood_count"] == 0
        assert r_yes.json()["stats"]["last_teaching_mode"] == "socratic"


# ------------------------------------------------------------------------------
# R5 (M2): problem_started_at bỏ qua SAFETY và tính time_penalty qua /chat/comprehension
# ------------------------------------------------------------------------------


def test_r5_m2_problem_started_at_skips_safety_and_applies_time_penalty_on_comprehension(
    test_client, db_session
):
    """
    R5:
    - Chào hỏi (SAFETY_AGENT) KHÔNG gán problem_started_at.
    - Gửi đề toán (SCAFFOLDING_AGENT) mới bắt đầu gán problem_started_at.
    - Giả lập thời gian giải > 15 phút (1000s) / > 30 phút (2000s) -> POST /chat/comprehension (understood=True)
      trừ -5đ / -10đ khớp hoàn toàn giữa routers/independence.py và agents/independence_evaluator.py.
    """
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        sess = _create_session(db_session, "R5 skip safety")

        # 1. Lời chào đầu phiên -> SAFETY_AGENT -> problem_started_at vẫn là None
        _run_bridge_turn(
            db_session,
            sess.id,
            "Chào thầy ạ",
            route_result={
                "selected_agent": "SAFETY_AGENT",
                "routing_scratchpad": "greeting",
                "task_description": "chào học sinh",
                "emotion_flag": "GUIDING",
            },
            reply_text="Chào em! Em cần thầy giúp bài toán nào hôm nay?",
        )
        stats = db_session.query(models.SessionStats).filter(
            models.SessionStats.session_id == sess.id
        ).first()
        db_session.refresh(stats)
        assert stats.problem_started_at is None

        # 2. Gửi bài toán thực sự -> SCAFFOLDING_AGENT -> problem_started_at được gán
        _run_bridge_turn(
            db_session,
            sess.id,
            "Giải giúp em 2x + 4 = 10",
            route_result={
                "selected_agent": "SCAFFOLDING_AGENT",
                "routing_scratchpad": "math problem",
                "task_description": "hướng dẫn",
                "emotion_flag": "GUIDING",
            },
        )
        db_session.refresh(stats)
        assert stats.problem_started_at is not None

        # 3. Đặt lùi problem_started_at về 1000s trước (>15p) và bấm "Đã hiểu"
        stats.problem_started_at = datetime.now(timezone.utc) - timedelta(seconds=1000)
        db_session.commit()

        r_yes = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": True},
        )
        assert r_yes.status_code == 200
        ind = r_yes.json()["independence"]
        expected = eval_calculate_score(solving_time_seconds=ind["solving_time_seconds"])
        assert ind["time_penalty"] == 5 == expected["penalties"]["time_penalty"]
        assert ind["score"] == 95 == expected["score"]



# ==============================================================================
# Milestone 2 Integration & Unit Tests (R1, R2, R3, R5)
# ==============================================================================


def _parse_sse_events(raw_chunks):
    """Parse SSE text chunks thành danh sách [(event_name, payload_dict), ...]."""
    raw_text = "".join(raw_chunks)
    events = []
    for block in raw_text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        event_name = None
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())
        if event_name is not None and data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def _route_payload(selected_agent="SCAFFOLDING", emotion_flag="GUIDING", reason="test route"):
    return {
        "selected_agent": selected_agent,
        "routing_scratchpad": reason,
        "task_description": "Hướng dẫn từng bước theo phương pháp Socratic.",
        "emotion_flag": emotion_flag,
    }


# ------------------------------------------------------------------------------
# R1: Không reset hint_count / not_understood_count trước khi bấm "Đã hiểu",
#     chỉ reset đồng bộ toàn bộ 7 trường khi lưu điểm hoặc chuyển bài mới
# ------------------------------------------------------------------------------


def test_r1_update_stats_correct_resets_only_step_wrong_count(test_client, db_session):
    """R1 + R2: update_stats_on_answer(..., 'correct') chỉ reset step_wrong_count=0, giữ nguyên hint/wrong/not_understood/reveal."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R1 correct step only")
    started_at = datetime.now(timezone.utc) - timedelta(seconds=180)
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=4,
        step_wrong_count=2,
        accumulated_step_penalty=6,
        hint_count=1,
        not_understood_count=2,
        last_teaching_mode="hint",
        problem_started_at=started_at,
    )
    db_session.add(stats)
    db_session.commit()

    updated, mode = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "correct")
    assert mode == "socratic"
    assert updated.step_wrong_count == 0
    assert updated.consecutive_wrong_count == 4
    assert updated.accumulated_step_penalty == 6
    assert updated.hint_count == 1
    assert updated.not_understood_count == 2
    assert updated.last_teaching_mode == "hint"
    assert updated.problem_started_at is not None


def test_r1_ask_comprehension_preserves_hint_and_not_understood_before_understood(
    test_client, db_session
):
    """R1: Khi Gemini phát hiện hoàn thành bài và phát ask_comprehension, KHÔNG reset hint_count/not_understood trước khi bấm 'Đã hiểu'."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R1 ask_comprehension preserve")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=3,
        step_wrong_count=2,
        accumulated_step_penalty=5,
        hint_count=1,
        not_understood_count=2,
        last_teaching_mode="hint",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=90),
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None:
            meta["has_comprehension"] = True
            meta["inferred_emotion"] = "CORRECT"
        yield "Chính xác! Kết quả là x = 2."

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("SCAFFOLDING", "GUIDING")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        raw = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="x = 2 ạ",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
            )
        )

    events = _parse_sse_events(raw)
    ask_events = [payload for name, payload in events if name == "ask_comprehension"]
    assert len(ask_events) == 1
    ask_stats = ask_events[0]["stats"]
    assert ask_stats["hint_count"] == 1
    assert ask_stats["not_understood_count"] == 2
    assert ask_stats["accumulated_step_penalty"] == 5
    assert ask_stats["consecutive_wrong_count"] == 3
    assert ask_stats["step_wrong_count"] == 0

    db_session.refresh(stats)
    assert stats.hint_count == 1
    assert stats.not_understood_count == 2
    assert stats.accumulated_step_penalty == 5
    assert stats.consecutive_wrong_count == 3
    assert stats.step_wrong_count == 0


def test_r1_post_chat_comprehension_understood_resets_all_7_stats_and_returns_details(
    test_client, db_session
):
    """R1 + R2 + R3 + R5: POST /chat/comprehension (understood=True) lưu đủ breakdown mới và reset đồng bộ cả 7 trường."""
    sess = _create_session(db_session, "R1 POST comprehension full reset")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=4,
        step_wrong_count=1,
        accumulated_step_penalty=6,
        hint_count=1,
        not_understood_count=2,
        last_teaching_mode="hint",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=1000),
    )
    db_session.add(stats)
    db_session.commit()

    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        resp = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": True},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ind = body["independence"]
    # 100 - 6 (step) - 10 (2*5 chưa hiểu) - 5 (>900s) - 0 (not reveal) = 79
    assert ind["score"] == 79
    assert ind["step_penalty"] == 6
    assert ind["time_penalty"] == 5
    assert ind["reveal_penalty"] == 0
    assert ind["is_reveal"] is False
    assert ind["solving_time_seconds"] >= 995

    res_stats = body["stats"]
    assert res_stats["consecutive_wrong_count"] == 0
    assert res_stats["step_wrong_count"] == 0
    assert res_stats["accumulated_step_penalty"] == 0
    assert res_stats["hint_count"] == 0
    assert res_stats["not_understood_count"] == 0
    assert res_stats["last_teaching_mode"] == "socratic"

    db_session.refresh(stats)
    assert stats.consecutive_wrong_count == 0
    assert stats.step_wrong_count == 0
    assert stats.accumulated_step_penalty == 0
    assert stats.hint_count == 0
    assert stats.not_understood_count == 0
    assert stats.last_teaching_mode == "socratic"
    assert stats.problem_started_at is None


def test_r1_switching_problem_resets_all_stats_and_starts_timer(test_client, db_session):
    """R1 + R5: Khi chuyển sang bài mới, reset đồng bộ cả not_understood_count/last_teaching_mode/step và đặt lại problem_started_at."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R1 switch problem")
    old_start = datetime.now(timezone.utc) - timedelta(hours=2)
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=0,
        step_wrong_count=0,
        accumulated_step_penalty=5,
        hint_count=0,
        not_understood_count=4,
        last_teaching_mode="reveal",
        problem_started_at=old_start,
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        yield "Em hãy thử đọc đề bài mới này nhé: ô $\\square$ là số mấy?"

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("SCAFFOLDING", "GUIDING")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=True), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        raw = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="Giải giúp em bài mới: 3x + 6 = 15",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
            )
        )

    events = _parse_sse_events(raw)
    orch = next(payload for name, payload in events if name == "orchestrator")
    assert orch["teaching_mode"] == "socratic"
    assert orch["stats"]["not_understood_count"] == 0
    assert orch["stats"]["accumulated_step_penalty"] == 0
    assert orch["stats"]["last_teaching_mode"] == "socratic"

    db_session.refresh(stats)
    assert stats.consecutive_wrong_count == 0
    assert stats.step_wrong_count == 0
    assert stats.accumulated_step_penalty == 0
    assert stats.hint_count == 0
    assert stats.not_understood_count == 0
    assert stats.last_teaching_mode == "socratic"
    assert stats.problem_started_at is not None
    started_utc = (
        stats.problem_started_at.replace(tzinfo=timezone.utc)
        if stats.problem_started_at.tzinfo is None
        else stats.problem_started_at
    )
    assert started_utc > old_start


def test_r1_process_comprehension_response_refreshes_stats_and_single_done(
    test_client, db_session
):
    """R1: process_comprehension_response(understood=True) trả về stats đã reset và đúng 1 event: done."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R1 process_comprehension_response")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=2,
        step_wrong_count=1,
        accumulated_step_penalty=3,
        hint_count=1,
        not_understood_count=1,
        last_teaching_mode="socratic",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
    )
    db_session.add(stats)
    db_session.commit()

    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        raw = list(
            orchestrator_bridge.process_comprehension_response(
                session_id=sess.id,
                understood=True,
                db=db_session,
            )
        )

    events = _parse_sse_events(raw)
    done_events = [e for e in events if e[0] == "done"]
    ack_events = [payload for name, payload in events if name == "comprehension_ack"]
    assert len(done_events) == 1
    assert len(ack_events) == 1
    ack_stats = ack_events[0]["stats"]
    assert ack_stats["consecutive_wrong_count"] == 0
    assert ack_stats["step_wrong_count"] == 0
    assert ack_stats["accumulated_step_penalty"] == 0
    assert ack_stats["hint_count"] == 0
    assert ack_stats["not_understood_count"] == 0
    assert ack_stats["last_teaching_mode"] == "socratic"
    # 100 - 3 (step) - 5 (1 chưa hiểu) = 92
    assert ack_events[0]["independence"]["score"] == 92


# ------------------------------------------------------------------------------
# R2: Cộng dồn phạt từng bước (-1/-3/-5), reset step_wrong_count khi qua bước mới,
#     không cộng thêm -10đ/hint, chống double-counting & router step_correct
# ------------------------------------------------------------------------------


def test_r2_multi_step_wrong_correct_lifecycle_bridge_to_score(test_client, db_session):
    """
    R2 end-to-end DB + API:
    - Bước 1 sai 1 (-1), sai 2 (-3), sai 3 (đưa hint, tổng -5, hint_count=1, không -10đ/hint)
    - Qua bước 2: giải đúng bước 1 -> step_wrong_count=0, giữ accumulated_step_penalty=5
    - Bước 2 sai 1 (+1 => 6), sai 2 (+2 => 8)
    - Bấm Đã hiểu -> tổng điểm = 100 - 8 = 92đ.
    """
    import orchestrator_bridge

    sess = _create_session(db_session, "R2 multi step lifecycle")
    db_session.add(
        models.SessionStats(
            session_id=sess.id,
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
        )
    )
    db_session.commit()

    # Bước 1: sai 3 lần
    s, m1 = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "wrong")
    assert (s.step_wrong_count, s.accumulated_step_penalty, s.hint_count, m1) == (1, 1, 0, "socratic")

    s, m2 = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "wrong")
    assert (s.step_wrong_count, s.accumulated_step_penalty, s.hint_count, m2) == (2, 3, 0, "socratic")

    s, m3 = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "wrong")
    assert (s.step_wrong_count, s.accumulated_step_penalty, s.hint_count, m3) == (3, 5, 1, "hint")

    # Giải đúng bước 1 -> sang bước 2
    s, mc = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "correct")
    assert s.step_wrong_count == 0
    assert s.accumulated_step_penalty == 5
    assert s.hint_count == 1
    assert s.consecutive_wrong_count == 3

    # Bước 2: sai 2 lần
    s, m4 = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "wrong")
    assert (s.step_wrong_count, s.accumulated_step_penalty, s.hint_count, m4) == (1, 6, 1, "socratic")

    s, m5 = orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "wrong")
    assert (s.step_wrong_count, s.accumulated_step_penalty, s.hint_count, m5) == (2, 8, 1, "socratic")

    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        resp = test_client.post("/chat/comprehension", json={"session_id": sess.id, "understood": True})
    assert resp.status_code == 200, resp.text
    ind = resp.json()["independence"]
    assert ind["score"] == 92
    assert ind["step_penalty"] == 8
    assert ind["hints_used"] == 1
    assert ind["reveal_penalty"] == 0


def test_r2_anti_double_counting_explicit_answer_status(test_client, db_session):
    """R2: Khi truyền answer_status='wrong', route_sync='WRONG' và meta.inferred_emotion='WRONG' không được trừ lặp."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R2 anti double count explicit")
    stats = models.SessionStats(session_id=sess.id)
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None:
            meta["inferred_emotion"] = "WRONG"
        yield "Em kiểm tra lại phép tính này nhé?"

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("MISCONCEPTION", "WRONG")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="x = 99",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
                answer_status="wrong",
            )
        )

    db_session.refresh(stats)
    assert stats.step_wrong_count == 1
    assert stats.consecutive_wrong_count == 1
    assert stats.accumulated_step_penalty == 1


def test_r2_answer_status_none_route_sync_wrong_updates_before_stream_without_double_count(
    test_client, db_session
):
    """
    R2: Khi answer_status=None và đã sai 2 lần ở bước hiện tại, route_sync trả WRONG
    phải cập nhật step_wrong_count=3 TRƯỚC stream để event orchestrator bật mode='hint' ngay lượt này,
    và KHÔNG cộng trùng khi meta['inferred_emotion'] == 'WRONG'.
    """
    import orchestrator_bridge

    sess = _create_session(db_session, "R2 route_sync wrong pre-stream")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=2,
        step_wrong_count=2,
        accumulated_step_penalty=3,
        hint_count=0,
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=30),
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None:
            meta["inferred_emotion"] = "WRONG"
        yield "Gợi ý bước này là em chuyển +3 sang vế phải thành -3, vậy 2x = 7 - 3 = \\square?"

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("MISCONCEPTION", "WRONG")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        raw = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="em ra 10",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
                answer_status=None,
            )
        )

    events = _parse_sse_events(raw)
    orch = next(payload for name, payload in events if name == "orchestrator")
    assert orch["teaching_mode"] == "hint"
    assert orch["stats"]["step_wrong_count"] == 3
    assert orch["stats"]["accumulated_step_penalty"] == 5
    assert orch["stats"]["hint_count"] == 1

    db_session.refresh(stats)
    assert stats.step_wrong_count == 3
    assert stats.consecutive_wrong_count == 3
    assert stats.accumulated_step_penalty == 5
    assert stats.hint_count == 1
    assert stats.last_teaching_mode == "hint"


def test_r2_answer_status_none_post_stream_inferred_wrong_never_forces_reveal_in_socratic_turn(
    test_client, db_session
):
    """
    R2 + R3: Nếu đầu lượt teaching_mode='socratic' (route_sync trả GUIDING), nhưng hậu kiểm
    meta['inferred_emotion'] == 'WRONG' dù hint_count đã là 2, KHÔNG được tự gán last_teaching_mode='reveal'
    vì AI chưa hề chạy chế độ reveal để giải hết bài.
    """
    import orchestrator_bridge

    sess = _create_session(db_session, "R2 post stream inferred wrong no reveal")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=6,
        step_wrong_count=2,
        accumulated_step_penalty=13,
        hint_count=2,
        last_teaching_mode="hint",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None:
            meta["inferred_emotion"] = "WRONG"
        yield "Bước này chưa đúng, em kiểm tra lại dấu nhé?"

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("SCAFFOLDING", "GUIDING")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        raw = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="x = 99",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
                answer_status=None,
            )
        )

    events = _parse_sse_events(raw)
    assert not any(name == "ask_comprehension" for name, _ in events)

    db_session.refresh(stats)
    assert stats.step_wrong_count == 3
    assert stats.accumulated_step_penalty == 15
    assert stats.last_teaching_mode != "reveal"


def test_r2_answer_status_none_meta_step_correct_resets_only_step_wrong_count(
    test_client, db_session
):
    """R2: Khi meta['step_correct']=True (qua bước giải mới), reset step_wrong_count=0 nhưng giữ accumulated_step_penalty."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R2 meta step_correct")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=2,
        step_wrong_count=2,
        accumulated_step_penalty=3,
        hint_count=0,
        last_teaching_mode="socratic",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=45),
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None:
            meta["step_correct"] = True
            meta["inferred_emotion"] = "GUIDING"
            meta["has_comprehension"] = False
        yield "Đúng rồi! Bây giờ em tính tiếp $x = 4 : \\square$ nhé?"

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("SCAFFOLDING", "GUIDING")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="2x = 4",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
                answer_status=None,
            )
        )

    db_session.refresh(stats)
    assert stats.step_wrong_count == 0
    assert stats.accumulated_step_penalty == 3
    assert stats.consecutive_wrong_count == 2


@pytest.mark.parametrize(
    "target_agent,history_text,user_query,ai_text,expected_step_correct",
    [
        (
            "SCAFFOLDING_AGENT",
            "[USER]: Tìm x biết 2x + 3 = 7\n[AGENT_TUTOR]: Bước 1 em chuyển +3 sang vế phải thì 2x = 7 \\square 3?",
            "2x = 4 ạ",
            "Đúng rồi! Em làm bước đầu rất tốt. Bây giờ với $2x = 4$, em tính $x = 4 : 2 = \\square$ là bao nhiêu?",
            True,
        ),
        (
            "SCAFFOLDING_AGENT",
            "[USER]: Tìm x biết 2x + 3 = 7",
            "2x = 10",
            "Em chuyển vế đúng hướng nhưng kết quả chưa đúng nhé, em kiểm tra lại phép trừ $7 - 3$ xem bằng mấy?",
            False,
        ),
        (
            "SCAFFOLDING_AGENT",
            "[USER]: Tìm x biết 2x + 3 = 7",
            "Cho em ví dụ tương tự đi thầy",
            "Rất tốt! Thầy lấy ví dụ $3x + 2 = 11 \\Rightarrow 3x = 9 \\Rightarrow x = 3$. Bây giờ em áp dụng vào bài của mình thử xem nhé?",
            False,
        ),
        (
            "SAFETY_AGENT",
            "[USER]: Chào thầy",
            "Chào thầy ạ",
            "Chào em! Hôm nay em muốn thầy hướng dẫn bài toán nào?",
            False,
        ),
    ],
)
def test_r2_router_step_correct_detection(
    target_agent, history_text, user_query, ai_text, expected_step_correct
):
    """R2: Kiểm chứng router.py chỉ bật meta['step_correct']=True khi học sinh đúng bước trung gian & đang dẫn dắt tiếp."""
    from router import agent_router

    meta = {"has_comprehension": False, "step_correct": False}
    if target_agent == "SAFETY_AGENT":
        with patch("router.stream_with_telemetry", return_value=iter([ai_text])), \
             patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}):
            list(
                agent_router(
                    target_agent=target_agent,
                    task_description="Chào hỏi",
                    history_text=history_text,
                    user_query=user_query,
                    meta=meta,
                )
            )
    else:
        mock_response = MagicMock()
        mock_response.text = ai_text
        with patch("router.genai.GenerativeModel") as mock_model_cls, \
             patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}):
            mock_instance = MagicMock()
            mock_instance.generate_content.return_value = mock_response
            mock_model_cls.return_value = mock_instance
            list(
                agent_router(
                    target_agent=target_agent,
                    task_description="Hướng dẫn học sinh",
                    history_text=history_text,
                    user_query=user_query,
                    meta=meta,
                )
            )

    assert meta["step_correct"] is expected_step_correct


# ------------------------------------------------------------------------------
# R3: 5 lần bấm "Chưa hiểu" hoặc teaching_mode == "reveal" trừ 40đ + bypass cooldown
# ------------------------------------------------------------------------------


def test_r3_five_not_understood_clicks_trigger_reveal_40_via_api(test_client, db_session):
    """
    R3 API: Bấm 'Chưa hiểu' 5 lần qua POST /chat/comprehension (understood=False)
    -> Lần 5 đặt last_teaching_mode='reveal'; khi bấm 'Đã hiểu' bị trừ 5*5=25đ + 40đ reveal = 35đ.
    """
    sess = _create_session(db_session, "R3 5x not understood")
    db_session.add(
        models.SessionStats(
            session_id=sess.id,
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
        )
    )
    db_session.commit()

    for idx in range(1, 6):
        resp = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": False},
        )
        assert resp.status_code == 200, resp.text
        st = resp.json()["stats"]
        assert st["not_understood_count"] == idx
        if idx < 5:
            assert st["last_teaching_mode"] == "socratic"
        else:
            assert st["last_teaching_mode"] == "reveal"

    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        done_resp = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": True},
        )
    assert done_resp.status_code == 200, done_resp.text
    ind = done_resp.json()["independence"]
    # 100 - 25 (5*5) - 40 (reveal) = 35
    assert ind["score"] == 35
    assert ind["not_understood_count"] == 5
    assert ind["reveal_penalty"] == 40
    assert ind["is_reveal"] is True


def test_r3_orchestrator_endpoint_bypasses_cooldown_for_hidden_comprehension_prompts(
    test_client, db_session
):
    """
    R3 + R5: POST /chat/orchestrator bỏ qua Socratic Cool-Down 5s cho HIDDEN_COMPREHENSION_PROMPTS
    (prompt ngầm khi bấm 'Chưa hiểu' lần 1 và lần 5), nhưng vẫn chặn 429 cho câu hỏi thường.
    """
    from redis_client import get_redis
    from services.rate_limiter_service import RateLimiterService, _fallback_memory_limiter

    sess = _create_session(db_session, "R3 bypass cooldown hidden prompt")
    hidden_prompts = [
        "Hoc sinh chua hieu cach giai thich tren. Hay giai thich lai theo cach khac, don gian va de hieu hon.",
        "Hoc sinh van chua hieu sau nhieu lan giai thich. Hay dua ra dap an chinh xac va giai thich tung buoc that ro rang.",
    ]

    prev_redis_override = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: None
    try:
        # Ghi nhận AI vừa trả lời xong (trong vòng < 5s)
        RateLimiterService.record_ai_completion_sync(sess.id)

        # 1. Prompt thường của học sinh trong < 5s phải bị chặn 429 SOCRATIC_COOL_DOWN
        blocked = test_client.post(
            "/chat/orchestrator",
            json={"session_id": sess.id, "prompt": "em ra x = 5"},
        )
        assert blocked.status_code == 429
        assert blocked.json()["detail"]["reason"] == "SOCRATIC_COOL_DOWN"

        # 2. Hai hidden comprehension prompts phải đi qua cooldown 5s thành công (200)
        def fake_stream(*args, **kwargs):
            yield f"event: message\ndata: {json.dumps({'text': 'Thầy giải thích lại nhé'})}\n\n"
            yield f"event: done\ndata: {json.dumps({'emotion': 'suggesting'})}\n\n"

        with patch("orchestrator_bridge.process_query_with_orchestrator", side_effect=fake_stream):
            for hp in hidden_prompts:
                RateLimiterService.record_ai_completion_sync(sess.id)
                ok_resp = test_client.post(
                    "/chat/orchestrator",
                    json={"session_id": sess.id, "prompt": hp},
                )
                assert ok_resp.status_code == 200, ok_resp.text
    finally:
        with _fallback_memory_limiter._lock:
            _fallback_memory_limiter._cooldowns.pop(sess.id, None)
        if prev_redis_override is not None:
            app.dependency_overrides[get_redis] = prev_redis_override
        else:
            app.dependency_overrides.pop(get_redis, None)


def test_r3_auto_reveal_mode_persists_sticky_reveal_until_understood(
    test_client, db_session
):
    """
    R3: Khi hết 2 hint và sai thêm bước dẫn tới teaching_mode='reveal', last_teaching_mode='reveal'
    giữ nguyên trạng thái sticky qua lượt sau và khi bấm 'Đã hiểu' trừ thẳng 40đ.
    """
    import orchestrator_bridge

    sess = _create_session(db_session, "R3 sticky auto_reveal")
    stats = models.SessionStats(
        session_id=sess.id,
        consecutive_wrong_count=6,
        step_wrong_count=2,
        accumulated_step_penalty=13,
        hint_count=2,
        not_understood_count=0,
        last_teaching_mode="hint",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        yield "Thầy trình bày lời giải chi tiết từng bước: x = 2."

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("MISCONCEPTION", "WRONG")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        raw = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="em vẫn làm sai",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
                answer_status=None,
            )
        )

    events = _parse_sse_events(raw)
    orch = next(payload for name, payload in events if name == "orchestrator")
    ask = next(payload for name, payload in events if name == "ask_comprehension")
    assert orch["teaching_mode"] == "reveal"
    assert ask["trigger"] == "auto_reveal"

    db_session.refresh(stats)
    assert stats.last_teaching_mode == "reveal"
    assert stats.accumulated_step_penalty == 15

    # Trạng thái reveal phải sticky dù có lượt correct trước khi bấm Đã hiểu
    orchestrator_bridge.update_stats_on_answer(db_session, sess.id, "correct")
    db_session.refresh(stats)
    assert stats.last_teaching_mode == "reveal"

    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        resp = test_client.post("/chat/comprehension", json={"session_id": sess.id, "understood": True})
    assert resp.status_code == 200, resp.text
    ind = resp.json()["independence"]
    # 100 - 15 (step) - 40 (reveal) = 45
    assert ind["score"] == 45
    assert ind["reveal_penalty"] == 40
    assert ind["is_reveal"] is True


# ------------------------------------------------------------------------------
# R5: Không tính nhầm problem_started_at từ lời chào SAFETY đầu phiên
# ------------------------------------------------------------------------------


def test_r5_safety_greeting_does_not_start_problem_timer_until_math_problem(
    test_client, db_session
):
    """R5: Lời chào SAFETY đầu phiên giữ problem_started_at=None; chỉ bắt đầu bấm giờ khi học sinh gửi bài toán."""
    import orchestrator_bridge

    sess = _create_session(db_session, "R5 skip safety greeting timer")

    def fake_router(*args, **kwargs):
        yield "Chào em!"

    # Lượt 1: Chào hỏi (SAFETY)
    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("SAFETY", "GUIDING", "greeting")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="Chào thầy ạ",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
            )
        )

    stats = db_session.query(models.SessionStats).filter(models.SessionStats.session_id == sess.id).first()
    assert stats is not None
    assert stats.problem_started_at is None

    # Lượt 2: Gửi đề bài toán (SCAFFOLDING) -> mới khởi tạo problem_started_at
    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("SCAFFOLDING", "GUIDING", "math problem")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="Giải giúp em bài 2x + 3 = 7",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
            )
        )

    db_session.refresh(stats)
    assert stats.problem_started_at is not None


def test_r3_reveal_with_comprehension_check_not_rolled_back(test_client, db_session):
    """
    Regression (Gate 2 Challenger):
    Khi học sinh đã dùng hết MAX_HINTS=2 (hint_count=2, step_wrong_count=2, accumulated_step_penalty=8,
    consecutive_wrong_count=5, last_teaching_mode='hint') và trả lời sai lần 3 với answer_status=None
    (route_sync trả emotion_flag='WRONG'), teaching_mode chuyển sang 'reveal', agent_router giải chi tiết
    rồi xuất [COMPREHENSION_CHECK] (meta['has_comprehension']=True, meta['inferred_emotion']='CORRECT').
    Post-stream TUYỆT ĐỐI KHÔNG được rollback last_teaching_mode về 'hint' hay accumulated_step_penalty về 8.
    """
    import orchestrator_bridge

    sess = _create_session(db_session, "R3 reveal + COMPREHENSION_CHECK no rollback")
    stats = models.SessionStats(
        session_id=sess.id,
        hint_count=2,
        step_wrong_count=2,
        accumulated_step_penalty=8,
        consecutive_wrong_count=5,
        not_understood_count=0,
        last_teaching_mode="hint",
        problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
    )
    db_session.add(stats)
    db_session.commit()

    def fake_router(*args, **kwargs):
        meta = kwargs.get("meta")
        if meta is not None:
            meta["has_comprehension"] = True
            meta["inferred_emotion"] = "CORRECT"
        yield "Thầy trình bày lời giải chi tiết từng bước: 2x + 3 = 7 => x = 2."

    with patch("orchestrator_bridge._agent.route_sync", return_value=_route_payload("MISCONCEPTION", "WRONG")), \
         patch("orchestrator_bridge._agent._is_new_problem_switch", return_value=False), \
         patch("orchestrator_bridge.agent_router", side_effect=fake_router), \
         patch("orchestrator_bridge.update_session_active_interval"):
        raw = list(
            orchestrator_bridge.process_query_with_orchestrator(
                user_query="em chịu, vẫn ra x = 9",
                session_id=sess.id,
                db=db_session,
                background_tasks=None,
                answer_status=None,
            )
        )

    events = _parse_sse_events(raw)
    orch = next(payload for name, payload in events if name == "orchestrator")
    ask = next(payload for name, payload in events if name == "ask_comprehension")

    # 1. event: orchestrator phải là reveal
    assert orch["teaching_mode"] == "reveal"
    assert orch["stats"]["last_teaching_mode"] == "reveal"

    # 2. event: ask_comprehension giữ nguyên auto_reveal, last_teaching_mode='reveal' và accumulated_step_penalty=10
    assert ask["trigger"] == "auto_reveal"
    assert ask["stats"]["last_teaching_mode"] == "reveal"
    assert ask["stats"]["accumulated_step_penalty"] == 10

    db_session.refresh(stats)
    assert stats.last_teaching_mode == "reveal"
    assert stats.accumulated_step_penalty == 10

    # 3. Khi bấm "Đã hiểu" (POST /chat/comprehension understood=True): bị trừ 10đ bước + 40đ reveal -> 50đ
    with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
        resp = test_client.post(
            "/chat/comprehension",
            json={"session_id": sess.id, "understood": True},
        )
    assert resp.status_code == 200, resp.text
    ind = resp.json()["independence"]
    assert ind["is_reveal"] is True
    assert ind["reveal_penalty"] == 40
    assert ind["step_penalty"] == 10
    assert ind["score"] == 50
