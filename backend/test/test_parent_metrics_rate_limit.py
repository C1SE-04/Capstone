"""
Kiểm thử giới hạn tần suất (Rate Limiting 60 req/phút) cho API Phụ huynh & Metrics (Task #127).
Xác minh:
1. 60 request đầu tiên của MONITOR / STUDENT trả HTTP 200 kèm RFC 6585 headers.
2. Request thứ 61+ trả HTTP 429 Too Many Requests với Retry-After, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Reset.
3. Dùng chung hạn mức 60/phút trên các endpoints (/metrics/study-time, /metrics, /metrics/heatmap,
   /metrics/summary, /parent/child-problems, /family/students/{student_id}/metrics).
4. Role ADMIN luôn nhận 403 Forbidden ở tất cả endpoint bảo vệ trẻ em (không bị ảnh hưởng bởi rate-limit).
5. Unit test Redis Lua EVAL 1 round-trip + L1 In-Memory Block short-circuit cho check_parent_metrics_limit.
"""

import os
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import dependencies
from database import get_db
from main import app
from redis_client import get_redis
from services.rate_limiter_service import (
    PARENT_METRICS_RATE_LIMIT,
    RateLimiterService,
)

client = TestClient(app)


def _build_mock_db(has_link: bool = True):
    """Tạo mock SQLAlchemy Session nhẹ giúp benchmark burst 70+ HTTP request nhanh và tách biệt NeonDB."""
    db = MagicMock()
    query = MagicMock()
    for chain_method in ("filter", "join", "outerjoin", "group_by", "order_by", "distinct", "offset", "limit"):
        getattr(query, chain_method).return_value = query
    query.first.return_value = (
        SimpleNamespace(
            id="link-test",
            parent_id="parent-test",
            student_id="student-test",
            current_streak=0,
            longest_streak=0,
        )
        if has_link
        else None
    )
    query.all.return_value = []
    query.one.return_value = SimpleNamespace(total_messages=0, total_sessions=0)
    query.scalar.return_value = 0
    query.count.return_value = 0
    db.query.return_value = query
    return db


@pytest.fixture(autouse=True)
def clean_state_and_overrides():
    RateLimiterService.reset_in_memory_state()
    prev_user = app.dependency_overrides.get(dependencies.get_current_user)
    prev_db = app.dependency_overrides.get(get_db)
    prev_redis = app.dependency_overrides.get(get_redis)

    mock_db = _build_mock_db(has_link=True)
    app.dependency_overrides[get_db] = lambda: mock_db
    # Trả None để burst test chạy trên Controlled Fail-Open RAM (tách biệt Redis thật & nhanh <0.5s)
    app.dependency_overrides[get_redis] = lambda: None

    yield

    RateLimiterService.reset_in_memory_state()
    for dep, prev in (
        (dependencies.get_current_user, prev_user),
        (get_db, prev_db),
        (get_redis, prev_redis),
    ):
        if prev is not None:
            app.dependency_overrides[dep] = prev
        else:
            app.dependency_overrides.pop(dep, None)


def _assert_rate_limit_headers(resp, expected_limit: int = PARENT_METRICS_RATE_LIMIT, blocked: bool = False):
    assert resp.headers.get("X-RateLimit-Limit") == str(expected_limit)
    assert "X-RateLimit-Remaining" in resp.headers
    assert "X-RateLimit-Reset" in resp.headers
    if blocked:
        assert resp.headers.get("X-RateLimit-Remaining") == "0"
        assert int(resp.headers.get("Retry-After", "0")) >= 1


def test_parent_metrics_burst_60_allow_then_429_with_rfc_headers():
    """60 request đầu đạt 200 OK; request #61..70 bị chặn 429 kèm headers chuẩn."""
    parent_id = f"parent-{uuid.uuid4().hex[:8]}"
    app.dependency_overrides[dependencies.get_current_user] = lambda: {
        "id": parent_id,
        "role": "MONITOR",
    }

    # 60 requests hợp lệ
    for idx in range(PARENT_METRICS_RATE_LIMIT):
        resp = client.get("/metrics/study-time?student_id=student-test&mode=weekly")
        assert resp.status_code == 200, f"Request #{idx + 1} unexpected status {resp.status_code}: {resp.text}"
        _assert_rate_limit_headers(resp, blocked=False)
        expected_rem = PARENT_METRICS_RATE_LIMIT - (idx + 1)
        assert resp.headers.get("X-RateLimit-Remaining") == str(expected_rem)

    # 10 requests vượt ngưỡng (#61..70)
    for idx in range(10):
        resp = client.get("/metrics/study-time?student_id=student-test&mode=weekly")
        assert resp.status_code == 429, f"Expected 429 at burst #{idx + 61}, got {resp.status_code}"
        _assert_rate_limit_headers(resp, blocked=True)
        detail = resp.json().get("detail", {})
        assert detail.get("error") == "rate_limit_exceeded"
        assert detail.get("reason") == "PARENT_METRICS_LIMIT"
        assert detail.get("limit") == PARENT_METRICS_RATE_LIMIT


@pytest.mark.parametrize(
    "endpoint",
    [
        "/metrics?student_id=student-test&mode=weekly",
        "/metrics/heatmap?student_id=student-test&weeks=16",
        "/metrics/summary?student_id=student-test&time_range=7d",
        "/parent/child-problems?student_id=student-test",
        "/family/students/student-test/metrics",
    ],
)
def test_shared_parent_metrics_quota_across_all_endpoints(endpoint: str):
    """Tất cả các endpoint thống kê phụ huynh đều chia sẻ cửa sổ 60 req/phút và chặn 429 khi cạn."""
    parent_id = f"parent-shared-{uuid.uuid4().hex[:8]}"
    app.dependency_overrides[dependencies.get_current_user] = lambda: {
        "id": parent_id,
        "role": "MONITOR",
    }

    # Đốt hết 60 lượt qua /metrics/study-time
    for _ in range(PARENT_METRICS_RATE_LIMIT):
        r = client.get("/metrics/study-time?student_id=student-test&mode=weekly")
        assert r.status_code == 200

    # Gọi endpoint phụ huynh bất kỳ -> phải bị 429 ngay
    blocked_resp = client.get(endpoint)
    assert blocked_resp.status_code == 429
    _assert_rate_limit_headers(blocked_resp, blocked=True)


def test_admin_always_gets_403_not_429_and_not_rate_limited():
    """Role ADMIN không bị nuốt thành 429 mà luôn nhận 403 Forbidden bảo vệ quyền riêng tư trẻ em."""
    admin_id = f"admin-{uuid.uuid4().hex[:8]}"
    app.dependency_overrides[dependencies.get_current_user] = lambda: {
        "id": admin_id,
        "role": "ADMIN",
    }

    for endpoint in (
        "/metrics/study-time?student_id=student-test&mode=weekly",
        "/metrics/heatmap?student_id=student-test",
        "/metrics/summary?student_id=student-test",
        "/parent/child-problems?student_id=student-test",
        "/family/students/student-test/metrics",
    ):
        resp = client.get(endpoint)
        assert resp.status_code == 403, f"{endpoint} returned {resp.status_code} instead of 403"


@pytest.mark.anyio
async def test_check_parent_metrics_limit_uses_atomic_lua_eval_and_l1_short_circuit():
    """Xác minh Lua EVAL chạy 1 round-trip và L1 Block short-circuit ngăn spam Redis sau khi vượt ngưỡng."""
    mock_redis = AsyncMock()
    key = f"ratelimit:parent_metrics:lua-user-{uuid.uuid4().hex[:6]}"

    # Lần 1: Lua cho phép (allowed=1, remaining=59)
    mock_redis.eval.return_value = [1, 59, 0, 1, 0]
    allowed_1, info_1 = await RateLimiterService.check_parent_metrics_limit(
        redis_client=mock_redis, key=key, limit=60, window_seconds=60
    )
    assert allowed_1 is True
    assert info_1["remaining"] == 59
    assert mock_redis.eval.await_count == 1

    # Lần 2: Lua trả vượt ngưỡng (allowed=0, remaining=0, retry_after=42) -> kích hoạt L1 cache
    mock_redis.eval.return_value = [0, 0, 42, 60, 1799999999]
    allowed_2, info_2 = await RateLimiterService.check_parent_metrics_limit(
        redis_client=mock_redis, key=key, limit=60, window_seconds=60
    )
    assert allowed_2 is False
    assert info_2["retry_after"] == 42
    assert mock_redis.eval.await_count == 2

    # Lần 3..5: L1 Block short-circuit tự chặn ngay trong RAM, KHÔNG gọi Redis eval thêm
    for _ in range(3):
        allowed_n, info_n = await RateLimiterService.check_parent_metrics_limit(
            redis_client=mock_redis, key=key, limit=60, window_seconds=60
        )
        assert allowed_n is False
        assert info_n.get("l1_short_circuit") is True
        assert info_n["retry_after"] >= 1
    assert mock_redis.eval.await_count == 2
