"""
Kiểm thử tích hợp luồng AI Sổ Tay & Flashcard:
- POST /bookmarks tự động gọi extract_problem_boundary -> generate_flashcard_content (agent='Flashcard')
- Lưu đầy đủ problem_statement, key_takeaway, final_answer, topic_tag vào DB
- Ghi nhận sự kiện token_usage cho agent 'Flashcard' vào telemetry_queue
- POST /bookmarks/{id}/flashcard đúc kết bổ sung cho bookmark cũ
- GET /bookmarks?search=... tìm kiếm được theo key_takeaway và topic_tag
"""

import json
import os
import sys
import uuid
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from main import app
from database import SessionLocal
from middleware.telemetry_middleware import telemetry_queue
import dependencies
import models

client = TestClient(app)


def _make_id() -> str:
    return uuid.uuid4().hex


def _drain_telemetry_queue() -> list[dict]:
    events = []
    while not telemetry_queue.empty():
        try:
            events.append(telemetry_queue.get_nowait())
        except Exception:
            break
    return events


def test_bookmark_flashcard_end_to_end():
    db = SessionLocal()
    student_id = f"test-fc-student-{_make_id()[:8]}"
    mock_current_user = {"id": student_id, "role": "STUDENT", "grade": 5}

    prev_override = app.dependency_overrides.get(dependencies.get_current_user)
    app.dependency_overrides[dependencies.get_current_user] = lambda: mock_current_user

    try:
        # 1. Seed user + session + hội thoại có bài bỏ dở ở đầu và bài hoàn thành ở cuối
        user = models.User(
            id=student_id,
            email=f"{student_id}@test.com",
            hashed_password="x",
            role="STUDENT",
            grade=5,
        )
        db.add(user)
        db.flush()

        sess = models.Session(id=_make_id(), user_id=student_id, title="Phiên học phân số")
        db.add(sess)
        db.flush()

        msgs = [
            models.Message(id=_make_id(), session_id=sess.id, sender_type="USER", content="Giải bài hình tam giác vuông khó quá"),
            models.Message(id=_make_id(), session_id=sess.id, sender_type="AGENT_TUTOR", content="Em nhớ định lý Pytago không?"),
            models.Message(id=_make_id(), session_id=sess.id, sender_type="USER", content="Thôi bỏ qua bài này, tính 1/2 + 1/3 giúp em"),
            models.Message(id=_make_id(), session_id=sess.id, sender_type="AGENT_TUTOR", content="Mẫu số chung nhỏ nhất của 2 và 3 là bao nhiêu?"),
            models.Message(id=_make_id(), session_id=sess.id, sender_type="USER", content="Là 6, vậy 3/6 + 2/6 = 5/6 ạ"),
            models.Message(id=_make_id(), session_id=sess.id, sender_type="AGENT_TUTOR", content="Chính xác! Đáp số là 5/6."),
        ]
        db.add_all(msgs)
        db.commit()

        _drain_telemetry_queue()

        # Giả lập phản hồi Gemini cho 2 lượt gọi thuộc agent 'Flashcard':
        # Lượt 1: Boundary Extraction (lọc bỏ 2 tin nhắn bài tam giác vuông đầu tiên)
        # Lượt 2: Flashcard Extraction (đúc kết bài 1/2 + 1/3)
        boundary_payload = {
            "extracted_problem": "Tính $\\frac{1}{2} + \\frac{1}{3}$",
            "boundary_start_index": 2,
            "boundary_end_index": 5,
            "has_abandoned_problem": True,
            "abandoned_problem_summary": "Bỏ dở bài tam giác vuông",
        }
        flashcard_payload = {
            "problem_statement": "Tính giá trị biểu thức: $\\frac{1}{2} + \\frac{1}{3}$",
            "key_takeaway": "Quy đồng hai phân số về cùng mẫu số chung rồi cộng các tử số: $\\frac{a}{m} + \\frac{b}{m} = \\frac{a+b}{m}$.",
            "final_answer": "$\\frac{5}{6}$",
            "topic_tag": "Cộng phân số",
        }

        call_counter = {"count": 0}

        def _fake_generate_content(prompt, stream=False, **kwargs):
            call_counter["count"] += 1
            resp = MagicMock()
            if "boundary_start_index" in prompt:
                resp.text = json.dumps(boundary_payload, ensure_ascii=False)
            else:
                resp.text = json.dumps(flashcard_payload, ensure_ascii=False)
            meta = MagicMock()
            meta.prompt_token_count = 120
            meta.candidates_token_count = 65
            resp.usage_metadata = meta
            return resp

        with patch("google.generativeai.configure"), \
             patch("google.generativeai.GenerativeModel") as mock_gm, \
             patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeFlashcardKey"}):
            mock_inst = MagicMock()
            mock_inst.generate_content.side_effect = _fake_generate_content
            mock_gm.return_value = mock_inst

            # 2. Gọi POST /bookmarks -> Tự động chạy Boundary + Flashcard
            res = client.post(
                "/bookmarks",
                json={"session_id": sess.id, "title": "Bài cộng hai phân số khác mẫu"},
            )
            assert res.status_code == 201, f"POST /bookmarks thất bại: {res.status_code} {res.text}"
            data = res.json()
            bm_id = data["id"]

            assert data["problem_statement"] == flashcard_payload["problem_statement"]
            assert data["key_takeaway"] == flashcard_payload["key_takeaway"]
            assert data["final_answer"] == "$\\frac{5}{6}$"
            assert data["topic_tag"] == "Cộng phân số"
            assert call_counter["count"] == 2, f"Kỳ vọng 2 lượt gọi (Boundary + Flashcard), thực tế: {call_counter['count']}"

            # Kiểm tra telemetry ghi nhận đúng agent_name == 'Flashcard'
            events = _drain_telemetry_queue()
            flashcard_token_events = [
                e for e in events if e.get("type") == "token_usage" and e.get("agent_name") == "Flashcard"
            ]
            assert len(flashcard_token_events) == 2, f"Kỳ vọng 2 event telemetry Flashcard, thực tế: {events}"
            assert flashcard_token_events[0]["prompt_tokens"] == 120

            # 3. Lưu lại cùng bài toán (idempotent) -> Không gọi lại Gemini tốn token
            res_again = client.post(
                "/bookmarks",
                json={"session_id": sess.id, "note": "Ôn kỹ quy đồng"},
            )
            assert res_again.status_code == 201
            assert call_counter["count"] == 2, "Không được gọi lại Gemini khi bookmark đã có sẵn key_takeaway"

            # 4. Tìm kiếm từ khóa theo topic_tag & key_takeaway trên GET /bookmarks
            res_search = client.get("/bookmarks?search=Cộng phân số")
            assert res_search.status_code == 200
            items = res_search.json()
            assert len(items) == 1 and items[0]["id"] == bm_id

            # 5. Giả lập một bookmark cũ chưa có key_takeaway -> gọi POST /bookmarks/{id}/flashcard
            db.query(models.ProblemBookmark).filter(models.ProblemBookmark.id == bm_id).update(
                {"key_takeaway": None, "final_answer": None, "topic_tag": None}
            )
            db.commit()

            res_regen = client.post(f"/bookmarks/{bm_id}/flashcard")
            assert res_regen.status_code == 200, f"Regen flashcard lỗi: {res_regen.text}"
            regen_data = res_regen.json()
            assert regen_data["key_takeaway"] == flashcard_payload["key_takeaway"]
            assert regen_data["final_answer"] == "$\\frac{5}{6}$"
            assert regen_data["topic_tag"] == "Cộng phân số"
            assert call_counter["count"] == 4

        print("[PASS] Luồng tích hợp Sổ Tay & Flashcard AI + Telemetry hoạt động chính xác 100%!")
    finally:
        if prev_override is not None:
            app.dependency_overrides[dependencies.get_current_user] = prev_override
        else:
            app.dependency_overrides.pop(dependencies.get_current_user, None)

        db.query(models.ProblemBookmark).filter(models.ProblemBookmark.student_id == student_id).delete()
        db.query(models.Message).filter(
            models.Message.session_id.in_(
                db.query(models.Session.id).filter(models.Session.user_id == student_id)
            )
        ).delete(synchronize_session=False)
        db.query(models.Session).filter(models.Session.user_id == student_id).delete()
        db.query(models.User).filter(models.User.id == student_id).delete()
        db.commit()
        db.close()


if __name__ == "__main__":
    test_bookmark_flashcard_end_to_end()
