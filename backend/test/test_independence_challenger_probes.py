"""
Gate 2 Empirical Challenger & Boundary/Edge-Case Probes (R1-R5).
Deterministic regression tests using strictly unique uuid.uuid4() DB records
with guaranteed cleanup in finally blocks.
"""

import json
import os
import sys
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

import models
from database import SessionLocal
from agents.independence_evaluator import (
    calculate_independence_score as eval_calculate_score,
    calculate_step_penalty,
    calculate_time_penalty,
    evaluate_independence,
    export_independence_json,
)
from deduplication import check_problem_deduplication, compute_problem_hash
from routers.independence import (
    calculate_independence_score as router_calculate_score,
    save_independence_score,
)
from schemas import ProblemClassificationResult


# ==============================================================================
# Helpers for isolated DB records (uuid4 per test)
# ==============================================================================


def _make_isolated_student_and_session(db, title: str = "Challenger Probe"):
    student_id = f"probe-stu-{uuid.uuid4().hex}"
    username = f"probe_u_{uuid.uuid4().hex[:12]}"
    user = models.User(
        id=student_id,
        username=username,
        email=f"{student_id}@probe.local",
        hashed_password="probe_password",
        role="STUDENT",
        grade=5,
    )
    db.add(user)
    db.commit()

    sess = models.Session(
        id=uuid.uuid4().hex,
        user_id=student_id,
        title=title,
    )
    db.add(sess)
    db.commit()
    return student_id, sess


def _cleanup_student(db, student_id: str):
    try:
        db.rollback()
    except Exception:
        pass
    try:
        db.query(models.IndependenceScore).filter(
            models.IndependenceScore.student_id == student_id
        ).delete(synchronize_session=False)
        session_ids_q = db.query(models.Session.id).filter(
            models.Session.user_id == student_id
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
            models.Session.user_id == student_id
        ).delete(synchronize_session=False)
        db.query(models.User).filter(
            models.User.id == student_id
        ).delete(synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()
        raise


def _parse_sse_events(raw_chunks):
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


def _route_payload(selected_agent="SCAFFOLDING", emotion_flag="GUIDING", reason="probe"):
    return {
        "selected_agent": selected_agent,
        "routing_scratchpad": reason,
        "task_description": "Hướng dẫn từng bước theo phương pháp Socratic.",
        "emotion_flag": emotion_flag,
    }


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
# Probe 1: Boundary & invariant probes on independence_evaluator.py & routers/independence.py
# ==============================================================================


@pytest.mark.parametrize(
    "step_wrong_count,expected",
    [
        (-1, 0),
        (0, 0),
        (1, 1),
        (2, 3),
        (3, 5),
        (4, 5),
        (100, 5),
    ],
)
def test_probe1_calculate_step_penalty_boundaries(step_wrong_count, expected):
    assert calculate_step_penalty(step_wrong_count) == expected


@pytest.mark.parametrize(
    "seconds,expected_penalty",
    [
        (0, 0),
        (900, 0),
        (901, 5),
        (1800, 5),
        (1801, 10),
    ],
)
def test_probe1_time_penalty_boundaries_exact_parity(seconds, expected_penalty):
    assert calculate_time_penalty(seconds) == expected_penalty

    ev = evaluate_independence(solving_time_seconds=seconds)
    ev_dict = eval_calculate_score(solving_time_seconds=seconds)
    rt_dict = router_calculate_score(solving_time_seconds=seconds)
    exported = json.loads(export_independence_json(solving_time_seconds=seconds))

    expected_score = 100 - expected_penalty
    assert ev.time_penalty == expected_penalty
    assert ev.score == expected_score
    assert ev_dict["penalties"]["time_penalty"] == expected_penalty
    assert ev_dict["score"] == expected_score
    assert rt_dict["time_penalty"] == expected_penalty
    assert rt_dict["score"] == expected_score
    assert rt_dict["raw_score"] == ev.raw_score
    assert rt_dict["level"] == ev.level
    assert exported["penalties"]["time_penalty"] == expected_penalty
    assert exported["score"] == expected_score


def test_probe1_reveal_not_understood_floor_and_max_score_cap():
    # not_understood_count 4 vs 5 vs 6 without explicit is_reveal
    ev4 = evaluate_independence(not_understood_count=4, is_reveal=False, step_penalty=0, solving_time_seconds=0)
    ev5 = evaluate_independence(not_understood_count=5, is_reveal=False, step_penalty=0, solving_time_seconds=0)
    ev6 = evaluate_independence(not_understood_count=6, is_reveal=False, step_penalty=0, solving_time_seconds=0)
    assert (ev4.reveal_penalty, ev4.is_reveal, ev4.score) == (0, False, 80)
    assert (ev5.reveal_penalty, ev5.is_reveal, ev5.score) == (40, True, 35)
    assert (ev6.reveal_penalty, ev6.is_reveal, ev6.score) == (40, True, 30)

    # Combined reveal + not_understood + step_penalty + time_penalty -> floor 30
    ev_floor = evaluate_independence(
        hints_used=2,
        not_understood_count=6,
        solving_time_seconds=1801,
        repeat_count=1,
        step_penalty=15,
        is_reveal=True,
    )
    rt_floor = router_calculate_score(
        hints_used=2,
        not_understood_count=6,
        solving_time_seconds=1801,
        repeat_count=1,
        step_penalty=15,
        is_reveal=True,
    )
    assert ev_floor.raw_score == 100 - (15 + 30 + 40 + 10) == 5
    assert ev_floor.score == 30
    assert rt_floor["raw_score"] == 5
    assert rt_floor["score"] == 30

    # max_score cap for repeat_count 1..10 (perfect raw_score=100 vs penalized raw_score)
    for repeat_count in range(1, 11):
        expected_cap = max(30, 100 - (repeat_count - 1) * 10)
        ev_rep = evaluate_independence(repeat_count=repeat_count, step_penalty=0)
        rt_rep = router_calculate_score(repeat_count=repeat_count, step_penalty=0)
        assert ev_rep.max_score == expected_cap
        assert ev_rep.score == expected_cap
        assert rt_rep["max_score"] == expected_cap
        assert rt_rep["score"] == expected_cap
        assert rt_rep["is_repeat"] is (repeat_count > 1)

        # When raw_score < max_score (e.g. reveal=True -> raw_score=60), min(max_score, 60) capped by repeat_count >= 6
        ev_rev_rep = evaluate_independence(repeat_count=repeat_count, step_penalty=0, is_reveal=True)
        rt_rev_rep = router_calculate_score(repeat_count=repeat_count, step_penalty=0, is_reveal=True)
        expected_rev_score = max(30, min(expected_cap, 60))
        assert ev_rev_rep.score == expected_rev_score
        assert rt_rev_rep["score"] == expected_rev_score


@pytest.mark.parametrize("step_pen", [None, 0, 1, 8, 15, -3])
@pytest.mark.parametrize("hints", [0, 1, 2, -1])
@pytest.mark.parametrize("not_understood", [0, 4, 5, 6])
@pytest.mark.parametrize("seconds", [0, 900, 901, 1800, 1801])
@pytest.mark.parametrize("is_reveal", [False, True])
def test_probe1_deduction_invariant_both_modules(step_pen, hints, not_understood, seconds, is_reveal):
    ev = evaluate_independence(
        hints_used=hints,
        not_understood_count=not_understood,
        solving_time_seconds=seconds,
        repeat_count=1,
        step_penalty=step_pen,
        is_reveal=is_reveal,
    )
    ev_dict = eval_calculate_score(
        hints_used=hints,
        not_understood_count=not_understood,
        solving_time_seconds=seconds,
        repeat_count=1,
        step_penalty=step_pen,
        is_reveal=is_reveal,
    )
    rt_dict = router_calculate_score(
        hints_used=hints,
        not_understood_count=not_understood,
        solving_time_seconds=seconds,
        repeat_count=1,
        step_penalty=step_pen,
        is_reveal=is_reveal,
    )

    total_deduction = (
        ev.hint_penalty
        + ev.step_penalty
        + ev.struggle_penalty
        + ev.reveal_penalty
        + ev.time_penalty
    )
    assert 100 - total_deduction == ev.raw_score
    assert ev.score == max(30, min(ev.max_score, ev.raw_score))

    if step_pen is None:
        assert ev.step_penalty == 0
        assert ev.hint_penalty == max(0, hints) * 5
    else:
        assert ev.hint_penalty == 0
        assert ev.step_penalty == max(0, step_pen)

    assert ev_dict["score"] == rt_dict["score"] == ev.score
    assert ev_dict["raw_score"] == rt_dict["raw_score"] == ev.raw_score
    assert ev_dict["penalties"]["hint_penalty"] == rt_dict["hint_penalty"] == ev.hint_penalty
    assert ev_dict["penalties"]["step_penalty"] == rt_dict["step_penalty"] == ev.step_penalty
    assert ev_dict["penalties"]["struggle_penalty"] == rt_dict["struggle_penalty"] == ev.struggle_penalty
    assert ev_dict["penalties"]["reveal_penalty"] == rt_dict["reveal_penalty"] == ev.reveal_penalty
    assert ev_dict["penalties"]["time_penalty"] == rt_dict["time_penalty"] == ev.time_penalty


# ==============================================================================
# Probe 2: 24-hour boundary probes on deduplication.py & save_independence_score
# ==============================================================================


@pytest.mark.parametrize("use_naive_utc", [False, True])
def test_probe2_24h_boundary_23h59m_vs_24h01m(use_naive_utc):
    db = SessionLocal()
    student_id, sess_old = _make_isolated_student_and_session(db, "Probe2 24h boundary")
    try:
        now_utc = datetime.now(timezone.utc)
        base_dt = now_utc.replace(tzinfo=None) if use_naive_utc else now_utc

        # --- Case A: 23h59m ago (inside 24h window -> Tier 1 EXACT_DUPLICATE) ---
        prob_inside = f"Tính diện tích hình chữ nhật 12cm x 5cm ({uuid.uuid4().hex})"
        hash_inside = compute_problem_hash(prob_inside)
        db.add(
            models.IndependenceScore(
                session_id=sess_old.id,
                student_id=student_id,
                score=100,
                problem_text=prob_inside,
                problem_hash=hash_inside,
                category="NEW_TOPIC",
                is_duplicate=False,
                friendly_parent_title="[Lớp 5] Hình học – Diện tích HCN",
                created_at=base_dt - timedelta(hours=23, minutes=59),
            )
        )
        db.commit()

        with patch("deduplication.classify_problem") as mock_classify:
            dedup_in = check_problem_deduplication(
                db=db, student_id=student_id, current_problem=prob_inside, grade=5
            )
            mock_classify.assert_not_called()
            assert dedup_in.category == "EXACT_DUPLICATE"
            assert dedup_in.is_repeated_query is True
            assert dedup_in.repeat_count == 2

            sess_in = models.Session(id=uuid.uuid4().hex, user_id=student_id, title="Inside 24h")
            db.add(sess_in)
            db.commit()

            saved_in = save_independence_score(
                db=db,
                session_id=sess_in.id,
                student_id=student_id,
                solving_time_seconds=60,
                problem_text_input=prob_inside,
            )
            mock_classify.assert_not_called()
            assert saved_in.repeat_count == 2
            assert saved_in.max_score == 90
            assert saved_in.is_duplicate is True
            assert saved_in.category == "EXACT_DUPLICATE"
            assert saved_in.is_duplicate == (saved_in.category == "EXACT_DUPLICATE")

        # --- Case B: 24h01m ago (outside 24h window -> Tier 1 older_match ISOMORPHIC_PRACTICE) ---
        prob_outside = f"Tìm x biết 4x - 8 = 12 ({uuid.uuid4().hex})"
        hash_outside = compute_problem_hash(prob_outside)
        sess_out_old = models.Session(id=uuid.uuid4().hex, user_id=student_id, title="Outside 24h old")
        db.add(sess_out_old)
        db.commit()
        db.add(
            models.IndependenceScore(
                session_id=sess_out_old.id,
                student_id=student_id,
                score=100,
                problem_text=prob_outside,
                problem_hash=hash_outside,
                category="NEW_TOPIC",
                is_duplicate=False,
                friendly_parent_title="[Lớp 5] Đại số – Tìm x",
                created_at=base_dt - timedelta(hours=24, minutes=1),
            )
        )
        db.commit()

        with patch("deduplication.classify_problem") as mock_classify:
            dedup_out = check_problem_deduplication(
                db=db, student_id=student_id, current_problem=prob_outside, grade=5
            )
            mock_classify.assert_not_called()
            assert dedup_out.category == "ISOMORPHIC_PRACTICE"
            assert dedup_out.is_repeated_query is False
            assert dedup_out.repeat_count == 1
            assert dedup_out.gentle_reminder is None

            sess_out_new = models.Session(id=uuid.uuid4().hex, user_id=student_id, title="Outside 24h new")
            db.add(sess_out_new)
            db.commit()

            saved_out = save_independence_score(
                db=db,
                session_id=sess_out_new.id,
                student_id=student_id,
                solving_time_seconds=60,
                problem_text_input=prob_outside,
            )
            mock_classify.assert_not_called()
            assert saved_out.repeat_count == 1
            assert saved_out.max_score == 100
            assert saved_out.is_duplicate is False
            assert saved_out.category == "ISOMORPHIC_PRACTICE"
            assert saved_out.is_duplicate == (saved_out.category == "EXACT_DUPLICATE")
            assert saved_out.score == 100
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe2_tier2_fallback_when_existing_count_24h_is_zero():
    db = SessionLocal()
    student_id, sess1 = _make_isolated_student_and_session(db, "Probe2 Tier2")
    try:
        # 1. Only an old (>24h) unrelated problem exists -> recent_records in Tier 2 is empty
        old_prob = f"Bài cũ 30 giờ trước: 1 + 1 = ? ({uuid.uuid4().hex})"
        db.add(
            models.IndependenceScore(
                session_id=sess1.id,
                student_id=student_id,
                score=100,
                problem_text=old_prob,
                problem_hash=compute_problem_hash(old_prob),
                category="NEW_TOPIC",
                is_duplicate=False,
                created_at=datetime.now(timezone.utc) - timedelta(hours=30),
            )
        )
        db.commit()

        false_dup_ai = ProblemClassificationResult(
            category="EXACT_DUPLICATE",
            confidence_score=0.9,
            reasoning="Hallucinated duplicate",
            is_repeated_query=True,
            repeat_count=2,
            gentle_reminder="Bài này giải rồi!",
            pedagogical_recommendation="Skip",
            friendly_parent_title="[Lớp 5] Số học – Phép cộng",
        )
        brand_new_prob = f"Tìm x biết 7x = 21 ({uuid.uuid4().hex})"
        with patch("deduplication.classify_problem", return_value=false_dup_ai) as mock_cls:
            res = check_problem_deduplication(
                db=db, student_id=student_id, current_problem=brand_new_prob, grade=5
            )
            mock_cls.assert_called_once()
            assert res.category == "ISOMORPHIC_PRACTICE"
            assert res.is_repeated_query is False
            assert res.repeat_count == 1
            assert res.gentle_reminder is None

        # 2. If another problem exists <24h (so recent_records is non-empty) AND Tier 2 returns EXACT_DUPLICATE,
        #    while existing_count_24h for current_hash == 0: save_independence_score still enforces
        #    is_duplicate == (category == "EXACT_DUPLICATE") == False and max_score == 100!
        recent_prob = f"Bài khác trong 24h: 5 + 6 = ? ({uuid.uuid4().hex})"
        sess2 = models.Session(id=uuid.uuid4().hex, user_id=student_id, title="Recent other")
        db.add(sess2)
        db.commit()
        db.add(
            models.IndependenceScore(
                session_id=sess2.id,
                student_id=student_id,
                score=100,
                problem_text=recent_prob,
                problem_hash=compute_problem_hash(recent_prob),
                category="NEW_TOPIC",
                is_duplicate=False,
                created_at=datetime.now(timezone.utc) - timedelta(hours=1),
            )
        )
        db.commit()

        sess3 = models.Session(id=uuid.uuid4().hex, user_id=student_id, title="Current")
        db.add(sess3)
        db.commit()
        another_new_prob = f"Tìm y biết 9y = 27 ({uuid.uuid4().hex})"
        with patch("deduplication.classify_problem", return_value=false_dup_ai):
            saved = save_independence_score(
                db=db,
                session_id=sess3.id,
                student_id=student_id,
                solving_time_seconds=45,
                problem_text_input=another_new_prob,
            )
            assert saved.repeat_count == 1
            assert saved.max_score == 100
            assert saved.is_duplicate is False
            assert saved.category == "ISOMORPHIC_PRACTICE"
            assert saved.is_duplicate == (saved.category == "EXACT_DUPLICATE")
            assert saved.gentle_reminder is None
            assert saved.score == 100
    finally:
        _cleanup_student(db, student_id)
        db.close()


# ==============================================================================
# Probe 3: Multi-step orchestrator_bridge.py & router.py state-machine probes
# ==============================================================================


def test_probe3_multistep_orchestrator_bridge_to_save_and_full_reset():
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe3 multistep")
    try:
        problem_text = f"Tìm x biết 2(x + 3) = 14 ({uuid.uuid4().hex[:6]})"

        def run_turn(query, route_agent, route_emo, ai_text, meta_override):
            def fake_router(*args, **kwargs):
                meta = kwargs.get("meta")
                if meta is not None:
                    meta.update(meta_override)
                yield ai_text

            with patch(
                "orchestrator_bridge._agent.route_sync",
                return_value=_route_payload(route_agent, route_emo),
            ), patch(
                "orchestrator_bridge._agent._is_new_problem_switch",
                return_value=False,
            ), patch(
                "orchestrator_bridge.agent_router", side_effect=fake_router
            ), patch(
                "orchestrator_bridge.update_session_active_interval"
            ):
                return _parse_sse_events(
                    list(
                        orchestrator_bridge.process_query_with_orchestrator(
                            user_query=query,
                            session_id=sess.id,
                            db=db,
                            background_tasks=None,
                            answer_status=None,
                        )
                    )
                )

        # Step 1: 3 wrongs -> wrong1 (1), wrong2 (3), wrong3 (5, hint_count=1, mode="hint")
        e1 = run_turn("x + 3 = 10", "MISCONCEPTION", "WRONG", "Em chia sai rồi, thử lại nhé?", {"inferred_emotion": "WRONG"})
        e2 = run_turn("x + 3 = 12", "MISCONCEPTION", "WRONG", "Vẫn chưa đúng, em kiểm tra phép chia 14 : 2?", {"inferred_emotion": "WRONG"})
        e3 = run_turn("x + 3 = 8", "MISCONCEPTION", "WRONG", "Gợi ý: em lấy 14 chia 2 sẽ ra $\\square$?", {"inferred_emotion": "WRONG"})

        orch3 = next(p for n, p in e3 if n == "orchestrator")
        assert orch3["teaching_mode"] == "hint"
        assert orch3["stats"]["step_wrong_count"] == 3
        assert orch3["stats"]["accumulated_step_penalty"] == 5
        assert orch3["stats"]["hint_count"] == 1

        # Step 1 solved (intermediate step_correct) -> resets step_wrong_count=0, keeps penalty=5, hint_count=1
        run_turn("x + 3 = 7", "SCAFFOLDING", "GUIDING", "Đúng rồi! Bây giờ em tính $x = 7 - 3 = \\square$?", {"step_correct": True, "inferred_emotion": "GUIDING", "has_comprehension": False})
        stats = db.query(models.SessionStats).filter(models.SessionStats.session_id == sess.id).first()
        db.refresh(stats)
        assert stats.step_wrong_count == 0
        assert stats.accumulated_step_penalty == 5
        assert stats.hint_count == 1
        assert stats.consecutive_wrong_count == 3

        # Step 2: 2 wrongs -> penalty 5 -> 6 -> 8
        run_turn("x = 10", "MISCONCEPTION", "WRONG", "Chưa đúng, em thử trừ lại $7 - 3$?", {"inferred_emotion": "WRONG"})
        run_turn("x = 5", "MISCONCEPTION", "WRONG", "Vẫn nhầm phép trừ rồi, thử lại nhé?", {"inferred_emotion": "WRONG"})
        db.refresh(stats)
        assert stats.step_wrong_count == 2
        assert stats.accumulated_step_penalty == 8
        assert stats.hint_count == 1

        # Final solve (has_comprehension=True) -> verify hint_count STILL 1 & accumulated_step_penalty STILL 8 BEFORE "Đã hiểu"
        e_final = run_turn("x = 4", "SCAFFOLDING", "GUIDING", "Hoàn toàn chính xác! $x = 4$.", {"has_comprehension": True, "inferred_emotion": "CORRECT"})
        ask = next(p for n, p in e_final if n == "ask_comprehension")
        assert ask["stats"]["hint_count"] == 1
        assert ask["stats"]["accumulated_step_penalty"] == 8
        assert ask["stats"]["step_wrong_count"] == 0

        db.refresh(stats)
        assert stats.hint_count == 1
        assert stats.accumulated_step_penalty == 8
        assert stats.step_wrong_count == 0

        # Click "Đã hiểu" -> save score -> verify score == 92 and all 7 SessionStats reset
        with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
            rec = save_independence_score(
                db=db,
                session_id=sess.id,
                student_id=student_id,
                problem_text_input=problem_text,
            )
        assert rec.score == 92
        assert rec.step_penalty == 8
        assert rec.hints_used == 1
        assert rec.reveal_penalty == 0
        assert rec.is_reveal is False

        db.refresh(stats)
        assert stats.consecutive_wrong_count == 0
        assert stats.step_wrong_count == 0
        assert stats.accumulated_step_penalty == 0
        assert stats.hint_count == 0
        assert stats.not_understood_count == 0
        assert stats.last_teaching_mode == "socratic"
        assert stats.problem_started_at is None
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe3_prestream_wrong_overridden_by_gemini_correct_rolls_back():
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe3 rollback false wrong")
    try:
        # Start in hint zone (step_wrong=2, hint_count=1): a false pre-stream wrong lands in "hint" (not "reveal"),
        # so a Gemini CORRECT override must roll it back. (Turns already in "reveal" are sticky and never rolled back.)
        stats = models.SessionStats(
            session_id=sess.id,
            consecutive_wrong_count=6,
            step_wrong_count=2,
            accumulated_step_penalty=13,
            hint_count=1,
            not_understood_count=0,
            last_teaching_mode="hint",
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
        )
        db.add(stats)
        db.commit()

        def fake_router(*args, **kwargs):
            meta = kwargs.get("meta")
            if meta is not None:
                meta["has_comprehension"] = True
                meta["inferred_emotion"] = "CORRECT"
            yield "Chính xác! Đáp số là x = 4."

        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("MISCONCEPTION", "WRONG"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            events = _parse_sse_events(
                list(
                    orchestrator_bridge.process_query_with_orchestrator(
                        user_query="x = 4",
                        session_id=sess.id,
                        db=db,
                        background_tasks=None,
                        answer_status=None,
                    )
                )
            )

        ask = next(p for n, p in events if n == "ask_comprehension")
        done = next(p for n, p in events if n == "done")
        assert ask["trigger"] == "correct_answer"
        assert done["emotion"] == "correct"

        db.refresh(stats)
        assert stats.consecutive_wrong_count == 6
        assert stats.accumulated_step_penalty == 13
        assert stats.hint_count == 1
        assert stats.last_teaching_mode == "hint"
        assert stats.step_wrong_count == 0
    finally:
        _cleanup_student(db, student_id)
        db.close()


@pytest.mark.parametrize(
    "init_step_wrong,init_hints,expected_stream_mode,expected_hint_after",
    [
        (2, 2, "socratic", 2),  # post_mode would be "reveal", must NOT force last_teaching_mode="reveal"
        (2, 1, "socratic", 2),  # post_mode is "hint", streamed in "socratic"
        (3, 1, "hint", 2),      # streamed in "hint", post_mode is "hint"
    ],
)
def test_probe3_poststream_wrong_never_sets_reveal_when_streamed_socratic_or_hint(
    init_step_wrong, init_hints, expected_stream_mode, expected_hint_after
):
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe3 poststream wrong")
    try:
        stats = models.SessionStats(
            session_id=sess.id,
            consecutive_wrong_count=init_step_wrong,
            step_wrong_count=init_step_wrong,
            accumulated_step_penalty=5,
            hint_count=init_hints,
            last_teaching_mode="socratic" if init_hints == 0 else "hint",
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
        )
        db.add(stats)
        db.commit()

        def fake_router(*args, **kwargs):
            meta = kwargs.get("meta")
            if meta is not None:
                meta["inferred_emotion"] = "WRONG"
            yield "Em kiểm tra lại phép tính ở bước này nhé?"

        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("SCAFFOLDING", "GUIDING"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            events = _parse_sse_events(
                list(
                    orchestrator_bridge.process_query_with_orchestrator(
                        user_query="x = 999",
                        session_id=sess.id,
                        db=db,
                        background_tasks=None,
                        answer_status=None,
                    )
                )
            )

        orch = next(p for n, p in events if n == "orchestrator")
        assert orch["teaching_mode"] == expected_stream_mode
        assert not any(n == "ask_comprehension" for n, _ in events)

        db.refresh(stats)
        assert stats.step_wrong_count == init_step_wrong + 1
        assert stats.hint_count == expected_hint_after
        assert stats.last_teaching_mode != "reveal"
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe3_not_understood_5_sticky_reveal_and_hidden_prompts_no_penalty_no_switch():
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe3 sticky reveal 5x")
    try:
        stats = models.SessionStats(
            session_id=sess.id,
            consecutive_wrong_count=0,
            step_wrong_count=0,
            accumulated_step_penalty=0,
            hint_count=0,
            not_understood_count=5,
            last_teaching_mode="socratic",
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
        )
        db.add(stats)
        db.commit()

        for hp in orchestrator_bridge.HIDDEN_COMPREHENSION_PROMPTS:
            def fake_router(*args, **kwargs):
                meta = kwargs.get("meta")
                if meta is not None:
                    meta["inferred_emotion"] = "WRONG"
                    meta["step_correct"] = False
                yield "Thầy giải thích từng bước chi tiết: x = 2."

            with patch(
                "orchestrator_bridge._agent.route_sync",
                return_value=_route_payload("MISCONCEPTION", "WRONG"),
            ), patch(
                "orchestrator_bridge._agent._is_new_problem_switch",
                return_value=True,  # even if switch detector would say True, hidden prompt must ignore it
            ), patch(
                "orchestrator_bridge.agent_router", side_effect=fake_router
            ), patch(
                "orchestrator_bridge.update_session_active_interval"
            ):
                events = _parse_sse_events(
                    list(
                        orchestrator_bridge.process_query_with_orchestrator(
                            user_query=hp,
                            session_id=sess.id,
                            db=db,
                            background_tasks=None,
                            answer_status=None,
                        )
                    )
                )

            orch = next(p for n, p in events if n == "orchestrator")
            ask = next(p for n, p in events if n == "ask_comprehension")
            assert orch["teaching_mode"] == "reveal"
            assert ask["trigger"] == "auto_reveal"

            db.refresh(stats)
            assert stats.step_wrong_count == 0
            assert stats.consecutive_wrong_count == 0
            assert stats.accumulated_step_penalty == 0
            assert stats.hint_count == 0
            assert stats.not_understood_count == 5
            assert stats.last_teaching_mode == "reveal"
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe3_safety_greeting_does_not_anchor_problem_started_at():
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe3 safety greeting")
    try:
        def fake_router(*args, **kwargs):
            yield "Chào em! Hôm nay em cần hỏi bài toán nào?"

        # Turn 1: SAFETY greeting (simulated as arriving 25 minutes before actual problem)
        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("SAFETY", "GUIDING", "greeting"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            list(
                orchestrator_bridge.process_query_with_orchestrator(
                    user_query="Chào thầy ạ",
                    session_id=sess.id,
                    db=db,
                    background_tasks=None,
                )
            )

        # Backdate greeting message by 25 minutes to verify save_independence_score isn't anchored to it
        greeting_msg = (
            db.query(models.Message)
            .filter(models.Message.session_id == sess.id, models.Message.sender_type == "USER")
            .first()
        )
        greeting_msg.created_at = datetime.now(timezone.utc) - timedelta(minutes=25)
        db.commit()

        stats = db.query(models.SessionStats).filter(models.SessionStats.session_id == sess.id).first()
        assert stats is not None
        assert stats.problem_started_at is None

        # Turn 2: Actual math problem -> sets problem_started_at = now
        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("SCAFFOLDING", "GUIDING", "math"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            list(
                orchestrator_bridge.process_query_with_orchestrator(
                    user_query="Giải giúp em: 2x + 5 = 11",
                    session_id=sess.id,
                    db=db,
                    background_tasks=None,
                )
            )

        db.refresh(stats)
        assert stats.problem_started_at is not None

        with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
            rec = save_independence_score(
                db=db,
                session_id=sess.id,
                student_id=student_id,
                problem_text_input="Giải giúp em: 2x + 5 = 11",
            )
        # Must use math problem start (~0-10s), NOT 25m greeting (1500s -> time_penalty=5)
        assert rec.solving_time_seconds < 60
        assert rec.time_penalty == 0
        assert rec.score == 100
    finally:
        _cleanup_student(db, student_id)
        db.close()


# ==============================================================================
# Probe 4: Post-fix Permanent Regression Tests (Bridge & Router Fixes)
# ==============================================================================


def test_probe4_prestream_wrong_overridden_by_step_correct_rolls_back_and_resets_step():
    """
    Regression: route_sync flags WRONG pre-stream (incrementing step_wrong_count,
    consecutive_wrong_count, accumulated_step_penalty, hint_count, last_teaching_mode),
    then Gemini confirms STEP_CORRECT (meta['step_correct']=True, inferred_emotion='GUIDING').
    Must rollback pre_stream_snapshot and reset step_wrong_count=0.
    """
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe4 step_correct rollback")
    try:
        db.add(
            models.Message(
                id=uuid.uuid4().hex,
                session_id=sess.id,
                sender_type="USER",
                content="Tìm x biết 2x + 3 = 7",
            )
        )
        stats = models.SessionStats(
            session_id=sess.id,
            consecutive_wrong_count=2,
            step_wrong_count=2,
            accumulated_step_penalty=3,
            hint_count=0,
            not_understood_count=0,
            last_teaching_mode="socratic",
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
        )
        db.add(stats)
        db.commit()

        # Case A: End-to-end through real router.agent_router with STEP_CORRECT hidden tag
        mock_response = MagicMock()
        mock_response.text = (
            "Đúng rồi! Em chuyển vế chính xác. Bây giờ em tính $x = 4 : 2 = \\square$ nhé? "
            "<!-- STUDENT_STATUS: STEP_CORRECT -->"
        )
        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("MISCONCEPTION", "WRONG"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "router.genai.GenerativeModel"
        ) as mock_model_cls, patch(
            "orchestrator_bridge.update_session_active_interval"
        ), patch.dict(
            "os.environ", {"GEMINI_API_KEY": "test-key"}
        ):
            mock_model_cls.return_value.generate_content.return_value = mock_response
            events = _parse_sse_events(
                list(
                    orchestrator_bridge.process_query_with_orchestrator(
                        user_query="2x = 4",
                        session_id=sess.id,
                        db=db,
                        background_tasks=None,
                        answer_status=None,
                    )
                )
            )

        done = next(p for n, p in events if n == "done")
        assert done["emotion"] == "suggesting"
        assert not any(n == "ask_comprehension" for n, _ in events)

        db.refresh(stats)
        assert stats.step_wrong_count == 0
        assert stats.consecutive_wrong_count == 2
        assert stats.accumulated_step_penalty == 3
        assert stats.hint_count == 0
        assert stats.last_teaching_mode == "socratic"
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe4_poststream_wrong_then_next_turn_reveal_with_gemini_comprehension_charges_40():
    """
    Regression: Turn 1 streams in socratic (step_wrong=2, hint_count=2, last_teaching_mode='hint'),
    post-stream WRONG pushes step_wrong=3 (keeping last_teaching_mode='hint', not 'reveal').
    Turn 2 enters teaching_mode='reveal' and finishes via is_gemini_comprehension=True ->
    DB must persist last_teaching_mode='reveal' and save_independence_score must deduct -40đ.
    """
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe4 reveal then comprehension")
    try:
        problem_text = f"Tìm x biết 3x + 2 = 11 ({uuid.uuid4().hex[:6]})"
        stats = models.SessionStats(
            session_id=sess.id,
            consecutive_wrong_count=6,
            step_wrong_count=2,
            accumulated_step_penalty=13,
            hint_count=2,
            not_understood_count=0,
            last_teaching_mode="hint",
            problem_started_at=datetime.now(timezone.utc) - timedelta(seconds=90),
        )
        db.add(stats)
        db.commit()

        # Turn 1: route_sync returns GUIDING (streams in socratic), post-stream inferred_emotion='WRONG'
        def fake_router_turn1(*args, **kwargs):
            meta = kwargs.get("meta")
            if meta is not None:
                meta["inferred_emotion"] = "WRONG"
            yield "Em kiểm tra lại phép biến đổi này nhé?"

        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("SCAFFOLDING", "GUIDING"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router_turn1
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            events1 = _parse_sse_events(
                list(
                    orchestrator_bridge.process_query_with_orchestrator(
                        user_query="x = 99",
                        session_id=sess.id,
                        db=db,
                        background_tasks=None,
                        answer_status=None,
                    )
                )
            )

        orch1 = next(p for n, p in events1 if n == "orchestrator")
        assert orch1["teaching_mode"] == "socratic"
        assert not any(n == "ask_comprehension" for n, _ in events1)

        db.refresh(stats)
        assert stats.step_wrong_count == 3
        assert stats.hint_count == 2
        assert stats.accumulated_step_penalty == 15
        assert stats.last_teaching_mode == "hint"

        # Turn 2: teaching_mode == 'reveal' AND AI ends with is_gemini_comprehension=True
        def fake_router_turn2(*args, **kwargs):
            meta = kwargs.get("meta")
            if meta is not None:
                meta["has_comprehension"] = True
                meta["inferred_emotion"] = "CORRECT"
            yield "Thầy trình bày lời giải chi tiết từng bước: x = 3."

        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("SCAFFOLDING", "GUIDING"),
        ), patch(
            "orchestrator_bridge._agent._is_new_problem_switch",
            return_value=False,
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router_turn2
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            events2 = _parse_sse_events(
                list(
                    orchestrator_bridge.process_query_with_orchestrator(
                        user_query="em vẫn chưa ra",
                        session_id=sess.id,
                        db=db,
                        background_tasks=None,
                        answer_status=None,
                    )
                )
            )

        orch2 = next(p for n, p in events2 if n == "orchestrator")
        ask2 = next(p for n, p in events2 if n == "ask_comprehension")
        assert orch2["teaching_mode"] == "reveal"
        assert orch2["stats"]["last_teaching_mode"] == "reveal"
        assert ask2["stats"]["last_teaching_mode"] == "reveal"

        db.refresh(stats)
        assert stats.last_teaching_mode == "reveal"
        # Reveal turns are sticky: the AI solved it for the student, so step counter is NOT reset/rolled back.
        assert stats.step_wrong_count == 3
        assert stats.accumulated_step_penalty == 15

        with patch("deduplication.classify_problem", return_value=_mock_new_topic_result()):
            rec = save_independence_score(
                db=db,
                session_id=sess.id,
                student_id=student_id,
                problem_text_input=problem_text,
            )
        # 100 - 15 (step) - 40 (reveal) = 45
        assert rec.is_reveal is True
        assert rec.reveal_penalty == 40
        assert rec.step_penalty == 15
        assert rec.score == 45
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe4_safety_greeting_with_attachment_url_initializes_problem_started_at():
    """
    Regression: attachment_url sent alongside a SAFETY_AGENT greeting must still
    initialize SessionStats.problem_started_at.
    """
    import orchestrator_bridge

    db = SessionLocal()
    student_id, sess = _make_isolated_student_and_session(db, "Probe4 safety with attachment")
    try:
        def fake_router(*args, **kwargs):
            yield "Thầy đã nhận ảnh bài toán, em thử làm bước đầu nhé?"

        with patch(
            "orchestrator_bridge._agent.route_sync",
            return_value=_route_payload("SAFETY", "GUIDING", "greeting with attachment"),
        ), patch(
            "orchestrator_bridge.agent_router", side_effect=fake_router
        ), patch(
            "orchestrator_bridge.update_session_active_interval"
        ):
            list(
                orchestrator_bridge.process_query_with_orchestrator(
                    user_query="Chào thầy ạ",
                    session_id=sess.id,
                    db=db,
                    background_tasks=None,
                    attachment_url="https://res.cloudinary.com/demo/image/upload/sample.jpg",
                )
            )

        stats = db.query(models.SessionStats).filter(models.SessionStats.session_id == sess.id).first()
        assert stats is not None
        assert stats.problem_started_at is not None
    finally:
        _cleanup_student(db, student_id)
        db.close()


def test_probe4_router_detect_step_correct_blocks_knowledge_tracing_and_bare_praise():
    """
    Regression: router._detect_step_correct must block KNOWLEDGE_TRACING even with praise+question+square,
    and block pure praise without next-step prompt (not has_sq and not ends_with_question).
    """
    from router import _detect_step_correct

    # 1. KNOWLEDGE_TRACING blocked
    assert (
        _detect_step_correct(
            cleaned_text="Đúng rồi! Bây giờ em điền tiếp $x = \\square$ nhé?",
            raw_text="Đúng rồi! Bây giờ em điền tiếp $x = \\square$ nhé? <!-- STUDENT_STATUS: STEP_CORRECT -->",
            inferred_emotion="GUIDING",
            is_comprehension=False,
            clean_target_agent="KNOWLEDGE_TRACING",
            user_query="2x = 4",
            history_text="[USER]: Tìm x biết 2x = 4",
            is_asking_for_example=False,
        )
        is False
    )

    # 2. Pure praise without next-step prompt (no \square and not ending with '?') blocked
    assert (
        _detect_step_correct(
            cleaned_text="Đúng rồi, em làm tốt lắm.",
            raw_text="Đúng rồi, em làm tốt lắm. <!-- STUDENT_STATUS: CORRECT -->",
            inferred_emotion="GUIDING",
            is_comprehension=False,
            clean_target_agent="SCAFFOLDING",
            user_query="2x = 4",
            history_text="[USER]: Tìm x biết 2x = 4",
            is_asking_for_example=False,
        )
        is False
    )

    # 3. Positive control: SCAFFOLDING with praise + next-step question + \square -> True
    assert (
        _detect_step_correct(
            cleaned_text="Đúng rồi! Em tính tiếp $x = 4 : 2 = \\square$ nhé?",
            raw_text="Đúng rồi! Em tính tiếp $x = 4 : 2 = \\square$ nhé?",
            inferred_emotion="GUIDING",
            is_comprehension=False,
            clean_target_agent="SCAFFOLDING",
            user_query="2x = 4",
            history_text="[USER]: Tìm x biết 2x = 4",
            is_asking_for_example=False,
        )
        is True
    )
