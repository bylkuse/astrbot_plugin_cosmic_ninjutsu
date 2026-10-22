import asyncio
import hashlib
import time
import urllib.parse
from pathlib import Path
from typing import Any

import aiohttp
from astrbot.api import logger

from ..utils import ImageUtils


class ResourceService:
    def __init__(self, data_dir: Path, session: aiohttp.ClientSession):
        self.cache_dir = data_dir / "cache"
        self.session = session
        self._ensure_cache_dir()

    def _ensure_cache_dir(self):
        if not self.cache_dir.exists():
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _get_smart_headers(self, url: str) -> dict:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        try:
            parsed = urllib.parse.urlparse(url)
            if parsed.netloc:
                headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}"

            netloc = parsed.netloc or ""
            if "qpic.cn" in netloc or "qlogo.cn" in netloc:
                headers["Referer"] = "https://qun.qq.com"
            if "nt.qq.com" in netloc:
                headers["Referer"] = "https://qun.qq.com"
                headers["Origin"] = "https://qun.qq.com"
        except Exception:
            pass
        return headers

    async def get_images_from_adapter(
        self, adapter: Any, max_count: int = 5, proxy: str | None = None
    ) -> list[bytes]:

        try:
            if hasattr(adapter, "get_image_sources_async"):
                raw_sources = await asyncio.wait_for(
                    adapter.get_image_sources_async(),
                    timeout=12,
                )
            else:
                raw_sources = adapter.get_image_sources()
        except TimeoutError:
            logger.warning("[ResourceService] 获取消息图片来源超时")
            raw_sources = []
        except Exception as e:
            logger.warning(f"[ResourceService] 获取消息图片来源失败: {e}")
            raw_sources = []

        tasks = []

        for src in raw_sources:
            if isinstance(src, str):
                tasks.append(self.load_and_process(src, adapter, proxy))

        if not tasks:
            has_reply = False
            try:
                checker = getattr(adapter, "has_reply_component", None)
                has_reply = bool(checker()) if callable(checker) else False
            except Exception:
                has_reply = False

            # 引用消息场景下，如果引用图没有解析出来，不要再回退到发送者头像。
            # 否则「引用图片 + 预设」会看起来成功，但实际处理的是头像。
            if not has_reply:
                avatar_url = adapter.get_sender_avatar_url()
                if avatar_url:
                    tasks.append(self.load_and_process(avatar_url, adapter, proxy, max_size=1024))

        if not tasks:
            return []

        # 并发
        results = await asyncio.gather(*tasks, return_exceptions=True)

        valid_images = []
        seen_hashes = set()
        for res in results:
            if isinstance(res, Exception):
                continue
            if res:
                img_hash = hashlib.sha256(res).hexdigest()
                if img_hash in seen_hashes:
                    continue
                seen_hashes.add(img_hash)
                valid_images.append(res)
            if len(valid_images) >= max_count:
                break
        return valid_images

    async def load_and_process(
        self,
        source: str,
        adapter: Any | None = None,
        proxy: str | None = None,
        max_size: int = 2048,
        _resolve_depth: int = 0,
    ) -> bytes | None:

        raw_bytes = None
        source = source.strip()

        # Base64
        if source.startswith(("base64://", "data:image")):
            raw_bytes = ImageUtils.decode_base64(source)

        # URL
        elif source.startswith(("http://", "https://")):
            raw_bytes = await self._download_with_cache(source, proxy)
            if not raw_bytes and adapter:
                resolved = await self._resolve_onebot_source(adapter, source)
                if resolved and resolved != source and _resolve_depth < 2:
                    return await self.load_and_process(
                        resolved, adapter, proxy, max_size, _resolve_depth + 1
                    )
                raw_bytes = await adapter.fetch_onebot_image(source)

        # file:// URI
        elif source.startswith("file://"):
            file_path = source[7:]
            if file_path.startswith("/") and len(file_path) > 3 and file_path[2] == ":":
                file_path = file_path[1:]
            if await asyncio.to_thread(Path(file_path).is_file):
                raw_bytes = await asyncio.to_thread(Path(file_path).read_bytes)

        # 本地文件
        elif await asyncio.to_thread(Path(source).is_file):
            raw_bytes = await asyncio.to_thread(Path(source).read_bytes)

        # 字符串
        elif adapter:
            resolved = await self._resolve_onebot_source(adapter, source)
            if resolved and resolved != source and _resolve_depth < 2:
                return await self.load_and_process(
                    resolved, adapter, proxy, max_size, _resolve_depth + 1
                )
            raw_bytes = await adapter.fetch_onebot_image(source)

        if not raw_bytes:
            return None

        return await asyncio.to_thread(
            ImageUtils.standardize_image, raw_bytes, max_size=max_size, ensure_white_bg=True
        )

    @staticmethod
    async def _resolve_onebot_source(adapter: Any, source: str) -> str | None:
        resolver = getattr(adapter, "resolve_onebot_image_source", None)
        if not callable(resolver):
            return None
        try:
            resolved = await resolver(source)
        except Exception as e:
            logger.debug(f"[ResourceService] OneBot 图片引用解析失败 {source[:30]}... : {e}")
            return None
        if isinstance(resolved, str) and resolved.strip():
            return resolved.strip()
        return None

    async def _download_with_cache(self, url: str, proxy: str | None) -> bytes | None:
        cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        cache_file = self.cache_dir / cache_key

        # 命中缓存
        if cache_file.exists() and cache_file.stat().st_size > 0:
            try:
                return await asyncio.to_thread(cache_file.read_bytes)
            except Exception:
                pass

        target_urls = [url]
        if url.startswith("http://"):
            target_urls.append(url.replace("http://", "https://", 1))

        headers = self._get_smart_headers(url)

        for try_url in target_urls:
            try:
                async with self.session.get(
                    try_url, headers=headers, proxy=proxy, timeout=20
                ) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        try:
                            await asyncio.to_thread(cache_file.write_bytes, data)
                        except Exception as e:
                            logger.warning(f"[ResourceService] 写入缓存失败: {e}")
                        return data
            except Exception as e:
                logger.debug(f"[ResourceService] 下载尝试失败 {try_url[:30]}... : {e}")
                continue

        return None

    async def clean_old_cache(self, retention_seconds: int = 86400):
        if not self.cache_dir.exists():
            return

        def _clean():
            now = time.time()
            count = 0
            for f in self.cache_dir.iterdir():
                if f.is_file():
                    try:
                        if now - f.stat().st_mtime > retention_seconds:
                            f.unlink()
                            count += 1
                    except Exception:
                        pass
            if count > 0:
                logger.info(f"[ResourceService] 已清理 {count} 个过期缓存文件")

        await asyncio.to_thread(_clean)
