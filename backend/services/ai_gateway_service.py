"""
Phase 1 BYOK: AI Gateway Service (`google-genai==2.25.0`)
=========================================================
Loại bỏ hoàn toàn SDK cũ & cấu hình API Key toàn cục gây Race Condition.
Cung cấp lớp trừu tượng `AIProvider`:
  - `GoogleNativeProvider` (Phase 1): tạo `genai.Client(api_key=...)` độc lập theo từng key,
    cache LRU thread-safe theo SHA-256 của key (tuyệt đối không lộ raw key trong cache key/log).
  - `OpenAICompatibleGatewayProvider` (Phase 2 stub): sẵn khe cắm cho gói PLUS/PRO hoặc proxy.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import Any, Iterator, Optional

from google import genai
from google.genai import types

logger = logging.getLogger("ai_gateway_service")

_DEFAULT_TIMEOUT_SECONDS = 30.0
_CLIENT_CACHE_MAXSIZE = 256

_AUTH_ERROR_MARKERS = (
    "api_key_invalid",
    "api key not valid",
    "invalid api key",
    "permission_denied",
    "permissiondenied",
    "unauthenticated",
    "unauthorized",
    "invalid_argument: api key",
)

_QUOTA_ERROR_MARKERS = (
    "resource_exhausted",
    "resourceexhausted",
    "quota",
    "rate limit",
    "too many requests",
)

_NOT_FOUND_ERROR_MARKERS = (
    "not_found",
    "not found",
    "is not found for api version",
    "models/",
)

_NON_TEXT_MODEL_MARKERS = (
    "-tts",
    "tts",
    "-image",
    "nano-banana",
    "imagen",
    "embedding",
    "veo",
    "lyria",
    "transcribe",
    "omni",
    "native-audio",
    "realtime",
    "robotics",
    "computer-use",
    "aqa",
)

_VERIFY_CURATED_TEXT_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)

_GOOGLE_API_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z_-]{10,}")
_QUERY_KEY_PATTERN = re.compile(r"(key=)([^&\s\"']+)", re.IGNORECASE)


def sanitize_error_message(msg: Optional[str]) -> str:
    """Che mờ mọi API Key (AIza... hoặc key=...) khỏi thông báo lỗi trước khi lưu DB, gửi email hoặc trả HTTP."""
    if msg is None:
        return ""
    text = str(msg)
    text = _GOOGLE_API_KEY_PATTERN.sub("AIza••••", text)
    text = _QUERY_KEY_PATTERN.sub(r"\1••••", text)
    return text


def _hash_key_for_cache(api_key: str) -> str:
    return hashlib.sha256(api_key.strip().encode("utf-8")).hexdigest()


def _extract_http_status(err: Exception) -> Optional[int]:
    """Trích xuất mã HTTP status từ google.genai.errors.APIError hoặc exception bất kỳ."""
    code = getattr(err, "code", None)
    if isinstance(code, int):
        return code
    status_code = getattr(err, "status_code", None)
    if isinstance(status_code, int):
        return status_code
    resp = getattr(err, "response", None)
    if resp is not None:
        sc = getattr(resp, "status_code", None)
        if isinstance(sc, int):
            return sc
    return None


def is_auth_error(err: Exception) -> bool:
    """Kiểm tra lỗi xác thực API Key (401/403 / API_KEY_INVALID / PERMISSION_DENIED)."""
    status = _extract_http_status(err)
    if status in (401, 403):
        return True
    msg = str(err).lower()
    if any(m in msg for m in _AUTH_ERROR_MARKERS):
        return True
    if "401" in msg and ("unauth" in msg or "key" in msg or "credential" in msg):
        return True
    if "403" in msg and ("permission" in msg or "forbidden" in msg or "key" in msg or "disabled" in msg):
        return True
    return False


def is_quota_error(err: Exception) -> bool:
    """Kiểm tra lỗi hết quota / rate-limit 429 (RESOURCE_EXHAUSTED)."""
    status = _extract_http_status(err)
    if status == 429:
        return True
    msg = str(err).lower()
    return "429" in msg or any(m in msg for m in _QUOTA_ERROR_MARKERS)


def is_model_not_found_error(err: Exception) -> bool:
    """Kiểm tra lỗi 404 NOT_FOUND khi model_name chưa tồn tại hoặc không hỗ trợ."""
    status = _extract_http_status(err)
    if status == 404:
        return True
    msg = str(err).lower()
    return ("404" in msg or "not_found" in msg or "is not found" in msg) and not is_auth_error(err)


def _is_unsupported_text_modality_error(err: Exception) -> bool:
    """Kiểm tra lỗi 400 khi model không hỗ trợ response modality TEXT (VD: model TTS/Audio/Image)."""
    msg = str(err).lower()
    return (
        "response modalities" in msg
        or ("modality" in msg and "not supported" in msg)
        or ("invalid_argument" in msg and "not supported by the model" in msg)
    ) and not is_auth_error(err)


def _is_text_chat_gemini_model(model_name: str) -> bool:
    """Chỉ chọn model Gemini hỗ trợ chat văn bản, loại bỏ TTS / Image / Embedding / Audio."""
    lower = (model_name or "").strip().lower()
    if "gemini" not in lower:
        return False
    return not any(marker in lower for marker in _NON_TEXT_MODEL_MARKERS)


class AIProvider(ABC):
    """Giao diện trừu tượng cho nhà cung cấp AI (Phase 1: GoogleNative, Phase 2: Gateway)."""

    @abstractmethod
    def get_client(self, api_key: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    def generate_content(
        self,
        api_key: str,
        model_name: str,
        contents: Any,
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> Any:
        raise NotImplementedError

    @abstractmethod
    def generate_content_stream(
        self,
        api_key: str,
        model_name: str,
        contents: Any,
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> Iterator[Any]:
        raise NotImplementedError

    @abstractmethod
    def list_models(self, api_key: str) -> list[Any]:
        raise NotImplementedError


class GoogleNativeProvider(AIProvider):
    """
    Phase 1 Provider sử dụng trực tiếp SDK `google-genai` (`genai.Client(api_key=...)`).
    Mỗi key có một `genai.Client` độc lập, được cache LRU an toàn đa luồng theo SHA-256 của key.
    """

    def __init__(self, max_cached_clients: int = _CLIENT_CACHE_MAXSIZE) -> None:
        self._lock = threading.RLock()
        self._clients: OrderedDict[str, genai.Client] = OrderedDict()
        self._max_cached_clients = max(16, int(max_cached_clients))

    def get_client(self, api_key: str) -> genai.Client:
        cleaned = (api_key or "").strip()
        if not cleaned:
            raise ValueError("API Key không được để trống khi khởi tạo genai.Client.")

        key_hash = _hash_key_for_cache(cleaned)
        with self._lock:
            existing = self._clients.get(key_hash)
            if existing is not None:
                self._clients.move_to_end(key_hash)
                return existing

            client = genai.Client(
                api_key=cleaned,
                http_options=types.HttpOptions(timeout=int(_DEFAULT_TIMEOUT_SECONDS * 1000)),
            )
            self._clients[key_hash] = client
            if len(self._clients) > self._max_cached_clients:
                self._clients.popitem(last=False)
            return client

    def clear_cache(self) -> None:
        with self._lock:
            self._clients.clear()

    @staticmethod
    def _build_config(
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> types.GenerateContentConfig:
        timeout_ms = max(1000, int(float(timeout) * 1000))
        config_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "top_p": top_p,
            "max_output_tokens": max_output_tokens,
            "http_options": types.HttpOptions(timeout=timeout_ms),
        }
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if response_mime_type:
            config_kwargs["response_mime_type"] = response_mime_type
        return types.GenerateContentConfig(**config_kwargs)

    @staticmethod
    def _normalize_model_name(model_name: str) -> str:
        name = (model_name or "").strip()
        if name.startswith("models/"):
            return name[len("models/") :]
        return name

    def generate_content(
        self,
        api_key: str,
        model_name: str,
        contents: Any,
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> Any:
        client = self.get_client(api_key)
        config = self._build_config(
            system_instruction=system_instruction,
            temperature=temperature,
            top_p=top_p,
            max_output_tokens=max_output_tokens,
            response_mime_type=response_mime_type,
            timeout=timeout,
        )
        return client.models.generate_content(
            model=self._normalize_model_name(model_name),
            contents=contents,
            config=config,
        )

    def generate_content_stream(
        self,
        api_key: str,
        model_name: str,
        contents: Any,
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> Iterator[Any]:
        client = self.get_client(api_key)
        config = self._build_config(
            system_instruction=system_instruction,
            temperature=temperature,
            top_p=top_p,
            max_output_tokens=max_output_tokens,
            response_mime_type=response_mime_type,
            timeout=timeout,
        )
        return client.models.generate_content_stream(
            model=self._normalize_model_name(model_name),
            contents=contents,
            config=config,
        )

    def list_models(self, api_key: str) -> list[Any]:
        client = self.get_client(api_key)
        pager = client.models.list()
        models: list[Any] = []
        for m in pager:
            actions = getattr(m, "supported_actions", None) or []
            if not actions or "generateContent" in actions:
                models.append(m)
        return models


class OpenAICompatibleGatewayProvider(AIProvider):
    """
    Phase 2 Stub: Giao diện cắm cho Gateway OpenAI-compatible (Managed PLUS/PRO hoặc proxy).
    """

    def __init__(self, base_url: Optional[str] = None) -> None:
        self.base_url = base_url

    def get_client(self, api_key: str) -> Any:
        raise NotImplementedError("OpenAICompatibleGatewayProvider sẽ được kích hoạt ở Phase 2.")

    def generate_content(self, api_key: str, model_name: str, contents: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("OpenAICompatibleGatewayProvider sẽ được kích hoạt ở Phase 2.")

    def generate_content_stream(self, api_key: str, model_name: str, contents: Any, **kwargs: Any) -> Iterator[Any]:
        raise NotImplementedError("OpenAICompatibleGatewayProvider sẽ được kích hoạt ở Phase 2.")

    def list_models(self, api_key: str) -> list[Any]:
        raise NotImplementedError("OpenAICompatibleGatewayProvider sẽ được kích hoạt ở Phase 2.")


class AIGatewayService:
    """
    Facade điều phối trung tâm cho mọi lời gọi Gemini API trong toàn hệ thống.
    Mặc định dùng `GoogleNativeProvider` (có thể hoán đổi sang provider khác ở Phase 2).
    """

    _default_provider: GoogleNativeProvider = GoogleNativeProvider()

    @staticmethod
    def sanitize_error_message(msg: Optional[str]) -> str:
        return sanitize_error_message(msg)

    @classmethod
    def get_provider(cls) -> AIProvider:
        return cls._default_provider

    @classmethod
    def get_client(cls, api_key: str) -> genai.Client:
        return cls._default_provider.get_client(api_key)

    @classmethod
    def clear_client_cache(cls) -> None:
        cls._default_provider.clear_cache()

    @classmethod
    def generate_content(
        cls,
        api_key: str,
        model_name: str,
        contents: Any,
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> Any:
        return cls._default_provider.generate_content(
            api_key=api_key,
            model_name=model_name,
            contents=contents,
            system_instruction=system_instruction,
            temperature=temperature,
            top_p=top_p,
            max_output_tokens=max_output_tokens,
            response_mime_type=response_mime_type,
            timeout=timeout,
        )

    @classmethod
    def generate_content_stream(
        cls,
        api_key: str,
        model_name: str,
        contents: Any,
        system_instruction: Optional[str] = None,
        temperature: float = 0.35,
        top_p: float = 0.9,
        max_output_tokens: int = 1024,
        response_mime_type: Optional[str] = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> Iterator[Any]:
        return cls._default_provider.generate_content_stream(
            api_key=api_key,
            model_name=model_name,
            contents=contents,
            system_instruction=system_instruction,
            temperature=temperature,
            top_p=top_p,
            max_output_tokens=max_output_tokens,
            response_mime_type=response_mime_type,
            timeout=timeout,
        )

    @classmethod
    def list_models(cls, api_key: str) -> list[Any]:
        return cls._default_provider.list_models(api_key)

    @classmethod
    def verify_api_key(
        cls,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
    ) -> tuple[bool, Optional[str], Optional[str]]:
        """
        Kiểm tra tính hợp lệ của API Key (Test-on-Save / Verify):
        - Mặc định ping trực tiếp `gemini-3.5-flash-lite` (đúng model Chat Socratic chính).
        - Trả (True, None, None) nếu key hợp lệ và dùng được.
        - Trả (False, "ERR_BYOK_INVALID", msg) nếu 401/403 (key sai, thu hồi, chưa bật API).
        - Trả (False, "ERR_BYOK_QUOTA_EXCEEDED", msg) nếu 429 RESOURCE_EXHAUSTED.
        - Nếu gặp 404 model-not-found hoặc model không hỗ trợ TEXT, lần lượt thử các text-chat
          model chuẩn (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, ...) rồi fallback sang
          `list_models` (đã lọc bỏ model TTS/Image/Audio/Embedding).
        """
        cleaned = (api_key or "").strip()
        if not cleaned:
            return False, "ERR_BYOK_INVALID", "API Key không được để trống."

        preferred = (model_name or "").strip() or "gemini-3.5-flash-lite"
        candidates: list[str] = []
        for m in (preferred, *_VERIFY_CURATED_TEXT_MODELS):
            norm_m = GoogleNativeProvider._normalize_model_name(m)
            if norm_m and norm_m not in candidates:
                candidates.append(norm_m)

        last_non_fatal_err: Optional[Exception] = None
        for idx, candidate in enumerate(candidates):
            try:
                cls.generate_content(
                    api_key=cleaned,
                    model_name=candidate,
                    contents="Ping",
                    temperature=0.0,
                    max_output_tokens=2,
                    timeout=15.0,
                )
                return True, None, None
            except Exception as err:
                if is_auth_error(err):
                    return False, "ERR_BYOK_INVALID", sanitize_error_message(
                        f"API Key không hợp lệ hoặc đã bị thu hồi: {err}"
                    )
                if is_quota_error(err):
                    return False, "ERR_BYOK_QUOTA_EXCEEDED", sanitize_error_message(
                        f"API Key đã hết lượt miễn phí (429): {err}"
                    )
                if is_model_not_found_error(err) or _is_unsupported_text_modality_error(err):
                    last_non_fatal_err = err
                    # Chỉ thử tối đa 3 curated candidates (primary + 2 fallback chính) rồi chuyển list_models
                    if idx < 2:
                        continue
                    break
                return False, "ERR_BYOK_VERIFY_FAILED", sanitize_error_message(
                    f"Không thể xác minh API Key: {err}"
                )

        # Fallback cuối cùng: dò `list_models()` và CHỈ lấy model chat văn bản (loại bỏ -tts, -image, ...)
        try:
            available = cls.list_models(cleaned)
            if available:
                text_candidates: list[str] = []
                for m in available:
                    m_name = getattr(m, "name", "") or ""
                    if _is_text_chat_gemini_model(m_name):
                        norm_m = GoogleNativeProvider._normalize_model_name(m_name)
                        if norm_m not in candidates and norm_m not in text_candidates:
                            text_candidates.append(norm_m)

                # Ưu tiên flash-lite / flash trước
                text_candidates.sort(
                    key=lambda n: (
                        0 if "3.5-flash-lite" in n.lower() else (1 if "flash-lite" in n.lower() else (2 if "flash" in n.lower() else 3))
                    )
                )

                for fb_model in text_candidates[:3]:
                    try:
                        cls.generate_content(
                            api_key=cleaned,
                            model_name=fb_model,
                            contents="Ping",
                            temperature=0.0,
                            max_output_tokens=2,
                            timeout=15.0,
                        )
                        return True, None, None
                    except Exception as fb_err:
                        if is_auth_error(fb_err):
                            return False, "ERR_BYOK_INVALID", sanitize_error_message(f"API Key không hợp lệ: {fb_err}")
                        if is_quota_error(fb_err):
                            return False, "ERR_BYOK_QUOTA_EXCEEDED", sanitize_error_message(
                                f"API Key đã hết lượt miễn phí (429): {fb_err}"
                            )
                        if is_model_not_found_error(fb_err) or _is_unsupported_text_modality_error(fb_err):
                            last_non_fatal_err = fb_err
                            continue
                        return False, "ERR_BYOK_VERIFY_FAILED", sanitize_error_message(str(fb_err))

                # List models thành công (key sống) nhưng không có candidate text nào ping được -> key vẫn hợp lệ
                if not text_candidates:
                    return True, None, None
        except Exception as list_err:
            if is_auth_error(list_err):
                return False, "ERR_BYOK_INVALID", sanitize_error_message(f"API Key không hợp lệ: {list_err}")
            if is_quota_error(list_err):
                return False, "ERR_BYOK_QUOTA_EXCEEDED", sanitize_error_message(f"API Key đã hết lượt miễn phí (429): {list_err}")
            return False, "ERR_BYOK_VERIFY_FAILED", sanitize_error_message(f"Không thể xác minh API Key: {list_err}")

        return False, "ERR_BYOK_VERIFY_FAILED", sanitize_error_message(
            f"Không thể xác minh API Key: {last_non_fatal_err or 'Không tìm thấy model phù hợp'}"
        )

    @classmethod
    def check_model_health(
        cls,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
    ) -> dict[str, Any]:
        """Kiểm tra tình trạng kết nối và độ trễ của model Gemini cho endpoint `/admin/settings/health`."""
        cleaned = (api_key or "").strip()
        if not cleaned:
            return {
                "ok": False,
                "status": "DOWN",
                "latency_ms": 0,
                "detail": "Chưa cấu hình GEMINI_API_KEY",
                "model": model_name,
            }

        t0 = time.perf_counter()
        try:
            client = cls.get_client(cleaned)
            norm = GoogleNativeProvider._normalize_model_name(model_name)
            try:
                client.models.get(model=norm)
            except Exception as get_err:
                if is_model_not_found_error(get_err):
                    models = cls.list_models(cleaned)
                    if not models:
                        raise get_err
                else:
                    raise get_err

            latency_ms = max(int((time.perf_counter() - t0) * 1000), 1)
            return {
                "ok": True,
                "status": "ONLINE",
                "latency_ms": latency_ms,
                "detail": "Google Gemini API Gateway sẵn sàng phục vụ",
                "model": norm,
            }
        except Exception as err:
            latency_ms = max(int((time.perf_counter() - t0) * 1000), 1)
            return {
                "ok": False,
                "status": "DEGRADED",
                "latency_ms": latency_ms,
                "detail": sanitize_error_message(f"Cảnh báo Gemini API: {err}"),
                "model": model_name,
            }
