import asyncio
import hashlib
import random
import time

import aiohttp
from astrbot.api import logger

from ..domain import (
    APIErrorType,
    ApiRequest,
    ApiType,
    ConnectionPreset,
    GenerationConfig,
    GenResult,
    PluginError,
)
from ..utils import Err, Result
from .base import BaseProvider
from .google import GoogleProvider
from .openai import OpenAIImagesProvider, OpenAIProvider


class ProviderManager:
    ERROR_CONFIG = {
        APIErrorType.AUTH_FAILED: ("🔒️", 3600 * 24),
        APIErrorType.QUOTA_EXHAUSTED: ("💰️", 3600 * 5),
        APIErrorType.RATE_LIMIT: ("🛡️", 300),
        APIErrorType.SERVER_ERROR: ("⌛", 60),
        APIErrorType.TRANSIENT_ERROR: ("🔄", 0),  # 瞬态错误，不冷却Key，仅重试
        APIErrorType.UNKNOWN: ("❌", 0),
    }

    def __init__(self):
        self._session: aiohttp.ClientSession | None = None
        self._session_lock = asyncio.Lock()
        self._providers: dict[str, BaseProvider] = {}
        self._cooldown_keys: dict[str, float] = {}
        self._key_status_cache: dict[str, str] = {}
        self._key_lock = asyncio.Lock()
        self._key_cursors: dict[tuple[str, str], int] = {}

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            async with self._session_lock:
                if self._session is None or self._session.closed:
                    connector = aiohttp.TCPConnector(limit=100, ttl_dns_cache=300)
                    self._session = aiohttp.ClientSession(connector=connector)
        return self._session

    async def _get_provider_instance(self, api_type: ApiType) -> BaseProvider:
        s_type = api_type.value
        session = await self.get_session()

        if s_type in self._providers:
            provider = self._providers[s_type]
            if not provider.session.closed:
                return provider

        if s_type == ApiType.OPENAI:
            instance = OpenAIProvider(session)
        elif s_type == ApiType.OPENAI_IMAGES:
            instance = OpenAIImagesProvider(session)
        elif s_type == ApiType.GOOGLE:
            instance = GoogleProvider(session)
        else:
            raise ValueError(f"不支持的 API 类型: {s_type}")

        self._providers[s_type] = instance
        return instance

    async def get_models(self, request: ApiRequest) -> list[str]:
        if not request.api_key and request.preset.api_keys:
            request.api_key = await self._get_valid_key(request.preset)

        provider = await self._get_provider_instance(request.preset.api_type)

        return await provider.get_models(request)

    @staticmethod
    def _key_id(key: str, preset: ConnectionPreset) -> str:
        scope = f"{preset.api_type.value}:{preset.api_base.rstrip('/')}:{key}"
        return hashlib.sha256(scope.encode()).hexdigest()

    async def _get_valid_key(self, preset: ConnectionPreset) -> str:
        all_keys = list(dict.fromkeys(preset.api_keys))
        if not all_keys:
            raise PluginError(APIErrorType.INVALID_ARGUMENT, "未配置 API Key")
        async with self._key_lock:
            now = time.monotonic()
            for identifier in [key for key, expiry in self._cooldown_keys.items() if expiry <= now]:
                self._cooldown_keys.pop(identifier, None)
                self._key_status_cache.pop(identifier, None)
            scope = (preset.api_type.value, preset.api_base.rstrip("/"))
            cursor = self._key_cursors.get(scope, 0) % len(all_keys)
            for offset in range(len(all_keys)):
                index = (cursor + offset) % len(all_keys)
                key = all_keys[index]
                if self._key_id(key, preset) not in self._cooldown_keys:
                    self._key_cursors[scope] = (index + 1) % len(all_keys)
                    return key
            minimum = min(self._cooldown_keys[self._key_id(key, preset)] - now for key in all_keys)
            raise PluginError(
                APIErrorType.QUOTA_EXHAUSTED,
                f"所有 Key 均在冷却中，请等待约 {max(1, int(minimum))} 秒。",
            )

    def _infer_error_type(self, e: Exception) -> APIErrorType:
        if isinstance(e, PluginError):
            return e.error_type

        if isinstance(e, TimeoutError):
            return APIErrorType.SERVER_ERROR

        msg = str(e).lower()
        if "401" in msg or "403" in msg or "invalid api key" in msg or "unauthenticated" in msg:
            return APIErrorType.AUTH_FAILED
        if "429" in msg or "quota" in msg or "billing" in msg or "402" in msg:
            if "quota" in msg or "billing" in msg or "402" in msg:
                return APIErrorType.QUOTA_EXHAUSTED
            return APIErrorType.RATE_LIMIT
        if "400" in msg or "422" in msg or "invalid_argument" in msg:
            return APIErrorType.INVALID_ARGUMENT
        if "404" in msg or "model_not_found" in msg:
            return APIErrorType.NOT_FOUND
        if "connect" in msg or "timeout" in msg:
            return APIErrorType.SERVER_ERROR

        return APIErrorType.UNKNOWN

    def _mark_key_cooldown(self, key: str, error_type: APIErrorType, preset: ConnectionPreset):
        icon, duration = self.ERROR_CONFIG.get(error_type, ("❌", 0))
        if duration > 0:
            identifier = self._key_id(key, preset)
            self._cooldown_keys[identifier] = time.monotonic() + duration
            self._key_status_cache[identifier] = icon
            logger.warning(
                f"[ProviderManager] {preset.name} 的 API Key 冷却 {duration}s ({error_type.name})"
            )

    def _mark_key_success(self, key: str, preset: ConnectionPreset):
        identifier = self._key_id(key, preset)
        self._key_status_cache.pop(identifier, None)
        self._cooldown_keys.pop(identifier, None)

    def get_cached_key_status(self, key: str, preset: ConnectionPreset | None = None) -> str | None:
        if preset is None:
            return None
        identifier = self._key_id(key, preset)
        if self._cooldown_keys.get(identifier, 0) <= time.monotonic():
            self._cooldown_keys.pop(identifier, None)
            self._key_status_cache.pop(identifier, None)
            return None
        return self._key_status_cache.get(identifier)

    async def test_key_availability(
        self, preset: ConnectionPreset, key: str, proxy_url: str | None = None
    ) -> str:
        if cached_icon := self.get_cached_key_status(key, preset):
            return f"{cached_icon} (冷却中)"

        try:
            dummy_req = ApiRequest(
                api_key=key,
                preset=preset,
                gen_config=GenerationConfig(prompt="test"),
                debug_mode=False,
                proxy_url=proxy_url,
            )

            provider = await self._get_provider_instance(preset.api_type)
            models = await asyncio.wait_for(provider.get_models(dummy_req), timeout=10)

            if models:
                self._mark_key_success(key, preset)
                return "✅"
            else:
                return "✅ (无模型)"

        except Exception as e:
            if isinstance(e, TimeoutError):
                self._mark_key_cooldown(key, APIErrorType.SERVER_ERROR, preset)
                return "⌛ (超时)"

            error_type = self._infer_error_type(e)

            if error_type != APIErrorType.UNKNOWN:
                self._mark_key_cooldown(key, error_type, preset)
                icon, _ = self.ERROR_CONFIG.get(error_type, ("❌", 0))
                return icon

            return "❌ (错误)"

    async def get_request_cost(self, request: ApiRequest) -> int:
        """Validate and price the same effective payload that generation sends."""
        provider = await self._get_provider_instance(request.preset.api_type)
        try:
            if isinstance(provider, GoogleProvider):
                if request.preset.model.replace("models/", "").lower().startswith("imagen"):
                    raise ValueError(
                        "Google 类型仅支持 Gemini；Imagen 请配置 openai_images 兼容网关"
                    )
                payload = await provider._build_payload(request, request.preset.model)
            elif isinstance(provider, OpenAIProvider):
                if provider.IMAGES_API or provider._is_images_api_endpoint(request.preset.api_base):
                    payload = provider._build_images_generations_payload(request)
                else:
                    payload = provider._build_chat_payload(request)
            else:
                raise ValueError("无法计算该供应商的请求额度")
            # Legacy --r remains a billing hint when the upstream defaults omit it.
            hinted_scale = (
                4
                if request.gen_config.image_size.upper() == "4K"
                else 2
                if request.gen_config.image_size.upper() == "2K"
                else 1
            )
            return provider.estimate_cost(payload, minimum_scale=hinted_scale)
        except (ValueError, TypeError) as error:
            raise PluginError(APIErrorType.INVALID_ARGUMENT, str(error)) from error

    async def generate(self, request: ApiRequest) -> Result[GenResult, PluginError]:
        if request.debug_mode:
            debug_data = {
                "api_type": request.preset.api_type.value,
                "model": request.preset.model,
                "prompt": request.gen_config.prompt,
                "image_count": len(request.image_bytes_list),
                "upscale_instruction": request.gen_config.upscale_instruction,
                "preset_name": request.preset.name,
                "stream": request.preset.stream,
                "timeout": request.gen_config.timeout,
                "extra_body": request.preset.extra_config.get("extra_body", {}),
                "extra_params": request.gen_config.extra_params,
            }
            return Err(PluginError(APIErrorType.DEBUG_INFO, "调试模式阻断", raw_data=debug_data))

        max_retries = max(1, min(len(set(request.preset.api_keys)), 5))
        last_error: PluginError | None = None

        for attempt in range(max_retries):
            try:
                current_key = await self._get_valid_key(request.preset)
                request.api_key = current_key
            except Exception as e:
                if isinstance(e, PluginError):
                    return Err(e)
                return Err(PluginError(APIErrorType.UNKNOWN, str(e)))

            try:
                provider = await self._get_provider_instance(request.preset.api_type)
            except Exception as e:
                return Err(PluginError(APIErrorType.INVALID_ARGUMENT, f"Provider初始化失败: {e}"))

            try:
                result = await provider.generate(request)
                if result.is_ok():
                    self._mark_key_success(current_key, request.preset)
                    return result
                error = result.error
            except Exception as e:
                error, _ = provider.convert_exception(e)

            last_error = error
            is_retryable = (
                error.error_type not in BaseProvider.NON_RETRYABLE
                and error.error_type != APIErrorType.TRANSIENT_ERROR
                and error.status_code is not None
                and error.status_code != 408
            )

            self._mark_key_cooldown(current_key, error.error_type, request.preset)

            if not is_retryable:
                logger.warning(f"[ProviderManager] 遇到致命错误，停止重试: {error}")
                return Err(error)

            logger.warning(
                f"[ProviderManager] 生成失败 (尝试 {attempt + 1}/{max_retries}) "
                f"- Type: {error.error_type.name} - Msg: {error.message[:50]}"
            )

            # 指数退避
            if attempt + 1 >= max_retries:
                break
            if error.error_type in [APIErrorType.RATE_LIMIT, APIErrorType.SERVER_ERROR]:
                delay = min(1.5 * (2**attempt), 8.0)
                jitter = random.uniform(0, 1)
                await asyncio.sleep(delay + jitter)
            else:
                await asyncio.sleep(0.5)

        return Err(last_error or PluginError(APIErrorType.UNKNOWN, "所有重试均失败"))

    async def terminate(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._providers.clear()
            logger.info("[ProviderManager] Session 已关闭")
