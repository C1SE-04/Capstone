"""
Phase 1 BYOK Acceptance & Integration Test Suite (`test_phase1_byok.py`)
========================================================================
Covers AC-1 through AC-8 from SPEC.md & ORIGINAL_REQUEST.md using an isolated
temporary SQLite database, in-memory Redis fake, and mocked Google/Cloudinary/SMTP
external calls so tests run fast, deterministically, and never mutate Neon DB.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import types as pytypes
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure backend root is importable
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import auth
import database
import models
import redis_client
import services.ai_key_resolver as ai_key_resolver_mod
import services.crypto_service as crypto_service
import services.system_config_service as system_config_service
from main import app
from services.ai_gateway_service import AIGatewayService
from services.ai_key_resolver import AIKeyResolver, ByokResolutionError
from services.error_diagnosis_service import ErrorDiagnosisService
from services.rate_limiter_service import RateLimiterService


# ==============================================================================
# Fake Redis (Sync + Async compatible) for deterministic isolated testing
# ==============================================================================

class InMemorySyncRedis:
    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            return self._store.get(key)

    def set(self, key: str, value: Any, ex: Optional[int] = None, nx: bool = False) -> bool:
        with self._lock:
            if nx and key in self._store:
                return False
            self._store[key] = str(value)
            return True

    def delete(self, *keys: str) -> int:
        with self._lock:
            count = 0
            for k in keys:
                if k in self._store:
                    del self._store[k]
                    count += 1
            return count

    def ping(self) -> bool:
        return True

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


class InMemoryAsyncPipeline:
    def __init__(self, parent: "InMemoryAsyncRedis") -> None:
        self._parent = parent
        self._ops: list[tuple] = []

    def zremrangebyscore(self, key: str, min_score: float, max_score: float):
        self._ops.append(("zremrangebyscore", key, min_score, max_score))
        return self

    def zcard(self, key: str):
        self._ops.append(("zcard", key))
        return self

    def zrange(self, key: str, start: int, end: int, withscores: bool = False):
        self._ops.append(("zrange", key, start, end, withscores))
        return self

    def zadd(self, key: str, mapping: dict[str, float]):
        self._ops.append(("zadd", key, mapping))
        return self

    def expire(self, key: str, ttl: int):
        self._ops.append(("expire", key, ttl))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for op in self._ops:
            kind = op[0]
            if kind == "zremrangebyscore":
                _, key, min_s, max_s = op
                zset = self._parent._zsets.setdefault(key, {})
                removed = 0
                for member in list(zset.keys()):
                    if min_s <= zset[member] <= max_s:
                        del zset[member]
                        removed += 1
                results.append(removed)
            elif kind == "zcard":
                _, key = op
                results.append(len(self._parent._zsets.get(key, {})))
            elif kind == "zrange":
                _, key, start, end, withscores = op
                items = sorted(self._parent._zsets.get(key, {}).items(), key=lambda x: x[1])
                stop = None if end == -1 else end + 1
                sliced = items[start:stop]
                results.append(sliced if withscores else [m for m, _ in sliced])
            elif kind == "zadd":
                _, key, mapping = op
                zset = self._parent._zsets.setdefault(key, {})
                zset.update(mapping)
                results.append(len(mapping))
            elif kind == "expire":
                results.append(True)
        self._ops.clear()
        return results


class InMemoryAsyncRedis:
    def __init__(self, sync_backing: InMemorySyncRedis) -> None:
        self._sync = sync_backing
        self._counters: dict[str, int] = {}
        self._ttls: dict[str, int] = {}
        self._zsets: dict[str, dict[str, float]] = {}

    async def get(self, key: str) -> Optional[str]:
        return self._sync.get(key)

    async def set(self, key: str, value: Any, ex: Optional[int] = None, nx: bool = False) -> bool:
        ok = self._sync.set(key, value, ex=ex, nx=nx)
        if ok and ex is not None:
            self._ttls[key] = int(ex)
        return ok

    async def delete(self, *keys: str) -> int:
        for k in keys:
            self._counters.pop(k, None)
            self._zsets.pop(k, None)
            self._ttls.pop(k, None)
        return self._sync.delete(*keys)

    async def incr(self, key: str) -> int:
        self._counters[key] = self._counters.get(key, 0) + 1
        return self._counters[key]

    async def decr(self, key: str) -> int:
        self._counters[key] = self._counters.get(key, 0) - 1
        return self._counters[key]

    async def expire(self, key: str, seconds: int) -> bool:
        self._ttls[key] = int(seconds)
        return True

    async def ttl(self, key: str) -> int:
        if key in self._ttls:
            return self._ttls[key]
        if self._sync.get(key) is not None or key in self._counters or key in self._zsets:
            return 86400
        return -2

    def pipeline(self) -> InMemoryAsyncPipeline:
        return InMemoryAsyncPipeline(self)

    def clear(self) -> None:
        self._counters.clear()
        self._ttls.clear()
        self._zsets.clear()


class FakeApiError(Exception):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = code


# ==============================================================================
# Fixtures: Isolated SQLite DB + Fake Redis + Reset Caches
# ==============================================================================

@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "phase1_byok_test.db"
    sqlite_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=sqlite_engine)
    models.Base.metadata.create_all(bind=sqlite_engine)

    # Seed singleton SystemSettings('current') so concurrent threads don't race to insert it
    with TestingSessionLocal() as seed_db:
        seed_db.add(models.SystemSettings(**system_config_service.DEFAULT_SYSTEM_SETTINGS))
        seed_db.commit()

    # Override FastAPI DB dependency and SessionLocal references
    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[database.get_db] = _override_get_db
    monkeypatch.setattr(database, "engine", sqlite_engine)
    monkeypatch.setattr(database, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(system_config_service, "SessionLocal", TestingSessionLocal)

    # Isolated sync & async fake Redis
    sync_redis = InMemorySyncRedis()
    async_redis = InMemoryAsyncRedis(sync_redis)

    async def _override_get_redis():
        return async_redis

    app.dependency_overrides[redis_client.get_redis] = _override_get_redis
    monkeypatch.setattr(redis_client, "get_redis", _override_get_redis)
    monkeypatch.setattr(system_config_service, "_get_sync_redis", lambda: sync_redis)

    import routers.admin_settings as admin_settings_router
    import routers.parent_keys as parent_keys_router
    import routers.auth as auth_router

    monkeypatch.setattr(admin_settings_router, "_get_sync_redis", lambda: sync_redis)
    monkeypatch.setattr(parent_keys_router, "get_redis", _override_get_redis)
    monkeypatch.setattr(auth_router, "get_redis", _override_get_redis)

    # Reset in-memory caches & rate limiters
    system_config_service.invalidate_system_settings_cache()
    RateLimiterService.reset_in_memory_state()
    AIGatewayService.clear_client_cache()
    with ai_key_resolver_mod._alert_cooldown_lock:
        ai_key_resolver_mod._in_memory_alert_cooldown.clear()

    # Deterministic encryption & system key for tests
    monkeypatch.setenv("API_KEY_ENCRYPTION_SECRET", "phase1-test-encryption-secret-32-chars!!")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySystemTestKey0000000000000000001")
    crypto_service._cached_fernet.cache_clear()

    with TestClient(app) as client:
        yield {
            "client": client,
            "engine": sqlite_engine,
            "SessionLocal": TestingSessionLocal,
            "sync_redis": sync_redis,
            "async_redis": async_redis,
        }

    app.dependency_overrides.clear()
    system_config_service.invalidate_system_settings_cache()
    AIGatewayService.clear_client_cache()
    crypto_service._cached_fernet.cache_clear()
    sqlite_engine.dispose()


def _make_auth_header(user: models.User) -> dict[str, str]:
    token = auth.create_access_token(
        data={
            "sub": str(user.id),
            "email": user.email,
            "username": user.username,
            "role": user.role,
            "grade_level": user.grade,
            "session_version": getattr(user, "session_version", 1) or 1,
        }
    )
    return {"Authorization": f"Bearer {token}"}


def _seed_user(
    db,
    *,
    role: str = "MONITOR",
    username: Optional[str] = None,
    email: Optional[str] = None,
    password: str = "Password123!",
    grade: Optional[int] = None,
    is_active: bool = True,
    owner_parent_id: Optional[str] = None,
    assigned_api_key_id: Optional[str] = None,
    email_verified: bool = True,
) -> models.User:
    uid = uuid.uuid4().hex
    u = models.User(
        id=uid,
        username=username or f"user_{uid[:8]}",
        email=email,
        hashed_password=auth.hash_password(password) if password else None,
        role=role,
        grade=grade,
        email_verified=email_verified,
        is_active=is_active,
        owner_parent_id=owner_parent_id,
        assigned_api_key_id=assigned_api_key_id,
        session_version=1,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _seed_parent_key(
    db,
    *,
    parent_id: str,
    plain_key: str,
    label: str = "Key Chinh",
    is_default: bool = True,
    status_val: str = "ACTIVE",
) -> models.ParentApiKey:
    k = models.ParentApiKey(
        id=uuid.uuid4().hex,
        parent_id=parent_id,
        label=label,
        encrypted_api_key=crypto_service.encrypt_api_key(plain_key),
        key_masked=crypto_service.mask_api_key(plain_key),
        key_fingerprint=crypto_service.fingerprint_api_key(plain_key),
        is_default=is_default,
        status=status_val,
    )
    db.add(k)
    db.commit()
    db.refresh(k)
    return k


# ==============================================================================
# AC-1 & AC-2: DB Schema, Migration, Fernet Crypto & Shared Keys
# ==============================================================================

def test_ac1_schema_and_migration_idempotent_backfill(isolated_env, tmp_path):
    engine = isolated_env["engine"]
    insp = inspect(engine)

    user_cols = {c["name"]: c for c in insp.get_columns("users")}
    assert {"owner_parent_id", "is_active", "assigned_api_key_id"}.issubset(user_cols.keys())
    assert models.User.__table__.c.is_active.default.arg is True

    assert "parent_api_keys" in insp.get_table_names()
    pk_cols = {c["name"] for c in insp.get_columns("parent_api_keys")}
    assert {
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
    }.issubset(pk_cols)

    # key_fingerprint MUST NOT have a UNIQUE index/constraint
    for idx in insp.get_indexes("parent_api_keys"):
        if "key_fingerprint" in idx.get("column_names", []):
            assert not idx.get("unique", False), "key_fingerprint must NOT be UNIQUE"
    for uc in insp.get_unique_constraints("parent_api_keys"):
        assert "key_fingerprint" not in uc.get("column_names", [])

    ss_cols = {c["name"] for c in insp.get_columns("system_settings")}
    assert {
        "api_key_guide_source",
        "api_key_guide_video_url",
        "api_key_guide_video_public_id",
        "api_key_guide_thumbnail_url",
        "ai_studio_url",
        "api_key_guide_steps",
    }.issubset(ss_cols)

    # Test idempotent migration & backfill of owner_parent_id from parent_student_links on a fresh SQLite DB
    from scripts.migrate_phase1_byok import ensure_phase1_byok_schema

    mig_db = tmp_path / "mig_backfill.db"
    mig_engine = create_engine(f"sqlite:///{mig_db}", connect_args={"check_same_thread": False})
    with mig_engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR, email VARCHAR, role VARCHAR NOT NULL);"
        )
        conn.exec_driver_sql(
            "CREATE TABLE parent_student_links (parent_id VARCHAR, student_id VARCHAR, student_nickname VARCHAR, created_at DATETIME, PRIMARY KEY (parent_id, student_id));"
        )
        conn.exec_driver_sql(
            "CREATE TABLE system_settings (id VARCHAR PRIMARY KEY);"
        )
        conn.exec_driver_sql(
            "INSERT INTO users (id, username, email, role) VALUES ('p1', 'parent1', 'p1@test.com', 'MONITOR'), ('s1', 'stud1', NULL, 'STUDENT');"
        )
        conn.exec_driver_sql(
            "INSERT INTO parent_student_links (parent_id, student_id, student_nickname, created_at) VALUES ('p1', 's1', 'Be Na', '2026-01-01 00:00:00');"
        )

    backfilled_1 = ensure_phase1_byok_schema(target_engine=mig_engine)
    assert backfilled_1 == 1
    # Running a second time must be idempotent
    backfilled_2 = ensure_phase1_byok_schema(target_engine=mig_engine)
    assert backfilled_2 == 0

    with mig_engine.connect() as conn:
        owner = conn.exec_driver_sql("SELECT owner_parent_id FROM users WHERE id = 's1'").scalar()
        assert owner == "p1"
    mig_engine.dispose()


def test_ac2_fernet_crypto_fallback_and_shared_key(isolated_env, monkeypatch):
    raw_key = "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz12x9Qw"
    cipher = crypto_service.encrypt_api_key(raw_key)
    assert cipher != raw_key
    assert raw_key not in cipher
    assert crypto_service.decrypt_api_key(cipher) == raw_key

    masked = crypto_service.mask_api_key(raw_key)
    assert masked == "AIzaSy••••••x9Qw"
    assert crypto_service.mask_api_key("AIzaShort") == "AI••••••"

    fp = crypto_service.fingerprint_api_key(raw_key)
    assert len(fp) == 64
    assert fp == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    # Fallback derivation from SECRET_KEY when API_KEY_ENCRYPTION_SECRET is unset
    monkeypatch.delenv("API_KEY_ENCRYPTION_SECRET", raising=False)
    monkeypatch.setenv("SECRET_KEY", "fallback-app-secret-key-for-dev")
    crypto_service._cached_fernet.cache_clear()
    cipher_fb = crypto_service.encrypt_api_key(raw_key)
    assert crypto_service.decrypt_api_key(cipher_fb) == raw_key

    # Restore API_KEY_ENCRYPTION_SECRET
    monkeypatch.setenv("API_KEY_ENCRYPTION_SECRET", "phase1-test-encryption-secret-32-chars!!")
    crypto_service._cached_fernet.cache_clear()

    # Shared 1 key for 2 students + duplicate key saved twice via API -> is_shared_key=True, no UNIQUE error
    db = isolated_env["SessionLocal"]()
    parent = _seed_user(db, role="MONITOR", email="parent_shared@test.com", username="parent_shared")
    headers = _make_auth_header(parent)
    client = isolated_env["client"]

    with patch.object(AIGatewayService, "verify_api_key", return_value=(True, None, None)):
        r1 = client.post(
            "/parent/api-keys",
            json={"label": "Gmail Bo", "api_key": raw_key},
            headers=headers,
        )
        assert r1.status_code == 201, r1.text
        k1 = r1.json()
        assert k1["is_default"] is True
        assert k1["is_shared_key"] is False

        # Save the exact same raw key again under a second label
        r2 = client.post(
            "/parent/api-keys",
            json={"label": "Gmail Bo (Ban sao)", "api_key": raw_key},
            headers=headers,
        )
        assert r2.status_code == 201, r2.text
        k2 = r2.json()
        assert k2["key_fingerprint"] == k1["key_fingerprint"]
        assert k2["is_shared_key"] is True

    # Assign k1 to 2 different students of the same parent
    s1 = client.post(
        "/family/students",
        json={"nickname": "Be Mot", "username": "bemot_1", "password": "Password1!", "grade": 5, "assigned_api_key_id": k1["id"]},
        headers=headers,
    )
    s2 = client.post(
        "/family/students",
        json={"nickname": "Be Hai", "username": "behai_2", "password": "Password1!", "grade": 7, "assigned_api_key_id": k1["id"]},
        headers=headers,
    )
    assert s1.status_code == 201, s1.text
    assert s2.status_code == 201, s2.text
    assert s1.json()["assigned_api_key_id"] == k1["id"]
    assert s2.json()["assigned_api_key_id"] == k1["id"]
    db.close()


# ==============================================================================
# AC-3: Zero Race Condition (Concurrent Calls + Codebase Grep Check)
# ==============================================================================

def test_ac3_concurrent_calls_isolated_clients_and_zero_legacy_imports(isolated_env, monkeypatch):
    import router as agent_router_mod

    AIGatewayService.clear_client_cache()
    recorded_calls: list[tuple[str, str]] = []
    rec_lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=5.0)

    class FakeModelsProxy:
        def __init__(self, bound_key: str) -> None:
            self._bound_key = bound_key

        def generate_content(self, model: str, contents: Any, config: Any = None):
            # Force overlap of 2 concurrent threads to prove zero cross-key mixing
            barrier.wait()
            with rec_lock:
                recorded_calls.append((self._bound_key, str(contents)))
            return pytypes.SimpleNamespace(
                text="Gợi ý: Em thử cộng hai vế nhé? <!-- SAFETY_CONFIRM: NO --> <!-- STUDENT_STATUS: GUIDING -->",
                candidates=[pytypes.SimpleNamespace(finish_reason=1)],
                usage_metadata=pytypes.SimpleNamespace(prompt_token_count=10, candidates_token_count=12),
            )

    class FakeGenAIClient:
        def __init__(self, api_key: str, http_options: Any = None) -> None:
            self.api_key = api_key
            self.models = FakeModelsProxy(api_key)

    monkeypatch.setattr("services.ai_gateway_service.genai.Client", FakeGenAIClient)

    # Patch Reviewer inside router so it doesn't add extra LLM calls & focuses on key isolation
    class PassReviewer:
        def review(self, *args, **kwargs):
            return {"is_approved": True, "feedback": ""}

    monkeypatch.setattr(agent_router_mod, "LocalReviewerAgent", PassReviewer)

    key_a = "AIzaSyConcurrentKeyAAAAAAAAAAAAAAAAAAAAA"
    key_b = "AIzaSyConcurrentKeyBBBBBBBBBBBBBBBBBBBBB"

    def _run_chat(k: str, tag: str) -> str:
        chunks = list(
            agent_router_mod.agent_router(
                target_agent="SCAFFOLDING_AGENT",
                task_description="Gợi ý bài toán",
                history_text="",
                user_query=f"Hỏi bài {tag}",
                grade_level=6,
                resolved_api_key=k,
            )
        )
        return "".join(chunks)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_chat, key_a, "REQ_A")
        f2 = pool.submit(_run_chat, key_b, "REQ_B")
        out1 = f1.result(timeout=10)
        out2 = f2.result(timeout=10)

    assert "Gợi ý" in out1 and "Gợi ý" in out2
    assert len(recorded_calls) == 2
    by_key = {k: content for k, content in recorded_calls}
    assert "REQ_A" in by_key[key_a]
    assert "REQ_B" in by_key[key_b]
    assert AIGatewayService.get_client(key_a) is not AIGatewayService.get_client(key_b)

    # Runtime codebase grep: 0 occurrences of genai.configure( or import google.generativeai outside test/ and venv/
    offenders: list[str] = []
    for py_path in BACKEND_DIR.rglob("*.py"):
        rel_parts = py_path.relative_to(BACKEND_DIR).parts
        if any(p in ("test", "tests", "venv", ".venv", "__pycache__") for p in rel_parts):
            continue
        text = py_path.read_text(encoding="utf-8", errors="ignore")
        if "genai.configure(" in text or "import google.generativeai" in text or "from google import generativeai" in text:
            offenders.append(str(py_path.relative_to(BACKEND_DIR)))
    assert offenders == [], f"Legacy google.generativeai / genai.configure found in runtime files: {offenders}"


# ==============================================================================
# AC-4: AIKeyResolver Guest 10-turn limit & Anti-Bypass for Student
# ==============================================================================

def test_ac4_guest_10_turns_limit_and_student_bypass_blocked(isolated_env, monkeypatch):
    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()

    # Ensure Guest resolves to system GEMINI_API_KEY
    ctx_guest = AIKeyResolver.resolve_for_chat(
        db=db, current_user=None, session_id="guest-abc-1", existing_session=None
    )
    assert ctx_guest.source == "SYSTEM_GUEST"
    assert ctx_guest.api_key == "AIzaSySystemTestKey0000000000000000001"

    # Also test Session.user_id == "guest-user-id" when session_id doesn't start with "guest-"
    guest_user = models.User(id="guest-user-id", email="guest@socratickid.local", hashed_password="g", role="GUEST")
    db.add(guest_user)
    guest_sess = models.Session(id="non-prefix-guest-sess", user_id="guest-user-id", title="Compat")
    db.add(guest_sess)
    db.commit()

    ctx_compat = AIKeyResolver.resolve_for_chat(
        db=db, current_user=None, session_id="non-prefix-guest-sess", existing_session=guest_sess
    )
    assert ctx_compat.source == "SYSTEM_GUEST"

    # Mock orchestrator_bridge.process_query_with_orchestrator so /chat/orchestrator streams cleanly
    import orchestrator_bridge

    def _fake_stream(**kwargs):
        assert kwargs["resolved_api_key"] == "AIzaSySystemTestKey0000000000000000001"
        yield 'event: message\ndata: {"text": "Xin chao!"}\n\n'
        yield 'event: done\ndata: {"emotion": "suggesting"}\n\n'

    monkeypatch.setattr(orchestrator_bridge, "process_query_with_orchestrator", _fake_stream)

    # 10 Guest turns allowed, 11th blocked with 429 GUEST_LIMIT_REACHED
    for i in range(10):
        resp = client.post(
            "/chat/orchestrator",
            json={"prompt": f"Cau hoi thu {i+1}", "session_id": "guest-trial-001"},
        )
        assert resp.status_code == 200, f"Turn {i+1} failed: {resp.text}"

    resp_11 = client.post(
        "/chat/orchestrator",
        json={"prompt": "Cau hoi thu 11", "session_id": "guest-trial-001"},
    )
    assert resp_11.status_code == 429
    detail_11 = resp_11.json()["detail"]
    assert detail_11["error_code"] == "GUEST_LIMIT_REACHED"
    assert detail_11["limit"] == 10
    assert detail_11["remaining"] == 0

    # Logged-in STUDENT sending session_id="guest-..." -> 403 BYOK_REQUIRED_FOR_STUDENT
    parent = _seed_user(db, role="MONITOR", email="p_bypass@test.com", username="p_bypass")
    student = _seed_user(db, role="STUDENT", username="s_bypass", grade=6, owner_parent_id=parent.id)
    stud_headers = _make_auth_header(student)

    resp_bypass = client.post(
        "/chat/orchestrator",
        json={"prompt": "Hack guest mode", "session_id": "guest-bypass-attempt"},
        headers=stud_headers,
    )
    assert resp_bypass.status_code == 403
    assert resp_bypass.json()["detail"]["error_code"] == "BYOK_REQUIRED_FOR_STUDENT"
    db.close()


# ==============================================================================
# AC-5: AIKeyResolver BYOK Priority, 429 Failover, 401/403 Invalid, Account Locked
# ==============================================================================

def test_ac5_byok_priority_failover_invalid_locked_and_monitor_admin(isolated_env, monkeypatch):
    db = isolated_env["SessionLocal"]()
    client = isolated_env["client"]

    parent = _seed_user(db, role="MONITOR", email="parent_byok@test.com", username="parent_byok")
    student = _seed_user(db, role="STUDENT", username="stud_byok", grade=6, owner_parent_id=parent.id)
    stud_headers = _make_auth_header(student)
    sess = models.Session(id="sess-byok-1", user_id=student.id, title="Toan 6")
    db.add(sess)
    db.commit()

    # 1. Student without any parent key -> 402 ERR_NO_API_KEY
    with pytest.raises(ByokResolutionError) as exc_no_key:
        AIKeyResolver.resolve_for_student(db, student)
    assert exc_no_key.value.status_code == 402
    assert exc_no_key.value.error_code == "ERR_NO_API_KEY"

    resp_no_key = client.post(
        "/chat/orchestrator",
        json={"prompt": "2x + 1 = 5", "session_id": sess.id},
        headers=stud_headers,
    )
    assert resp_no_key.status_code == 402
    assert resp_no_key.json()["detail"]["error_code"] == "ERR_NO_API_KEY"

    # 2. Priority selection: assigned_api_key_id > is_default > other ACTIVE; 429 skips duplicate fingerprint
    key_1_val = "AIzaSyKeyOne11111111111111111111111111111"
    key_2_val = "AIzaSyKeyTwo22222222222222222222222222222"

    k_default = _seed_parent_key(db, parent_id=parent.id, plain_key=key_2_val, label="Default Key2", is_default=True)
    k_assigned = _seed_parent_key(db, parent_id=parent.id, plain_key=key_1_val, label="Assigned Key1", is_default=False)
    k_dup_of_assigned = _seed_parent_key(db, parent_id=parent.id, plain_key=key_1_val, label="Dup Key1", is_default=False)

    student.assigned_api_key_id = k_assigned.id
    db.commit()
    db.refresh(student)

    ctx = AIKeyResolver.resolve_for_student(db, student)
    assert ctx.key_id == k_assigned.id
    assert ctx.api_key == key_1_val

    # First 429 on k_assigned -> marks k_assigned QUOTA_EXCEEDED, skips k_dup_of_assigned (same fingerprint!), selects k_default
    next_ctx = AIKeyResolver.failover_on_429(db, ctx, "429 RESOURCE_EXHAUSTED")
    assert next_ctx is not None
    assert next_ctx.key_id == k_default.id
    assert next_ctx.key_id != k_dup_of_assigned.id
    assert next_ctx.api_key == key_2_val
    db.refresh(k_assigned)
    assert k_assigned.status == "QUOTA_EXCEEDED"

    # Second 429 on k_default -> no more distinct fingerprints -> returns None & DB marks QUOTA_EXCEEDED
    exhausted_ctx = AIKeyResolver.failover_on_429(db, next_ctx, "429 RESOURCE_EXHAUSTED")
    assert exhausted_ctx is None
    db.refresh(k_default)
    assert k_default.status == "QUOTA_EXCEEDED"

    # Subsequent resolve when all non-duplicate keys are QUOTA_EXCEEDED -> wait: k_dup_of_assigned is still ACTIVE in DB,
    # mark it QUOTA_EXCEEDED too and verify ERR_BYOK_QUOTA_EXCEEDED
    k_dup_of_assigned.status = "QUOTA_EXCEEDED"
    db.commit()
    with pytest.raises(ByokResolutionError) as exc_quota:
        AIKeyResolver.resolve_for_student(db, student)
    assert exc_quota.value.status_code == 429
    assert exc_quota.value.error_code == "ERR_BYOK_QUOTA_EXCEEDED"

    # 3. On 401/403 -> marks INVALID, triggers parent alert email, emits ERR_BYOK_INVALID
    k_assigned.status = "ACTIVE"
    k_default.status = "ACTIVE"
    db.commit()
    ctx_auth = AIKeyResolver.resolve_for_student(db, student)

    sent_emails: list[dict] = []

    def _fake_send_email(**kwargs):
        sent_emails.append(kwargs)
        return True

    # Run thread synchronously to capture alert deterministically
    class ImmediateThread:
        def __init__(self, target, daemon=True):
            self._target = target

        def start(self):
            self._target()

    with patch("services.email_service.send_email", side_effect=_fake_send_email), patch.object(
        ai_key_resolver_mod.threading, "Thread", ImmediateThread
    ):
        err_invalid = AIKeyResolver.handle_auth_failure(db, ctx_auth, "401 API_KEY_INVALID")

    assert err_invalid.error_code == "ERR_BYOK_INVALID"
    assert err_invalid.status_code == 402
    assert err_invalid.parent_notified is True
    db.refresh(k_assigned)
    assert k_assigned.status == "INVALID"
    assert len(sent_emails) == 1
    assert sent_emails[0]["to_email"] == "parent_byok@test.com"
    assert sent_emails[0]["category"] == "BYOK_INVALID_ALERT"

    # 4. Locked student (is_active=False) rejected with 403 ACCOUNT_LOCKED across /login, /refresh, middleware, resolver
    rt_raw = auth.create_refresh_token()
    db.add(
        models.RefreshToken(
            user_id=student.id,
            token_hash=auth.hash_refresh_token(rt_raw),
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            revoked=False,
        )
    )
    student.is_active = False
    db.commit()

    with pytest.raises(ByokResolutionError) as exc_locked:
        AIKeyResolver.resolve_for_student(db, student)
    assert exc_locked.value.status_code == 403
    assert exc_locked.value.error_code == "ACCOUNT_LOCKED"

    login_locked = client.post("/login", data={"username": student.username, "password": "Password123!"})
    assert login_locked.status_code == 403
    assert login_locked.json()["detail"]["error_code"] == "ACCOUNT_LOCKED"

    auth_login_locked = client.post("/auth/login", data={"username": student.username, "password": "Password123!"})
    assert auth_login_locked.status_code == 403
    assert auth_login_locked.json()["detail"]["error_code"] == "ACCOUNT_LOCKED"

    refresh_locked = client.post("/refresh", json={"refresh_token": rt_raw})
    assert refresh_locked.status_code == 403
    assert refresh_locked.json()["detail"]["error_code"] == "ACCOUNT_LOCKED"

    chat_locked = client.post(
        "/chat/orchestrator",
        json={"prompt": "1 + 1 = ?", "session_id": sess.id},
        headers=stud_headers,
    )
    assert chat_locked.status_code == 403
    assert chat_locked.json()["detail"]["error_code"] == "ACCOUNT_LOCKED"

    # 5. MONITOR insights & ADMIN ErrorDiagnosisService key resolution
    ctx_mon = AIKeyResolver.resolve_for_monitor(db, parent.id)
    assert ctx_mon.source == "BYOK_PARENT"
    assert ctx_mon.key_id == k_default.id

    # Also test MONITOR calling POST /insights/generate/{student_id} with BYOK key
    weekly_stub = {
        "total_problems": 2,
        "avg_independence_score": 85.0,
        "total_hints_used": 1,
        "total_not_understood_count": 0,
        "topic_breakdown": [{"topic_name": "Toan 6", "problems_solved": 2, "avg_independence": 85.0, "hints_used": 1, "not_understood": 0}],
    }
    with patch("routers.insights._get_student_weekly_data", return_value=weekly_stub), patch(
        "routers.insights.generate_parent_learning_insights",
        return_value={"summary": "Tot", "is_fallback": False},
    ) as mock_insight_gen:
        r_ins = client.post(
            f"/insights/generate/{student.id}",
            headers=_make_auth_header(parent),
        )
    assert r_ins.status_code == 200, r_ins.text
    assert r_ins.json()["status"] == "success"
    assert mock_insight_gen.call_args.kwargs["api_key"] == key_2_val

    ctx_adm = AIKeyResolver.resolve_for_admin()
    assert ctx_adm.source == "SYSTEM_ADMIN"
    assert ctx_adm.api_key == "AIzaSySystemTestKey0000000000000000001"

    diag = ErrorDiagnosisService(db=db)
    assert diag.api_key == "AIzaSySystemTestKey0000000000000000001"
    db.close()


# ==============================================================================
# AC-6: Parent-Only Auth & Family Student CRUD
# ==============================================================================

def test_ac6_parent_only_auth_and_family_crud(isolated_env):
    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()

    # 1. Student self-register blocked (403)
    r_stud_reg = client.post(
        "/register/student",
        json={"username": "kidself", "password": "Password123!", "grade": 6},
    )
    assert r_stud_reg.status_code == 403
    assert r_stud_reg.json()["detail"]["error_code"] == "STUDENT_SELF_REGISTER_DISABLED"

    # Onboarding with STUDENT blocked (403)
    pending_u = _seed_user(db, role="PENDING", email="onb@test.com", username="onb_user")
    r_onb_stud = client.post(
        "/auth/onboarding",
        json={"role": "STUDENT", "grade": 6},
        headers=_make_auth_header(pending_u),
    )
    assert r_onb_stud.status_code == 403
    assert r_onb_stud.json()["detail"]["error_code"] == "STUDENT_SELF_REGISTER_DISABLED"

    # 2. Request OTP + Register -> creates MONITOR with email_verified=True
    with patch("routers.auth.send_email", return_value=True) as mock_send_otp:
        r_otp = client.post(
            "/auth/register/request-otp",
            json={"email": "newparent@test.com", "username": "parent_new_1"},
        )
    assert r_otp.status_code == 200
    assert mock_send_otp.call_count == 1

    otp_row = (
        db.query(models.EmailOtp)
        .filter(models.EmailOtp.email == "newparent@test.com", models.EmailOtp.purpose == "PARENT_REGISTER")
        .order_by(models.EmailOtp.created_at.desc())
        .first()
    )
    assert otp_row is not None

    r_reg = client.post(
        "/register",
        json={
            "username": "parent_new_1",
            "email": "newparent@test.com",
            "password": "Password123!",
            "otp_code": otp_row.otp_code,
        },
    )
    assert r_reg.status_code == 201, r_reg.text
    reg_data = r_reg.json()
    assert reg_data["role"] == "MONITOR"
    assert reg_data["email_verified"] is True

    # 2b. Request OTP with existing username (case-insensitive) or invalid username -> blocked BEFORE sending OTP
    with patch("routers.auth.send_email", return_value=True) as mock_send_dup:
        r_dup_user_otp = client.post(
            "/auth/register/request-otp",
            json={"email": "fresh_email@test.com", "username": "Parent_New_1"},
        )
    assert r_dup_user_otp.status_code == 400
    assert "tên tài khoản" in r_dup_user_otp.json()["detail"].lower()
    assert mock_send_dup.call_count == 0
    assert (
        db.query(models.EmailOtp)
        .filter(models.EmailOtp.email == "fresh_email@test.com", models.EmailOtp.purpose == "PARENT_REGISTER")
        .first()
        is None
    )

    with patch("routers.auth.send_email", return_value=True) as mock_send_invalid:
        r_bad_user_otp = client.post(
            "/auth/register/request-otp",
            json={"email": "fresh_email2@test.com", "username": "ab"},
        )
    assert r_bad_user_otp.status_code == 422
    assert mock_send_invalid.call_count == 0

    # 3. Google callback creates MONITOR with is_new_user=False
    r_g = client.post(
        "/auth/google-callback",
        json={"email": "google_parent@test.com", "google_id": "g-sub-999", "name": "Google Parent"},
    )
    assert r_g.status_code == 200, r_g.text
    g_data = r_g.json()
    assert g_data["role"] == "MONITOR"
    assert g_data["is_new_user"] is False

    # 4. Family CRUD: max 5 students, duplicate username (case-insensitive), grade 4..9
    parent_headers = {"Authorization": f"Bearer {g_data['access_token']}"}
    parent_id = g_data["user_id"]

    # Invalid grade 3 -> 422
    r_bad_grade = client.post(
        "/family/students",
        json={"nickname": "Small", "username": "smallkid", "password": "Password123!", "grade": 3},
        headers=parent_headers,
    )
    assert r_bad_grade.status_code == 422

    created_ids: list[str] = []
    for i in range(5):
        rs = client.post(
            "/family/students",
            json={
                "nickname": f"Be {i+1}",
                "username": f"Kid_User_{i+1}",
                "password": "Password123!",
                "grade": 4 + i,
            },
            headers=parent_headers,
        )
        assert rs.status_code == 201, rs.text
        body = rs.json()
        assert body["owner_parent_id"] == parent_id
        assert body["username"] == f"kid_user_{i+1}"
        created_ids.append(body["student_id"])

    # Verify ParentStudentLink synced
    links = db.query(models.ParentStudentLink).filter_by(parent_id=parent_id).all()
    assert len(links) == 5

    # 6th student -> 400 max limit enforced
    r_sixth = client.post(
        "/family/students",
        json={"nickname": "Be 6", "username": "kid_user_6", "password": "Password123!", "grade": 9},
        headers=parent_headers,
    )
    assert r_sixth.status_code == 400

    # Delete 1 student so we can test duplicate username cleanly
    first_stud_id = created_ids[0]
    # Seed sessions, messages, bookmarks, independence score for cascade delete verification
    s_obj = models.Session(id="sess-del-1", user_id=first_stud_id, title="Del Sess")
    db.add(s_obj)
    db.flush()
    db.add(models.Message(id="msg-del-1", session_id=s_obj.id, sender_type="USER", content="Hello"))
    db.add(models.IndependenceScore(id="ind-del-1", session_id=s_obj.id, student_id=first_stud_id, score=90))
    db.add(
        models.ProblemBookmark(
            id="bm-del-1",
            student_id=first_stud_id,
            session_id=s_obj.id,
            title="Bai 1",
            problem_statement="x + 1 = 2",
        )
    )
    db.commit()

    # Non-owner monitor cannot delete -> 403
    other_parent = _seed_user(db, role="MONITOR", email="other_p@test.com", username="other_p")
    r_del_forbidden = client.delete(f"/family/students/{first_stud_id}", headers=_make_auth_header(other_parent))
    assert r_del_forbidden.status_code == 403

    # Owner deletes cleanly with cascade
    r_del_ok = client.delete(f"/family/students/{first_stud_id}", headers=parent_headers)
    assert r_del_ok.status_code == 200, r_del_ok.text
    assert db.query(models.User).filter_by(id=first_stud_id).first() is None
    assert db.query(models.Session).filter_by(id="sess-del-1").first() is None

    # Case-insensitive duplicate username rejected
    r_dup_user = client.post(
        "/family/students",
        json={"nickname": "Dup", "username": "KID_USER_2", "password": "Password123!", "grade": 6},
        headers=parent_headers,
    )
    assert r_dup_user.status_code == 400

    # GET /family/students
    r_list = client.get("/family/students", headers=parent_headers)
    assert r_list.status_code == 200
    assert len(r_list.json()) == 4

    # PUT /family/students/{id} with is_active=False bumps session_version and revokes refresh tokens
    target_id = created_ids[1]
    target_stud = db.query(models.User).filter_by(id=target_id).first()
    old_ver = target_stud.session_version
    db.add(
        models.RefreshToken(
            user_id=target_id,
            token_hash=auth.hash_refresh_token("tok-to-revoke-1"),
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            revoked=False,
        )
    )
    db.commit()

    r_lock = client.put(
        f"/family/students/{target_id}",
        json={"is_active": False, "nickname": "Be Hai Locked"},
        headers=parent_headers,
    )
    assert r_lock.status_code == 200, r_lock.text
    assert r_lock.json()["is_active"] is False

    db.expire_all()
    target_stud = db.query(models.User).filter_by(id=target_id).first()
    assert target_stud.session_version == old_ver + 1
    revoked_rt = db.query(models.RefreshToken).filter_by(user_id=target_id).first()
    assert revoked_rt.revoked is True

    # Reset password
    r_reset = client.post(
        f"/family/students/{target_id}/reset-password",
        json={"new_password": "NewPassword999!"},
        headers=parent_headers,
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["success"] is True

    # Pairing endpoints removed (404)
    assert client.post("/family/pairing-code", headers=parent_headers).status_code == 404
    assert client.get("/family/pairing-code", headers=parent_headers).status_code == 404
    assert client.post("/family/link-student", json={"code": "123456"}, headers=parent_headers).status_code == 404
    db.close()


# ==============================================================================
# AC-7: Parent Key Vault (/parent/api-keys*)
# ==============================================================================

def test_ac7_parent_key_vault_crud_verify_and_delete_promotion(isolated_env):
    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()

    parent = _seed_user(db, role="MONITOR", email="vault_p@test.com", username="vault_p")
    student = _seed_user(db, role="STUDENT", username="vault_s", grade=5, owner_parent_id=parent.id)
    p_headers = _make_auth_header(parent)
    s_headers = _make_auth_header(student)

    # STUDENT cannot access /parent/api-keys -> 403
    assert client.get("/parent/api-keys", headers=s_headers).status_code == 403
    assert client.post("/parent/api-keys", json={"label": "x", "api_key": "AIzaSy12345678901234567890"}, headers=s_headers).status_code == 403

    # Test-on-Save rejects 401/403
    with patch.object(
        AIGatewayService,
        "verify_api_key",
        return_value=(False, "ERR_BYOK_INVALID", "API Key not valid"),
    ):
        r_bad = client.post(
            "/parent/api-keys",
            json={"label": "Bad Key", "api_key": "AIzaSyInvalidKey0000000000000000000"},
            headers=p_headers,
        )
    assert r_bad.status_code == 400
    assert r_bad.json()["detail"]["error_code"] == "ERR_BYOK_INVALID"

    # First valid key auto is_default=True
    raw_k1 = "AIzaSyVaultFirstKey11111111111111111111"
    raw_k2 = "AIzaSyVaultSecondKey2222222222222222222"
    with patch.object(AIGatewayService, "verify_api_key", return_value=(True, None, None)):
        r_k1 = client.post("/parent/api-keys", json={"label": "Key 1", "api_key": raw_k1}, headers=p_headers)
        r_k2 = client.post("/parent/api-keys", json={"label": "Key 2", "api_key": raw_k2}, headers=p_headers)
    assert r_k1.status_code == 201 and r_k1.json()["is_default"] is True
    assert r_k2.status_code == 201 and r_k2.json()["is_default"] is False
    k1_id = r_k1.json()["id"]
    k2_id = r_k2.json()["id"]

    # Assign k1 to student
    student.assigned_api_key_id = k1_id
    db.commit()

    # GET never leaks raw key
    r_list = client.get("/parent/api-keys", headers=p_headers)
    assert r_list.status_code == 200
    assert raw_k1 not in r_list.text
    assert raw_k2 not in r_list.text
    assert r_list.json()["total"] == 2

    # Verify recovers INVALID -> ACTIVE
    k1_row = db.query(models.ParentApiKey).filter_by(id=k1_id).first()
    k1_row.status = "INVALID"
    db.commit()
    with patch.object(AIGatewayService, "verify_api_key", return_value=(True, None, None)):
        r_ver = client.post(f"/parent/api-keys/{k1_id}/verify", headers=p_headers)
    assert r_ver.status_code == 200
    assert r_ver.json()["success"] is True
    assert r_ver.json()["status"] == "ACTIVE"

    # Delete default key (k1) -> promotes k2 to default & sets student.assigned_api_key_id = NULL
    r_del = client.delete(f"/parent/api-keys/{k1_id}", headers=p_headers)
    assert r_del.status_code == 200
    db.expire_all()
    assert db.query(models.User).filter_by(id=student.id).first().assigned_api_key_id is None
    assert db.query(models.ParentApiKey).filter_by(id=k2_id).first().is_default is True
    db.close()


# ==============================================================================
# AC-8: Admin Video Signature, Guide Settings & Rollback Safety
# ==============================================================================

def test_ac8_admin_video_signature_guide_and_rollback_safety(isolated_env, monkeypatch):
    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()
    sync_redis = isolated_env["sync_redis"]

    admin = _seed_user(db, role="ADMIN", email="admin_vid@test.com", username="admin_vid")
    monitor = _seed_user(db, role="MONITOR", email="mon_vid@test.com", username="mon_vid")
    student = _seed_user(db, role="STUDENT", username="stud_vid", grade=6, owner_parent_id=monitor.id)

    a_headers = _make_auth_header(admin)
    m_headers = _make_auth_header(monitor)
    s_headers = _make_auth_header(student)

    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "demo-cloud")
    monkeypatch.setenv("CLOUDINARY_API_KEY", "demo-api-key")
    monkeypatch.setenv("CLOUDINARY_API_SECRET", "demo-api-secret")

    # Role guard on /upload/video-signature
    assert client.get("/upload/video-signature", headers=s_headers).status_code == 403
    assert client.get("/upload/video-signature", headers=m_headers).status_code == 403

    r_sig = client.get("/upload/video-signature", headers=a_headers)
    assert r_sig.status_code == 200, r_sig.text
    sig_data = r_sig.json()
    assert sig_data["folder"] == "socratickid/guides"
    assert sig_data["resource_type"] == "video"
    expected_sig = hashlib.sha256(
        f"folder=socratickid/guides&timestamp={sig_data['timestamp']}demo-api-secret".encode("utf-8")
    ).hexdigest()
    assert sig_data["signature"] == expected_sig

    # Save Cloudinary guide
    r_put_1 = client.put(
        "/admin/settings/api-key-guide",
        json={
            "source": "CLOUDINARY",
            "video_url": "https://res.cloudinary.com/demo-cloud/video/upload/v1/socratickid/guides/v1.mp4",
            "video_public_id": "socratickid/guides/v1",
            "ai_studio_url": "https://aistudio.google.com/apikey",
            "steps": ["Buoc 1", "Buoc 2"],
        },
        headers=a_headers,
    )
    assert r_put_1.status_code == 200, r_put_1.text
    assert r_put_1.json()["source"] == "CLOUDINARY"

    # Populate Redis cache via GET /guides/api-key (MONITOR & ADMIN allowed, STUDENT 403)
    assert client.get("/guides/api-key", headers=s_headers).status_code == 403
    r_guide_mon = client.get("/guides/api-key", headers=m_headers)
    assert r_guide_mon.status_code == 200
    assert r_guide_mon.json()["video_public_id"] == "socratickid/guides/v1"
    assert sync_redis.get(system_config_service.API_KEY_GUIDE_CACHE_KEY) is not None

    # Replace video with YouTube -> calls cloudinary.uploader.destroy & invalidates Redis cache
    with patch("routers.admin_settings.cloudinary.uploader.destroy") as mock_destroy:
        r_put_2 = client.put(
            "/admin/settings/api-key-guide",
            json={
                "source": "YOUTUBE",
                "video_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "ai_studio_url": "https://aistudio.google.com/apikey",
                "steps": ["Mo AI Studio", "Tao key"],
            },
            headers=a_headers,
        )
    assert r_put_2.status_code == 200
    mock_destroy.assert_called_once_with("socratickid/guides/v1", resource_type="video")
    assert sync_redis.get(system_config_service.API_KEY_GUIDE_CACHE_KEY) is None

    r_guide_adm = client.get("/guides/api-key", headers=a_headers)
    assert r_guide_adm.status_code == 200
    assert r_guide_adm.json()["source"] == "YOUTUBE"

    # Rollback safety: changing & rolling back AI model settings must NOT overwrite api_key_guide_*
    r_upd = client.put("/admin/settings", json={"primary_model": "gemini-3.8-flash"}, headers=a_headers)
    assert r_upd.status_code == 200
    audits = client.get("/admin/settings/audits", headers=a_headers).json()
    assert len(audits) >= 1
    r_rb = client.post(f"/admin/settings/rollback/{audits[0]['id']}", headers=a_headers)
    assert r_rb.status_code == 200

    r_guide_after = client.get("/guides/api-key", headers=m_headers)
    assert r_guide_after.status_code == 200
    assert r_guide_after.json()["source"] == "YOUTUBE"
    assert r_guide_after.json()["video_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    db.close()


# ==============================================================================
# Additional Contract Edge Cases: SSE Error Events, Invalid Fallback, Key Update, Admin Guide GET/Guards
# ==============================================================================

def test_ac5_to_ac8_sse_error_and_edge_contracts(isolated_env, monkeypatch):
    import router as agent_router_mod

    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()

    parent = _seed_user(db, role="MONITOR", email="edge_p@test.com", username="edge_p")
    other_parent = _seed_user(db, role="MONITOR", email="edge_other@test.com", username="edge_other")
    student = _seed_user(db, role="STUDENT", username="edge_s", grade=6, owner_parent_id=parent.id)
    p_headers = _make_auth_header(parent)
    s_headers = _make_auth_header(student)

    k_invalid_assigned = _seed_parent_key(
        db, parent_id=parent.id, plain_key="AIzaSyEdgeInvalidAssigned1111111111111", label="Assigned Bad", is_default=False, status_val="INVALID"
    )
    k_active_default = _seed_parent_key(
        db, parent_id=parent.id, plain_key="AIzaSyEdgeActiveDefault222222222222222", label="Active Default", is_default=True, status_val="ACTIVE"
    )
    student.assigned_api_key_id = k_invalid_assigned.id
    db.commit()
    db.refresh(student)

    # 1. Assigned key is INVALID -> skips INVALID and selects ACTIVE default key
    ctx = AIKeyResolver.resolve_for_student(db, student)
    assert ctx.key_id == k_active_default.id

    # If ALL candidate keys are INVALID -> 402 ERR_BYOK_INVALID
    k_active_default.status = "INVALID"
    db.commit()
    with pytest.raises(ByokResolutionError) as exc_all_inv:
        AIKeyResolver.resolve_for_student(db, student)
    assert exc_all_inv.value.status_code == 402
    assert exc_all_inv.value.error_code == "ERR_BYOK_INVALID"

    # 2. SSE `event: error` emitted mid-stream by /chat/orchestrator on 401 and on exhausted 429
    k_active_default.status = "ACTIVE"
    db.commit()
    sess = models.Session(id="sess-sse-err", user_id=student.id, title="SSE Err")
    db.add(sess)
    db.commit()

    def _raise_401_router(*args, **kwargs):
        cb = kwargs.get("failover_callback")
        if cb:
            cb(FakeApiError("401 API_KEY_INVALID", 401), kwargs.get("resolved_api_key", ""))
        raise RuntimeError("Should have raised ByokResolutionError")

    monkeypatch.setattr("orchestrator_bridge.agent_router", _raise_401_router)
    with patch("services.email_service.send_email", return_value=True):
        r_sse_401 = client.post(
            "/chat/orchestrator",
            json={"prompt": "1 + 1 = ?", "session_id": sess.id},
            headers=s_headers,
        )
    assert r_sse_401.status_code == 200
    assert "event: error" in r_sse_401.text
    assert '"error_code": "ERR_BYOK_INVALID"' in r_sse_401.text

    # Re-activate key and test SSE 429 exhaustion -> ERR_BYOK_QUOTA_EXCEEDED
    # Use a distinct session to avoid per-session Socratic anti-spam cooldown (HTTP 429)
    db.expire_all()
    k_row = db.query(models.ParentApiKey).filter_by(id=k_active_default.id).first()
    k_row.status = "ACTIVE"
    sess_429 = models.Session(id="sess-sse-err-429", user_id=student.id, title="SSE Err 429")
    db.add(sess_429)
    db.commit()

    def _raise_429_router(*args, **kwargs):
        cb = kwargs.get("failover_callback")
        if cb:
            cb(FakeApiError("429 RESOURCE_EXHAUSTED", 429), kwargs.get("resolved_api_key", ""))
        raise RuntimeError("Should have raised ByokResolutionError")

    monkeypatch.setattr("orchestrator_bridge.agent_router", _raise_429_router)
    r_sse_429 = client.post(
        "/chat/orchestrator",
        json={"prompt": "2 + 2 = ?", "session_id": sess_429.id},
        headers=s_headers,
    )
    assert r_sse_429.status_code == 200
    assert "event: error" in r_sse_429.text
    assert '"error_code": "ERR_BYOK_QUOTA_EXCEEDED"' in r_sse_429.text

    # 3. Google callback for existing locked user -> 403 ACCOUNT_LOCKED
    locked_g = _seed_user(
        db, role="MONITOR", email="locked_google@test.com", username="locked_g", is_active=False
    )
    r_g_locked = client.post(
        "/auth/google-callback",
        json={"email": locked_g.email, "google_id": "g-locked-1", "name": "Locked"},
    )
    assert r_g_locked.status_code == 403
    assert r_g_locked.json()["detail"]["error_code"] == "ACCOUNT_LOCKED"

    # 4. Non-owner cannot PUT /family/students/{id} -> 403
    r_put_forbidden = client.put(
        f"/family/students/{student.id}",
        json={"grade": 8},
        headers=_make_auth_header(other_parent),
    )
    assert r_put_forbidden.status_code == 403

    # 5. PUT /parent/api-keys/{key_id} & verify INVALID/QUOTA_EXCEEDED
    new_raw = "AIzaSyEdgeReplacedKey333333333333333333"
    with patch.object(AIGatewayService, "verify_api_key", return_value=(True, None, None)):
        r_upd_key = client.put(
            f"/parent/api-keys/{k_invalid_assigned.id}",
            json={"label": "Renamed Key", "api_key": new_raw, "is_default": True},
            headers=p_headers,
        )
    assert r_upd_key.status_code == 200, r_upd_key.text
    assert r_upd_key.json()["label"] == "Renamed Key"
    assert r_upd_key.json()["is_default"] is True
    assert r_upd_key.json()["status"] == "ACTIVE"
    assert new_raw not in r_upd_key.text

    with patch.object(
        AIGatewayService,
        "verify_api_key",
        return_value=(False, "ERR_BYOK_QUOTA_EXCEEDED", "Quota hit"),
    ):
        r_ver_q = client.post(f"/parent/api-keys/{k_invalid_assigned.id}/verify", headers=p_headers)
    assert r_ver_q.status_code == 200
    assert r_ver_q.json()["success"] is False
    assert r_ver_q.json()["status"] == "QUOTA_EXCEEDED"

    # 6. Admin Guide GET endpoint & non-admin PUT guard
    admin = _seed_user(db, role="ADMIN", email="edge_adm@test.com", username="edge_adm")
    a_headers = _make_auth_header(admin)
    r_get_adm_guide = client.get("/admin/settings/api-key-guide", headers=a_headers)
    assert r_get_adm_guide.status_code == 200
    assert "ai_studio_url" in r_get_adm_guide.json()

    r_put_mon_forbidden = client.put(
        "/admin/settings/api-key-guide",
        json={"source": "NONE", "steps": ["Test"]},
        headers=p_headers,
    )
    assert r_put_mon_forbidden.status_code == 403
    db.close()


# ==============================================================================
# Gate 2 Regression Fixes: Session Auth, Sanitizer, Verify Transient 503,
# Bookmark Flashcard BYOK, Decrypt Failure, owner_parent_id Fallback, Role Guards
# ==============================================================================

def test_gate2_regression_fixes(isolated_env, monkeypatch):
    from services.ai_gateway_service import sanitize_error_message
    import orchestrator_bridge
    import schemas

    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()

    parent = _seed_user(db, role="MONITOR", email="g2_parent@test.com", username="g2_parent")
    student = _seed_user(db, role="STUDENT", username="g2_student", grade=6, owner_parent_id=parent.id)
    other_student = _seed_user(db, role="STUDENT", username="g2_other", grade=7, owner_parent_id=parent.id)
    admin = _seed_user(db, role="ADMIN", email="g2_admin@test.com", username="g2_admin")

    p_headers = _make_auth_header(parent)
    s_headers = _make_auth_header(student)
    o_headers = _make_auth_header(other_student)
    a_headers = _make_auth_header(admin)

    # 1. /chat/orchestrator: block anonymous (401) & wrong owner (403) on real user session,
    #    while preserving compatibility for existing_session.user_id == "guest-user-id"
    real_sess = models.Session(id="g2-real-sess", user_id=student.id, title="Real Session")
    guest_user = models.User(id="guest-user-id", email="guest@socratickid.local", hashed_password="g", role="GUEST")
    db.add_all([real_sess, guest_user])
    db.flush()
    compat_guest_sess = models.Session(id="g2-compat-guest-sess", user_id="guest-user-id", title="Compat Guest")
    db.add(compat_guest_sess)
    db.commit()

    r_anon = client.post("/chat/orchestrator", json={"prompt": "1+1=?", "session_id": real_sess.id})
    assert r_anon.status_code == 401

    r_wrong_owner = client.post(
        "/chat/orchestrator",
        json={"prompt": "1+1=?", "session_id": real_sess.id},
        headers=o_headers,
    )
    assert r_wrong_owner.status_code == 403

    def _fake_guest_stream(**kwargs):
        assert kwargs["resolved_api_key"] == "AIzaSySystemTestKey0000000000000000001"
        yield 'event: message\ndata: {"text": "Chao ban!"}\n\n'
        yield 'event: done\ndata: {"emotion": "suggesting"}\n\n'

    monkeypatch.setattr(orchestrator_bridge, "process_query_with_orchestrator", _fake_guest_stream)
    r_compat = client.post(
        "/chat/orchestrator",
        json={"prompt": "2+2=?", "session_id": compat_guest_sess.id},
    )
    assert r_compat.status_code == 200, r_compat.text

    # 2. sanitize_error_message: raw AIza... and ?key=... masked in DB and /parent/api-keys responses
    leaked_raw = "AIzaSySecretLeakTestKey1234567890ABCDEFG"
    sanitized = sanitize_error_message(
        f"Error at https://generativelanguage.googleapis.com?key={leaked_raw} with token {leaked_raw}"
    )
    assert leaked_raw not in sanitized
    assert "AIza••••" in sanitized or "key=••••" in sanitized

    with patch.object(
        AIGatewayService,
        "verify_api_key",
        return_value=(False, "ERR_BYOK_QUOTA_EXCEEDED", f"429 quota for ?key={leaked_raw} ({leaked_raw})"),
    ):
        r_save_q = client.post(
            "/parent/api-keys",
            json={"label": "Quota Masked", "api_key": leaked_raw},
            headers=p_headers,
        )
    assert r_save_q.status_code == 201, r_save_q.text
    saved_q = r_save_q.json()
    assert leaked_raw not in r_save_q.text
    assert leaked_raw not in (saved_q.get("last_error_message") or "")
    assert "••••" in (saved_q.get("last_error_message") or "")

    db.expire_all()
    db_q_row = db.query(models.ParentApiKey).filter_by(id=saved_q["id"]).first()
    assert leaked_raw not in (db_q_row.last_error_message or "")

    # 3. ERR_BYOK_VERIFY_FAILED: POST returns 503 without saving; POST /{id}/verify keeps prior ACTIVE status
    transient_raw = "AIzaSyTransientKeyTest12345678901234567"
    with patch.object(
        AIGatewayService,
        "verify_api_key",
        return_value=(False, "ERR_BYOK_VERIFY_FAILED", "Upstream timeout"),
    ):
        r_503 = client.post(
            "/parent/api-keys",
            json={"label": "Transient Key", "api_key": transient_raw},
            headers=p_headers,
        )
    assert r_503.status_code == 503
    assert r_503.json()["detail"]["error_code"] == "ERR_BYOK_VERIFY_FAILED"
    assert db.query(models.ParentApiKey).filter_by(parent_id=parent.id, label="Transient Key").first() is None

    k_active = _seed_parent_key(
        db,
        parent_id=parent.id,
        plain_key="AIzaSyKeepActiveOnVerifyFail12345678901",
        label="Keep Active",
        is_default=True,
        status_val="ACTIVE",
    )
    with patch.object(
        AIGatewayService,
        "verify_api_key",
        return_value=(False, "ERR_BYOK_VERIFY_FAILED", "Network blip"),
    ):
        r_ver_fail = client.post(f"/parent/api-keys/{k_active.id}/verify", headers=p_headers)
    assert r_ver_fail.status_code == 200
    assert r_ver_fail.json()["success"] is False
    assert r_ver_fail.json()["status"] == "ACTIVE"
    db.expire_all()
    assert db.query(models.ParentApiKey).filter_by(id=k_active.id).first().status == "ACTIVE"

    # 4. POST /bookmarks/{id}/flashcard uses parent's BYOK key (not system key)
    bm = models.ProblemBookmark(
        id="g2-bm-1",
        student_id=student.id,
        session_id=real_sess.id,
        title="Bai tap 1",
        problem_snapshot="Tim x biet x + 2 = 5",
        problem_statement="Tim x biet x + 2 = 5",
    )
    db.add(bm)
    db.add(models.Message(id="g2-msg-1", session_id=real_sess.id, sender_type="USER", content="Tim x biet x + 2 = 5"))
    db.add(models.Message(id="g2-msg-2", session_id=real_sess.id, sender_type="AGENT_TUTOR", content="Em thu tru 2 hai ve nhe!"))
    db.commit()

    fake_fc = schemas.FlashcardContent(
        problem_statement="Tim x biet $x + 2 = 5$",
        key_takeaway="Chuyen ve doi dau",
        final_answer="$x = 3$",
        topic_tag="Phuong trinh",
    )
    with patch("routers.bookmarks.generate_flashcard_content", return_value=fake_fc) as mock_fc, patch(
        "routers.bookmarks.extract_problem_boundary",
        return_value=schemas.ProblemBoundaryResult(
            extracted_problem="Tim x biet x + 2 = 5",
            boundary_start_index=0,
            boundary_end_index=1,
            filtered_messages=[],
        ),
    ):
        r_fc = client.post(f"/bookmarks/{bm.id}/flashcard", headers=s_headers)
    assert r_fc.status_code == 200, r_fc.text
    assert mock_fc.call_args.kwargs["api_key"] == "AIzaSyKeepActiveOnVerifyFail12345678901"
    assert mock_fc.call_args.kwargs["allow_system_fallback"] is False

    # 5. decrypt_api_key failure -> AIKeyResolver raises ERR_BYOK_INVALID (402), NOT ERR_NO_API_KEY
    db.query(models.ParentApiKey).filter_by(parent_id=parent.id).delete()
    bad_cipher_key = models.ParentApiKey(
        id="g2-bad-cipher",
        parent_id=parent.id,
        label="Corrupted Cipher",
        encrypted_api_key="not-a-valid-fernet-token",
        key_masked="AIzaSy••••••0000",
        key_fingerprint="0" * 64,
        is_default=True,
        status="ACTIVE",
    )
    db.add(bad_cipher_key)
    db.commit()
    with pytest.raises(ByokResolutionError) as exc_dec:
        AIKeyResolver.resolve_for_student(db, student)
    assert exc_dec.value.status_code == 402
    assert exc_dec.value.error_code == "ERR_BYOK_INVALID"

    # 6. GET /insights/{student_id} & POST /badges/check work via owner_parent_id without ParentStudentLink
    assert (
        db.query(models.ParentStudentLink)
        .filter_by(parent_id=parent.id, student_id=student.id)
        .first()
        is None
    )
    r_ins_get = client.get(f"/insights/{student.id}", headers=p_headers)
    assert r_ins_get.status_code == 200, r_ins_get.text
    assert r_ins_get.json()["student_id"] == student.id

    with patch("routers.insights.calculate_student_streak", return_value=(1, 1)):
        r_badge = client.post(f"/badges/check?student_id={student.id}", headers=p_headers)
    assert r_badge.status_code == 200, r_badge.text
    assert r_badge.json()["student_id"] == student.id

    # Unmocked check on other_student (owner_parent_id only, no ParentStudentLink, no SQLite CAST(Date) rows)
    r_badge_other = client.post(f"/badges/check?student_id={other_student.id}", headers=p_headers)
    assert r_badge_other.status_code == 200, r_badge_other.text
    assert r_badge_other.json()["student_id"] == other_student.id

    # 7. Role guards: /gemini/* requires ADMIN; /parent/alerts/preview-* requires MONITOR/ADMIN
    assert client.post("/gemini/generate", json={"session_id": "s1", "prompt": "Hi"}, headers=s_headers).status_code == 403
    assert client.post("/gemini/generate", json={"session_id": "s1", "prompt": "Hi"}, headers=p_headers).status_code == 403
    assert client.get("/gemini/models", headers=s_headers).status_code == 403
    assert client.get("/gemini/models", headers=p_headers).status_code == 403

    with patch(
        "routers.chat.gateway_generate_with_telemetry",
        return_value=pytypes.SimpleNamespace(text="Admin OK"),
    ):
        r_gem_adm = client.post("/gemini/generate", json={"session_id": "s1", "prompt": "Hi"}, headers=a_headers)
    assert r_gem_adm.status_code == 200
    assert r_gem_adm.json()["response"] == "Admin OK"

    with patch.object(AIGatewayService, "list_models", return_value=[pytypes.SimpleNamespace(name="models/gemini-2.5-flash")]):
        r_mod_adm = client.get("/gemini/models", headers=a_headers)
    assert r_mod_adm.status_code == 200
    assert "models/gemini-2.5-flash" in r_mod_adm.json()["supported_models"]

    acad_payload = {"student_id": student.id, "student_name": "Be", "grade": 6}
    safe_payload = {
        "student_id": student.id,
        "student_name": "Be",
        "grade": 6,
        "original_message": "Noi dung test",
    }
    assert client.post("/parent/alerts/preview-academic", json=acad_payload, headers=s_headers).status_code == 403
    assert client.post("/parent/alerts/preview-safety", json=safe_payload, headers=s_headers).status_code == 403

    with patch(
        "routers.insights.generate_academic_alert_email",
        return_value=schemas.AcademicAlertEmailResult(
            email_subject="Subj",
            student_name="Be",
            grade=6,
            trigger_reason="Test",
            summary="Sum",
            strengths_observed="Good",
            learning_gap_analysis="Gap",
            suggested_conversation_opener="Hi",
        ),
    ):
        assert client.post("/parent/alerts/preview-academic", json=acad_payload, headers=p_headers).status_code == 200

    with patch(
        "routers.insights.generate_safety_alert_email",
        return_value=schemas.SafetyAlertEmailResult(
            email_subject="Safe",
            student_name="Be",
            grade=6,
            violation_category="Ngôn từ không phù hợp",
            censored_snippet="***",
            context_analysis="Ctx",
            tone_guidance_for_parent="Calm",
            actionable_parent_advice=["Step 1"],
            suggested_conversation_opener="Hi",
        ),
    ):
        assert client.post("/parent/alerts/preview-safety", json=safe_payload, headers=p_headers).status_code == 200
    db.close()


def test_verify_api_key_uses_3_5_flash_lite_and_skips_tts_models():
    """
    Regression test:
    - verify_api_key mặc định dùng `gemini-3.5-flash-lite`.
    - Khi rơi xuống fallback `list_models()`, tuyệt đối bỏ qua các model không hỗ trợ TEXT
      như `models/gemini-2.5-flash-preview-tts`, `gemini-2.5-flash-image`, `gemini-omni-1.2-flash`.
    """
    attempted_models: list[str] = []

    def _fake_generate(api_key: str, model_name: str, **kwargs):
        attempted_models.append(model_name)
        if model_name == "gemini-3.5-flash-lite":
            return pytypes.SimpleNamespace(text="OK")
        raise RuntimeError("Unexpected model")

    with patch.object(AIGatewayService, "generate_content", side_effect=_fake_generate):
        ok, err_code, err_msg = AIGatewayService.verify_api_key("AIzaSyVerifyDefault35Lite00000000000000")
    assert ok is True
    assert err_code is None
    assert err_msg is None
    assert attempted_models == ["gemini-3.5-flash-lite"]

    # Case 2: Curated models 404, list_models trả về TTS & Image đứng đầu danh sách -> phải bỏ qua TTS/Image
    fallback_attempted: list[str] = []

    def _fake_fallback_generate(api_key: str, model_name: str, **kwargs):
        fallback_attempted.append(model_name)
        if "tts" in model_name or "image" in model_name or "omni" in model_name:
            raise RuntimeError("400 INVALID_ARGUMENT: response modalities (TEXT) is not supported")
        if model_name == "gemini-2.0-flash":
            return pytypes.SimpleNamespace(text="OK")
        raise RuntimeError("404 NOT_FOUND: models/" + model_name + " is not found")

    fake_models = [
        pytypes.SimpleNamespace(name="models/gemini-2.5-flash-preview-tts"),
        pytypes.SimpleNamespace(name="models/gemini-2.5-pro-preview-tts"),
        pytypes.SimpleNamespace(name="models/gemini-2.5-flash-image"),
        pytypes.SimpleNamespace(name="models/gemini-omni-1.2-flash"),
        pytypes.SimpleNamespace(name="models/gemini-2.0-flash"),
    ]
    with (
        patch.object(AIGatewayService, "generate_content", side_effect=_fake_fallback_generate),
        patch.object(AIGatewayService, "list_models", return_value=fake_models),
    ):
        ok2, err_code2, err_msg2 = AIGatewayService.verify_api_key("AIzaSyVerifyFallbackSkipTTS0000000000")

    assert ok2 is True, err_msg2
    assert err_code2 is None
    assert "gemini-2.5-flash-preview-tts" not in fallback_attempted
    assert "gemini-2.5-flash-image" not in fallback_attempted
    assert "gemini-omni-1.2-flash" not in fallback_attempted
    assert "gemini-2.0-flash" in fallback_attempted


def test_alert_email_worker_and_preview_use_parent_byok_never_system_key(isolated_env, monkeypatch):
    """
    Xác minh cả Background Alert Worker (`workers/alert_email_worker.py`) và
    2 endpoint preview (`/parent/alerts/preview-academic`, `/parent/alerts/preview-safety`)
    đều dùng BYOK key của Phụ huynh (không dùng `GEMINI_API_KEY` hệ thống cho MONITOR),
    và tự fallback về mẫu chuẩn khi Phụ huynh chưa có key hoặc hết quota.
    """
    from workers import alert_email_worker
    from services import email_service

    client = isolated_env["client"]
    db = isolated_env["SessionLocal"]()
    email_service.clear_sent_emails()

    sys_key = "AIzaSySystemTestKey0000000000000000001"
    parent_byok_key = "AIzaSyParentAlertByokKey11111111111111"

    parent_no_key = _seed_user(db, role="MONITOR", email="alert_nokey@test.com", username="alert_nokey")
    student_no_key = _seed_user(db, role="STUDENT", username="alert_stud_nokey", grade=5, owner_parent_id=parent_no_key.id)

    parent_with_key = _seed_user(db, role="MONITOR", email="alert_withkey@test.com", username="alert_withkey")
    key_row = _seed_parent_key(
        db,
        parent_id=parent_with_key.id,
        plain_key=parent_byok_key,
        label="Parent Alert Key",
        is_default=True,
        status_val="ACTIVE",
    )
    student_with_key = _seed_user(
        db,
        role="STUDENT",
        username="alert_stud_withkey",
        grade=6,
        owner_parent_id=parent_with_key.id,
        assigned_api_key_id=key_row.id,
    )
    admin = _seed_user(db, role="ADMIN", email="alert_adm@test.com", username="alert_adm")

    p_nokey_headers = _make_auth_header(parent_no_key)
    p_withkey_headers = _make_auth_header(parent_with_key)
    a_headers = _make_auth_header(admin)

    seen_api_keys: list[str] = []

    def _fake_gateway_generate(**kwargs):
        k = kwargs["api_key"]
        seen_api_keys.append(k)
        contents = str(kwargs.get("contents") or "")
        if "SAFETY_ALERT" in contents:
            return pytypes.SimpleNamespace(
                text=json.dumps({
                    "alert_type": "SAFETY_ALERT",
                    "email_subject": "[SocraticKid] Nhac nho ngon tu",
                    "student_name": "Be",
                    "grade": 6,
                    "violation_category": "Ngon tu chua phu hop",
                    "censored_snippet": "bot ngu",
                    "context_analysis": "Phan tich",
                    "tone_guidance_for_parent": "Binh tinh",
                    "actionable_parent_advice": ["Loi khuyen 1"],
                    "suggested_conversation_opener": "Chao con",
                })
            )
        if "ACADEMIC_ALERT" in contents:
            return pytypes.SimpleNamespace(
                text=json.dumps({
                    "alert_type": "ACADEMIC_ALERT",
                    "email_subject": "[SocraticKid] Bao cao hoc tap",
                    "student_name": "Be",
                    "grade": 6,
                    "trigger_reason": "3 bai duoi 60d",
                    "summary": "Tom tat",
                    "strengths_observed": "Cham chi",
                    "learning_gap_analysis": "Can on tap",
                    "actionable_parent_advice": ["Loi khuyen 1"],
                    "suggested_conversation_opener": "Toi nay minh xem bai nhe",
                })
            )
        return pytypes.SimpleNamespace(
            text=json.dumps({
                "friendly_parent_title": "[Lớp 6] Số học – Tìm x",
                "grade": 6,
                "topic": "Số học",
                "subtopic_type": "Tìm x",
                "short_summary": "Tìm x cơ bản",
            })
        )

    monkeypatch.setattr("middleware.gemini_telemetry.gateway_generate_with_telemetry", _fake_gateway_generate)

    # 1. Preview endpoints: MONITOR without key -> template fallback (0 system key calls)
    acad_payload = {"student_id": student_no_key.id, "student_name": "Be Khong Key", "grade": 5}
    safe_payload = {
        "student_id": student_no_key.id,
        "student_name": "Be Khong Key",
        "grade": 5,
        "original_message": "bot ngu",
    }
    r_prev_acad_nk = client.post("/parent/alerts/preview-academic", json=acad_payload, headers=p_nokey_headers)
    r_prev_safe_nk = client.post("/parent/alerts/preview-safety", json=safe_payload, headers=p_nokey_headers)
    assert r_prev_acad_nk.status_code == 200 and r_prev_acad_nk.json()["is_fallback"] is True
    assert r_prev_safe_nk.status_code == 200 and r_prev_safe_nk.json()["is_fallback"] is True
    assert sys_key not in seen_api_keys
    assert len(seen_api_keys) == 0

    # 2. Preview endpoints: MONITOR with BYOK key -> uses parent_byok_key (never sys_key)
    seen_api_keys.clear()
    r_prev_acad_wk = client.post(
        "/parent/alerts/preview-academic",
        json={"student_id": student_with_key.id, "student_name": "Be Co Key", "grade": 6},
        headers=p_withkey_headers,
    )
    r_prev_safe_wk = client.post(
        "/parent/alerts/preview-safety",
        json={"student_id": student_with_key.id, "student_name": "Be Co Key", "grade": 6, "original_message": "bot ngu"},
        headers=p_withkey_headers,
    )
    assert r_prev_acad_wk.status_code == 200 and r_prev_acad_wk.json()["is_fallback"] is False
    assert r_prev_safe_wk.status_code == 200 and r_prev_safe_wk.json()["is_fallback"] is False
    assert seen_api_keys == [parent_byok_key, parent_byok_key]
    assert sys_key not in seen_api_keys

    # 3. Preview endpoints: ADMIN -> uses system key
    seen_api_keys.clear()
    r_prev_adm = client.post("/parent/alerts/preview-academic", json=acad_payload, headers=a_headers)
    assert r_prev_adm.status_code == 200 and r_prev_adm.json()["is_fallback"] is False
    assert seen_api_keys == [sys_key]

    # 4. Worker safety & academic alerts (owner_parent_id only, NO ParentStudentLink):
    #    - student_no_key -> sends fallback email without calling Gemini system key
    #    - student_with_key -> calls Gemini with parent_byok_key (never sys_key) and sends email
    seen_api_keys.clear()
    log_nk = models.OrchestratorLog(
        user_id=student_no_key.id,
        user_query="Đồ bot ngu!",
        target_agent="SAFETY_AGENT",
        reason="Phát hiện ngôn từ profanity",
        notify_parent=True,
        parent_notified_at=None,
    )
    log_wk = models.OrchestratorLog(
        user_id=student_with_key.id,
        user_query="Đồ bot ngu!",
        target_agent="SAFETY_AGENT",
        reason="Phát hiện ngôn từ profanity",
        notify_parent=True,
        parent_notified_at=None,
    )
    db.add_all([log_nk, log_wk])

    sess_wk = models.Session(user_id=student_with_key.id, title="Session WK")
    db.add(sess_wk)
    db.flush()
    for idx in range(3):
        db.add(
            models.IndependenceScore(
                session_id=sess_wk.id,
                student_id=student_with_key.id,
                score=40,
                hints_used=2,
                not_understood_count=1,
                problem_text=f"Tim x biet x + {idx + 1} = 5",
                friendly_parent_title=None if idx == 0 else f"[Lớp 6] Số học – Bài {idx}",
            )
        )
    db.commit()

    with patch("workers.alert_email_worker.send_email", side_effect=email_service.send_email):
        counts = alert_email_worker.process_email_alerts_once(db, cooldown_hours=24)

    assert counts["safety_alerts"] == 2
    assert counts["academic_alerts"] == 1
    assert sys_key not in seen_api_keys
    # Title generation (for idx==0), safety alert for student_with_key, academic alert for student_with_key -> all parent_byok_key
    assert seen_api_keys and all(k == parent_byok_key for k in seen_api_keys)

    sent = email_service.get_sent_emails()
    recipients = {m["to_email"] for m in sent}
    assert parent_no_key.email in recipients
    assert parent_with_key.email in recipients
    db.close()
