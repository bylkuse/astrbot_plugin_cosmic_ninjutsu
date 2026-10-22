import base64
import json
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from copy import deepcopy
from typing import Any

import aiohttp

from ..domain import APIErrorType, ApiRequest, GenResult, PluginError
from ..utils import Result


class BaseProvider(ABC):
    """Shared transport, parameter expansion and error classification."""

    _PROTECTED_PARAMS = {
        "model",
        "prompt",
        "messages",
        "contents",
        "instances",
        "image",
        "images",
        "input",
        "stream",
        "api_key",
        "api_keys",
        "authorization",
        "headers",
        "api_base",
        "base_url",
        "url",
        "proxy",
        "proxy_url",
    }
    _ERROR_MAPPING = (
        (
            {401, 403},
            ("unauthenticated", "invalid api key", "access denied"),
            APIErrorType.AUTH_FAILED,
        ),
        ({402}, ("billing", "payment", "insufficient_quota"), APIErrorType.QUOTA_EXHAUSTED),
        ({404}, ("model_not_found", "not found"), APIErrorType.NOT_FOUND),
        ({429}, ("resource_exhausted", "too many requests", "rate limit"), APIErrorType.RATE_LIMIT),
        (
            set(),
            ("safety", "content filter", "prohibited", "content_policy_violation"),
            APIErrorType.SAFETY_BLOCK,
        ),
        (
            {400, 422},
            ("invalid_argument", "bad request", "unknown parameter", "unsupported parameter"),
            APIErrorType.INVALID_ARGUMENT,
        ),
        (
            set(range(500, 600)),
            ("internal error", "server error", "timeout", "connect", "ssl"),
            APIErrorType.SERVER_ERROR,
        ),
    )
    NON_RETRYABLE = {
        APIErrorType.INVALID_ARGUMENT,
        APIErrorType.SAFETY_BLOCK,
        APIErrorType.NOT_FOUND,
        APIErrorType.DEBUG_INFO,
    }

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    async def _iter_sse_lines(self, response: aiohttp.ClientResponse) -> AsyncIterator[bytes]:
        buffer = b""
        async for chunk in response.content.iter_any():
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                yield line.strip()
        if buffer:
            yield buffer.strip()

    @abstractmethod
    async def generate(self, request: ApiRequest) -> Result[GenResult, PluginError]:
        raise NotImplementedError

    @abstractmethod
    async def get_models(self, request: ApiRequest) -> list[str]:
        raise NotImplementedError

    def _get_request_kwargs(self, request: ApiRequest, stream: bool = False) -> dict[str, Any]:
        timeout = aiohttp.ClientTimeout(
            total=None if stream else request.gen_config.timeout,
            connect=20,
            sock_read=request.gen_config.timeout,
        )
        return {"proxy": request.proxy_url, "timeout": timeout}

    @staticmethod
    def _merge_dict(
        target: dict[str, Any], updates: dict[str, Any], *, remove_null: bool = True
    ) -> dict[str, Any]:
        for key, value in updates.items():
            if value is None and remove_null:
                target.pop(key, None)
            elif isinstance(value, dict):
                if not isinstance(target.get(key), dict):
                    target[key] = {}
                BaseProvider._merge_dict(target[key], value, remove_null=remove_null)
            else:
                target[key] = deepcopy(value)
        return target

    def _extra_body(self, request: ApiRequest) -> dict[str, Any]:
        """Preset parameters are expanded first; per-request parameters win."""
        config = request.preset.extra_config
        extra = config.get("extra_body", {})
        dynamic = getattr(request.gen_config, "extra_params", {})
        variables = {
            "prompt": request.gen_config.prompt,
            "negative_prompt": request.gen_config.negative_prompt,
            "steps": request.gen_config.steps,
            "image_size": request.gen_config.image_size,
            "aspect_ratio": request.gen_config.aspect_ratio,
        }

        def expand(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: expand(item) for key, item in value.items()}
            if isinstance(value, list):
                return [expand(item) for item in value]
            if not isinstance(value, str):
                return value
            match = re.fullmatch(r"\{\{\s*(\w+)\s*\}\}", value)
            if match and match[1] in variables:
                return variables[match[1]]
            return re.sub(
                r"\{\{\s*(\w+)\s*\}\}",
                lambda match: str(variables.get(match[1], match[0]) or ""),
                value,
            )

        result: dict[str, Any] = {}
        for values in (expand(extra), dynamic):
            if not isinstance(values, dict):
                raise ValueError("extra_body 和 --params 必须是 JSON 对象")
            forbidden = self._PROTECTED_PARAMS.intersection(key.lower() for key in values)
            if forbidden:
                raise ValueError(
                    f"扩展参数不能覆盖请求身份或输入字段: {', '.join(sorted(forbidden))}"
                )
            # Preserve null until the final merge so it can explicitly omit a default.
            for key, value in values.items():
                if isinstance(value, dict) and isinstance(result.get(key), dict):
                    result[key] = self._merge_dict(deepcopy(result[key]), value, remove_null=False)
                else:
                    result[key] = deepcopy(value)
        return result

    def estimate_cost(self, payload: dict[str, Any], *, minimum_scale: int = 1) -> int:
        """Account for the effective request, including configured extensions."""
        counts = [1]
        dimensions: list[int] = []
        scales = [minimum_scale]

        def resolution(value: Any) -> None:
            if value is None:
                return
            if not isinstance(value, str):
                raise ValueError("图片尺寸必须是字符串")
            normalized = value.lower().replace(" ", "")
            if normalized in {"auto", "default"}:
                return
            if normalized in {"1k", "1.5k", "2k", "3k", "4k"}:
                scales.append({"1k": 1, "1.5k": 2, "2k": 2, "3k": 4, "4k": 4}[normalized])
                return
            if re.fullmatch(r"\d+x\d+", normalized):
                for edge in normalized.split("x"):
                    dimension(int(edge))
                return
            if normalized.isdigit():
                dimension(int(normalized))
                return
            raise ValueError("图片尺寸需为 auto、1K/2K/4K 或 1024x1536 等像素尺寸")

        def dimension(value: Any) -> None:
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 16384:
                raise ValueError("图片宽高必须是 1 到 16384 的整数像素")
            dimensions.append(value)

        def visit(mapping: dict[str, Any]) -> None:
            for key, value in mapping.items():
                normalized = key.replace("_", "").lower()
                if normalized in {"n", "samplecount", "numimages", "numoutputs", "maximages"}:
                    maximum = (
                        4
                        if normalized == "samplecount"
                        else 15
                        if normalized == "maximages"
                        else 10
                    )
                    if (
                        not isinstance(value, int)
                        or isinstance(value, bool)
                        or not 1 <= value <= maximum
                    ):
                        raise ValueError(f"图片数量 {key} 必须是 1 到 {maximum} 的整数")
                    counts.append(value)
                elif normalized in {"size", "imagesize", "resolution"}:
                    resolution(value)
                elif normalized in {"width", "height"}:
                    dimension(value)
                elif isinstance(value, dict):
                    visit(value)

        visit(payload)
        if dimensions:
            edge = max(dimensions)
            scales.append(4 if edge > 2560 else 2 if edge > 1536 else 1)
        return max(counts) * max(scales)

    def _headers(self, request: ApiRequest, *, google: bool = False) -> dict[str, str]:
        extra = request.preset.extra_config.get("extra_headers", {})
        if not isinstance(extra, dict) or any(
            not isinstance(value, str) for value in extra.values()
        ):
            raise ValueError("extra_headers 必须是字符串值的 JSON 对象")
        protected = {
            "authorization",
            "x-goog-api-key",
            "content-type",
            "cookie",
            "host",
            "content-length",
        }
        if protected.intersection(key.lower() for key in extra):
            raise ValueError("extra_headers 不能覆盖认证头、Cookie、Host 或 Content-Type")
        headers = dict(extra)
        if google:
            headers["x-goog-api-key"] = request.api_key
        else:
            headers["Authorization"] = f"Bearer {request.api_key}"
        return headers

    def _http_error(self, status: int, body: str) -> PluginError:
        message = body[:1000]
        try:
            data = json.loads(body)
            detail = data.get("error", data) if isinstance(data, dict) else data
            if isinstance(detail, dict):
                code = detail.get("code") or detail.get("status")
                message = str(detail.get("message", detail))
                if code:
                    message = f"{code}: {message}"
            else:
                message = str(detail)
        except (ValueError, TypeError):
            pass
        error_type = APIErrorType.UNKNOWN
        lowered = message.lower()
        for codes, keywords, kind in self._ERROR_MAPPING:
            if status in codes or any(keyword in lowered for keyword in keywords):
                error_type = kind
                break
        return PluginError(error_type, f"HTTP {status}: {message[:1000]}", status)

    async def _download_or_decode(
        self, url_or_b64: str, proxy: str | None, request_timeout: int = 60
    ) -> bytes:
        if url_or_b64.startswith("data:"):
            if ";base64," not in url_or_b64:
                raise ValueError("图片 data URI 缺少 base64 编码")
            encoded = url_or_b64.split(";base64,", 1)[1]
            encoded = re.sub(r"\s+", "", encoded).replace("-", "+").replace("_", "/")
            return base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
        if not url_or_b64.startswith(("https://", "http://")):
            raise ValueError("图片地址必须是 HTTP URL 或 base64 data URI")
        async with self.session.get(
            url_or_b64,
            proxy=proxy,
            timeout=aiohttp.ClientTimeout(total=request_timeout),
        ) as response:
            if response.status != 200:
                # Generation already completed: retrying the whole job could bill twice.
                raise PluginError(
                    APIErrorType.TRANSIENT_ERROR, f"图片已生成，但下载失败 HTTP {response.status}"
                )
            try:
                return await response.read()
            except (TimeoutError, aiohttp.ClientError) as error:
                raise PluginError(
                    APIErrorType.TRANSIENT_ERROR, f"图片已生成，但下载中断: {error}"
                ) from error

    def convert_exception(self, error: Exception) -> tuple[PluginError, bool]:
        if isinstance(error, PluginError):
            return error, error.error_type not in self.NON_RETRYABLE
        if isinstance(error, TimeoutError):
            result = PluginError(APIErrorType.SERVER_ERROR, "请求超时", 408)
        elif isinstance(error, aiohttp.ClientError):
            result = PluginError(APIErrorType.SERVER_ERROR, f"网络连接错误: {error}")
        elif isinstance(error, (ValueError, TypeError)):
            result = PluginError(APIErrorType.INVALID_ARGUMENT, str(error))
        else:
            status = getattr(error, "status", None) or getattr(error, "status_code", None)
            result = self._http_error(status or 0, str(error))
        return result, result.error_type not in self.NON_RETRYABLE
