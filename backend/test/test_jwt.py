import os
import sys
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from jose import jwt

# Đảm bảo backend root nằm trong sys.path khi chạy từ root hoặc từ thư mục test
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth
from main import app

client = TestClient(app)


def test_protected_endpoint_without_token():
    """Không gửi token -> phải trả về 401 Unauthorized."""
    res = client.get("/user/me")
    assert res.status_code == 401


def test_protected_endpoint_invalid_signature():
    """Token ký sai SECRET_KEY -> phải trả về 401 Unauthorized."""
    bad_token = jwt.encode(
        {"sub": "user_123", "role": "STUDENT", "session_version": 1},
        "wrong-secret-key",
        algorithm=auth.ALGORITHM,
    )
    res = client.get("/user/me", headers={"Authorization": f"Bearer {bad_token}"})
    assert res.status_code == 401


def test_protected_endpoint_missing_role_claim():
    """Token thiếu trường role bắt buộc -> phải trả về 401 Unauthorized."""
    incomplete_token = jwt.encode(
        {
            "sub": "user_123",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
        },
        auth.SECRET_KEY,
        algorithm=auth.ALGORITHM,
    )
    res = client.get("/user/me", headers={"Authorization": f"Bearer {incomplete_token}"})
    assert res.status_code == 401


def test_protected_endpoint_expired_token():
    """Token đã hết hạn -> phải trả về 401 Unauthorized."""
    expired_token = jwt.encode(
        {
            "sub": "user_123",
            "role": "STUDENT",
            "exp": datetime.now(timezone.utc) - timedelta(minutes=5),
        },
        auth.SECRET_KEY,
        algorithm=auth.ALGORITHM,
    )
    res = client.get("/user/me", headers={"Authorization": f"Bearer {expired_token}"})
    assert res.status_code == 401


def test_protected_endpoint_valid_token():
    """Token hợp lệ tạo bằng auth.create_access_token -> trả về 200 OK và đúng user."""
    valid_token = auth.create_access_token({
        "sub": "user_123",
        "username": "student_test",
        "role": "STUDENT",
        "session_version": 1,
    })
    res = client.get("/user/me", headers={"Authorization": f"Bearer {valid_token}"})
    assert res.status_code == 200
    body = res.json()
    assert body["user"]["id"] == "user_123"
    assert body["user"]["role"] == "STUDENT"


def test_rbac_role_enforcement():
    """Kiểm tra phân quyền RBAC trên /monitor/dashboard (chỉ cho MONITOR)."""
    student_token = auth.create_access_token({
        "sub": "stu_1",
        "role": "STUDENT",
        "session_version": 1,
    })
    res_forbidden = client.get(
        "/monitor/dashboard",
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert res_forbidden.status_code == 403

    monitor_token = auth.create_access_token({
        "sub": "mon_1",
        "role": "MONITOR",
        "session_version": 1,
    })
    res_ok = client.get(
        "/monitor/dashboard",
        headers={"Authorization": f"Bearer {monitor_token}"},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["user"]["role"] == "MONITOR"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main(["-v", __file__]))
