"""OpenAI-compatible Chat Completions and Images transports.

Images is an explicit provider type. Legacy URLs ending in /images/* keep
working, while endpoint-specific extensions belong in extra_body.
"""

import base64
import json
import math
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from ..domain import APIErrorType, ApiRequest, GenResult, PluginError
from ..utils import Err, ImageUtils, Ok, Result
from .base import BaseProvider


class OpenAIProvider(BaseProvider):
    IMAGES_API = False

    async def generate(self, request: ApiRequest) -> Result[GenResult, PluginError]:
        try:
            if self.IMAGES_API or self._is_images_api_endpoint(request.preset.api_base):
                return await self._generate_images(request)
            payload = self._build_chat_payload(request)
            content = await self._request(
                request,
                self._resolve_endpoint(request.preset.api_base, "chat"),
                payload,
                stream=payload["stream"],
            )
            return await self._process_response(content, request)
        except Exception as error:
            converted, _ = self.convert_exception(error)
            return Err(converted)

    async def _generate_images(self, request: ApiRequest) -> Result[GenResult, PluginError]:
        if request.preset.stream:
            raise ValueError("Images 接口暂不支持流式响应，请关闭该预设的 stream")
        payload = self._build_images_generations_payload(request)
        if request.image_bytes_list:
            model = request.preset.model.lower()
            if model == "dall-e-3":
                raise ValueError("DALL-E 3 不支持图片编辑")
            if model == "dall-e-2" and len(request.image_bytes_list) > 1:
                raise ValueError("DALL-E 2 编辑只支持一张参考图")
            hostname = urlsplit(request.preset.api_base).hostname or ""
            if model.startswith("grok-imagine") and hostname == "api.x.ai":
                if len(request.image_bytes_list) != 1:
                    raise ValueError("xAI 原生单图编辑只接受一张参考图；多图编辑需要独立接口配置")
                image = request.image_bytes_list[0]
                encoded = base64.b64encode(image).decode("ascii")
                payload["image"] = {
                    "url": f"data:{ImageUtils.get_mime_type(image)};base64,{encoded}",
                    "type": "image_url",
                }
                content = await self._request(
                    request,
                    self._resolve_endpoint(request.preset.api_base, "images_edits"),
                    payload,
                )
                return await self._process_response(content, request)
            if "seedream" in model and (
                hostname == "volces.com" or hostname.endswith(".volces.com")
            ):
                payload["image"] = [
                    f"data:{ImageUtils.get_mime_type(image)};base64,{base64.b64encode(image).decode('ascii')}"
                    for image in request.image_bytes_list
                ]
                content = await self._request(
                    request,
                    self._resolve_endpoint(request.preset.api_base, "images_generations"),
                    payload,
                )
                return await self._process_response(content, request)
            form = aiohttp.FormData()
            for key, value in payload.items():
                if isinstance(value, bool):
                    value = str(value).lower()
                elif isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False)
                else:
                    value = str(value)
                form.add_field(key, value)
            # GPT Image accepts an array; older gateways and DALL-E use image.
            field = "image[]" if len(request.image_bytes_list) > 1 else "image"
            for index, image in enumerate(request.image_bytes_list):
                mime = ImageUtils.get_mime_type(image)
                form.add_field(
                    field, image, filename=f"image_{index}.{mime.split('/')[-1]}", content_type=mime
                )
            content = await self._request(
                request,
                self._resolve_endpoint(request.preset.api_base, "images_edits"),
                form,
            )
        else:
            content = await self._request(
                request,
                self._resolve_endpoint(request.preset.api_base, "images_generations"),
                payload,
            )
        return await self._process_response(content, request)

    async def _request(
        self,
        request: ApiRequest,
        url: str,
        payload: dict[str, Any] | aiohttp.FormData,
        *,
        stream: bool = False,
    ) -> Any:
        kwargs = self._get_request_kwargs(request, stream)
        if isinstance(payload, aiohttp.FormData):
            kwargs["data"] = payload
        else:
            kwargs["json"] = payload
        async with self.session.post(url, headers=self._headers(request), **kwargs) as response:
            if not 200 <= response.status < 300:
                raise self._http_error(response.status, await response.text())
            if stream:
                return await self._parse_sse_response(response)
            return await response.json()

    async def _process_response(
        self, content: Any, request: ApiRequest
    ) -> Result[GenResult, PluginError]:
        references = self._extract_images(content)
        if not references:
            # Do not log response bodies: they can contain full inline images.
            return Err(
                PluginError(APIErrorType.TRANSIENT_ERROR, "接口返回成功，但未返回可识别的图片")
            )
        images = [
            await self._download_or_decode(reference, request.proxy_url, request.gen_config.timeout)
            for reference in references
        ]
        return Ok(GenResult(images=images, model_name=request.preset.model))

    async def _parse_sse_response(self, response: aiohttp.ClientResponse) -> dict[str, Any]:
        text: list[str] = []
        images: list[Any] = []
        async for line in self._iter_sse_lines(response):
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == b"[DONE]":
                continue
            try:
                chunk = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue
            if "error" in chunk:
                raise self._http_error(400, json.dumps(chunk))
            for choice in chunk.get("choices", []):
                delta = choice.get("delta") or choice.get("message") or {}
                content = delta.get("content")
                if isinstance(content, str):
                    text.append(content)
                elif isinstance(content, list):
                    images.extend(content)
                images.extend(delta.get("images") or [])
        return {"choices": [{"message": {"content": "".join(text), "images": images}}]}

    def _build_chat_payload(self, request: ApiRequest) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "text", "text": request.gen_config.prompt}]
        for image in request.image_bytes_list:
            encoded = base64.b64encode(image).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{ImageUtils.get_mime_type(image)};base64,{encoded}"
                    },
                }
            )
        payload = {
            "model": request.preset.model,
            "messages": [{"role": "user", "content": content}],
            "stream": bool(request.preset.stream),
        }
        # Gemini/OpenRouter multimodal Chat is separate from OpenAI Images.
        model = request.preset.model.lower()
        if any(family in model for family in ("gemini", "banana")):
            payload["modalities"] = ["image", "text"]
            image_config = {}
            if request.gen_config.aspect_ratio != "default":
                image_config["aspectRatio"] = request.gen_config.aspect_ratio
            if request.gen_config.image_size != "1K":
                image_config["imageSize"] = request.gen_config.image_size
            if image_config:
                payload["generationConfig"] = {"imageConfig": image_config}
        return self._merge_dict(payload, self._extra_body(request))

    def _build_images_generations_payload(self, request: ApiRequest) -> dict[str, Any]:
        model = request.preset.model.lower()
        payload = {"model": request.preset.model, "prompt": request.gen_config.prompt, "n": 1}
        if "dall-e" in model:
            payload["response_format"] = "b64_json"
        size = request.gen_config.image_size
        ratio = request.gen_config.aspect_ratio
        if model.startswith("grok-imagine"):
            if ratio != "default":
                payload["aspect_ratio"] = ratio
            if size.upper() != "1K":
                payload["resolution"] = size.lower()
        elif size.upper() != "1K" or ratio != "default":
            payload["size"] = self._map_images_api_size(size, model, ratio)
        hostname = urlsplit(request.preset.api_base).hostname or ""
        native_seedream = "seedream" in model and (
            hostname == "volces.com" or hostname.endswith(".volces.com")
        )
        if native_seedream:
            payload.pop("n", None)
            payload.setdefault("size", "2K")
            payload["sequential_image_generation"] = "disabled"
        # GPT Image always returns base64 and does not accept response_format.
        # Unknown gateway-specific parameters are opt-in through extra_body.
        self._merge_dict(payload, self._extra_body(request))
        if native_seedream and "n" in payload:
            if payload.pop("n") != 1:
                raise ValueError(
                    "Seedream 原生请使用 sequential_image_generation_options.max_images 控制组图数量"
                )
        count = payload.get("n", 1)
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 10:
            raise ValueError("图片数量 n 必须是 1 到 10 的整数")
        if "dall-e-3" in model and count != 1:
            raise ValueError("DALL-E 3 只支持 n=1")
        return payload

    @staticmethod
    def _is_images_api_endpoint(api_base: str | None) -> bool:
        path = urlsplit(api_base or "").path.lower().rstrip("/")
        return "/images/" in path or path.endswith("/images")

    @staticmethod
    def _resolve_endpoint(base_url: str, endpoint_type: str = "chat") -> str:
        parts = urlsplit((base_url or "https://api.openai.com/v1").strip().rstrip("/"))
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("API 地址必须是完整的 HTTP/HTTPS URL")
        path = re.sub(
            r"/(?:chat/completions|images/(?:generations|edits|variations)|images|models)$",
            "",
            parts.path,
            flags=re.I,
        )
        # Preserve custom API versions such as /api/v3 (Seedream).
        if not re.search(r"/v\d+(?:beta\d*)?$", path, re.I):
            path += "/v1"
        suffix = {
            "chat": "chat/completions",
            "images_generations": "images/generations",
            "images_edits": "images/edits",
            "models": "models",
        }[endpoint_type]
        return urlunsplit((parts.scheme, parts.netloc, f"{path}/{suffix}", parts.query, ""))

    @staticmethod
    def _map_images_api_size(size: str, model: str = "", ratio: str = "default") -> str:
        value = size.lower().replace(" ", "")
        if value == "auto":
            return value
        if re.fullmatch(r"\d+x\d+", value):
            return value
        pixels = {"1k": 1024, "2k": 2048, "4k": 4096}.get(value)
        if pixels is None:
            if not value.isdigit() or int(value) <= 0:
                raise ValueError("图片尺寸需为 auto、1K/2K/4K 或 1024x1536 等像素尺寸")
            pixels = int(value)
        width = height = pixels
        if ratio != "default":
            try:
                left, right = map(int, ratio.split(":"))
                if left <= 0 or right <= 0:
                    raise ValueError
            except (ValueError, AttributeError) as error:
                raise ValueError("宽高比需为 16:9 等正整数比例") from error
            if model.startswith("gpt-image") and not model.startswith("gpt-image-2"):
                return "1536x1024" if left > right else "1024x1536" if left < right else "1024x1024"
            if model == "dall-e-3":
                return "1792x1024" if left > right else "1024x1792" if left < right else "1024x1024"
            if model.startswith("gpt-image-2"):
                long_edge = max(1536, pixels) if left != right else pixels
                if left >= right:
                    width, height = long_edge, max(16, round(long_edge * right / left / 16) * 16)
                else:
                    width, height = max(16, round(long_edge * left / right / 16) * 16), long_edge
                factor = min(
                    1.0, 3840 / max(width, height), math.sqrt(8_294_400 / (width * height))
                )
                width, height = int(width * factor / 16) * 16, int(height * factor / 16) * 16
                return f"{width}x{height}"
            scale = math.sqrt(left / right)
            width, height = (
                max(64, round(pixels * scale / 64) * 64),
                max(64, round(pixels / scale / 64) * 64),
            )
        if model.startswith("gpt-image-2"):
            # Current GPT Image 2.x accepts custom dimensions up to 8.2944 MP,
            # with 16px alignment and a 3840px edge cap.
            factor = min(1.0, 3840 / max(width, height), math.sqrt(8_294_400 / (width * height)))
            width = max(16, int(width * factor / 16) * 16)
            height = max(16, int(height * factor / 16) * 16)
        return f"{width}x{height}"

    def _extract_images(self, content: Any) -> list[str]:
        references: list[str] = []

        def append(value: Any, *, base64_value: bool = False) -> None:
            if not isinstance(value, str) or not value:
                return
            if base64_value and not value.startswith(("data:", "http://", "https://")):
                value = f"data:image/png;base64,{value}"
            if value.startswith(("data:image/", "http://", "https://")):
                references.append(value)

        def visit(value: Any) -> None:
            if isinstance(value, list):
                for item in value:
                    visit(item)
            elif isinstance(value, dict):
                for key in ("b64_json", "base64"):
                    if value.get(key):
                        append(value[key], base64_value=True)
                        return
                for key in ("url", "image_url", "imageUrl", "image", "output"):
                    if value.get(key):
                        if isinstance(value[key], str):
                            append(value[key], base64_value=(key == "image"))
                        else:
                            visit(value[key])
                        return
                if "data" in value:
                    visit(value["data"])
                for choice in value.get("choices", []):
                    visit(choice.get("message") or choice.get("delta") or {})
                if "images" in value:
                    visit(value["images"])
                if "content" in value:
                    visit(value["content"])
                if value.get("type") == "text":
                    visit(value.get("text", ""))
            elif isinstance(value, str):
                if value.startswith("data:image/"):
                    append(value.strip())
                    return
                matches = re.findall(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=_-]+", value)
                if matches:
                    references.extend(matches)
                    return
                markdown = re.findall(r"!\[[^\]]*\]\((https?://[^\s)]+)\)", value)
                if markdown:
                    references.extend(markdown)
                    return
                for url in re.findall(r"https?://[^\s<>\"'()\[\]]+", value):
                    append(url)

        visit(content)
        return list(dict.fromkeys(references))

    async def get_models(self, request: ApiRequest) -> list[str]:
        url = self._resolve_endpoint(request.preset.api_base, "models")
        async with self.session.get(
            url, headers=self._headers(request), **self._get_request_kwargs(request)
        ) as response:
            if response.status != 200:
                raise self._http_error(response.status, await response.text())
            payload = await response.json()
        # A fixed keyword filter silently hid z-image, imagen, NovelAI and Seedream.
        return sorted(
            {
                item["id"]
                for item in payload.get("data", [])
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            }
        )


class OpenAIImagesProvider(OpenAIProvider):
    IMAGES_API = True
