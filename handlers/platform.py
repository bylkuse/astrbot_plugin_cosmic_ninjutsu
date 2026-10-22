import asyncio
import base64
import json
import math
import pathlib
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.platform import At, Image, Node, Nodes, Plain, Reply


class PlatformAdapter:
    _recall_tasks: set[asyncio.Task] = set()

    def __init__(self, event: AstrMessageEvent):
        self.event = event
        self.bot = event.bot

    @property
    def message_str(self) -> str:
        return self.event.message_str

    @property
    def sender_id(self) -> str:
        return self.event.get_sender_id()

    @property
    def group_id(self) -> str:
        return self.event.get_group_id()

    async def send_text(self, text: str) -> int | str | None:
        is_long_text = len(text) > 200 or text.count("\n") > 5
        if is_long_text:
            sent_ids = await self.send_text_as_nodes([text])
            if sent_ids:
                return sent_ids[0]
            return None
        return await self.send_payload(self.event.plain_result(text))

    def get_sender_avatar_url(self) -> str | None:
        def _pick(data: Any) -> str | None:
            if not isinstance(data, dict):
                return None
            for key in ["avatar", "avatar_url", "user_avatar", "head_image", "url"]:
                url = data.get(key)
                if isinstance(url, str) and url.startswith(("http", "https")):
                    return url
            if isinstance(data.get("data"), dict):
                if res := _pick(data["data"]):
                    return res
            if isinstance(data.get("sender"), dict):
                if res := _pick(data["sender"]):
                    return res
            return None

        if hasattr(self.event, "message_obj"):
            sender = getattr(self.event.message_obj, "sender", None)
            if sender:
                sender_data = sender.__dict__ if hasattr(sender, "__dict__") else sender
                if url := _pick(sender_data):
                    return url

            raw = getattr(self.event.message_obj, "raw_message", None)
            if isinstance(raw, dict):
                if url := _pick(raw):
                    return url

        uid = self.sender_id
        if uid and uid.isdigit():
            return f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640"

        return None

    def get_image_sources(self) -> list[str]:
        sources = []
        if not hasattr(self.event.message_obj, "message"):
            return sources

        segments = list(self.event.message_obj.message)
        first_text_index = next(
            (
                i
                for i, seg in enumerate(segments)
                if isinstance(seg, Plain)
                and isinstance(getattr(seg, "text", None), str)
                and seg.text.strip()
            ),
            None,
        )
        has_reply_prefix = any(isinstance(seg, Reply) for seg in segments)

        def _is_quote_prefix_at(index: int | None) -> bool:
            """SnowLuma/AstrBot 引用消息会出现 Reply + At(被回复人) + Plain('/cmd')。

            这个 At 是引用展示前缀，不是用户显式要求使用头像。若把它当图片来源，
            引用图片生图就会优先拿到用户头像。
            """
            return (
                index is not None
                and has_reply_prefix
                and first_text_index is not None
                and index < first_text_index
            )

        def _extract_from_seg(seg, index: int | None = None):
            # 图片组件
            if isinstance(seg, Image):
                self._append_source(sources, getattr(seg, "url", None))
                self._append_source(sources, getattr(seg, "file", None))
                self._append_source(sources, getattr(seg, "path", None))

            # 回复
            elif isinstance(seg, Reply) and seg.chain:
                for sub_seg in seg.chain:
                    _extract_from_seg(sub_seg)

            # 头像
            elif isinstance(seg, At):
                if _is_quote_prefix_at(index):
                    return
                if str(seg.qq).isdigit():
                    sources.append(f"https://q1.qlogo.cn/g?b=qq&nk={seg.qq}&s=640")

            # 文本中的 @QQ (用于获取未在群内的用户头像)
            elif isinstance(seg, Plain):
                matches = re.findall(r"@(\d{5,11})", seg.text)
                for qq in matches:
                    sources.append(f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=640")

        for i, seg in enumerate(segments):
            _extract_from_seg(seg, i)

        # 某些 OneBot 实现 / AstrBot 版本可能没有把所有字段转换进 Image 组件，
        # 这里直接从原始 OneBot payload 再兜底提取一次。
        raw = getattr(self.event.message_obj, "raw_message", None)
        raw_sources, _ = self._extract_sources_from_onebot_payload(raw)
        for src in raw_sources:
            self._append_source(sources, src)

        return self._dedupe_sources(sources)

    def has_reply_component(self) -> bool:
        if not hasattr(self.event, "message_obj") or not hasattr(self.event.message_obj, "message"):
            return False
        return any(isinstance(seg, Reply) for seg in self.event.message_obj.message)

    async def get_image_sources_async(self) -> list[str]:
        """返回当前消息中的图片引用，并兼容 Reply 只带 id 的 OneBot 消息。

        AstrBot 的 OneBot 适配器会尽力把引用消息转换成 Reply.chain，但当协议端
        的 get_msg 返回结构和 NapCat 略有差异，或引用消息缓存尚未内嵌时，Reply
        组件可能只有 id。此时主动调用 get_msg/get_forward_msg 取回被引用消息。
        """

        try:
            sources = self.get_image_sources()
        except Exception as e:
            logger.warning(f"[PlatformAdapter] 解析当前消息图片失败: {e}")
            sources = []

        if not hasattr(self.event, "message_obj") or not hasattr(self.event.message_obj, "message"):
            return self._dedupe_sources(sources)

        for seg in self.event.message_obj.message:
            if not isinstance(seg, Reply):
                continue

            # chain 内的图片已由 get_image_sources() 处理；不要再强制 get_msg，
            # 避免部分协议端对 get_msg 不响应时卡住整条指令。
            if self._reply_has_embedded_image(seg):
                continue

            # chain 不完整时再通过 Reply.id 回源。
            reply_id = getattr(seg, "id", None)
            if reply_id is None or str(reply_id).strip() == "":
                continue

            try:
                fetched_sources = await asyncio.wait_for(
                    self._fetch_reply_image_sources(reply_id),
                    timeout=10,
                )
            except TimeoutError:
                logger.warning(f"[PlatformAdapter] 获取引用消息图片超时: reply_id={reply_id}")
                fetched_sources = []
            except Exception as e:
                logger.warning(
                    f"[PlatformAdapter] 获取引用消息图片失败: reply_id={reply_id}, error={e}"
                )
                fetched_sources = []

            for src in fetched_sources:
                self._append_source(sources, src)

        return self._dedupe_sources(sources)

    @staticmethod
    def _reply_has_embedded_image(reply: Reply) -> bool:
        def _has_image(chain: Any, depth: int = 0) -> bool:
            if depth > 4 or not isinstance(chain, list):
                return False
            for seg in chain:
                if isinstance(seg, Image):
                    for attr in ("url", "file", "path"):
                        value = getattr(seg, attr, None)
                        if isinstance(value, str) and value.strip():
                            return True
                elif isinstance(seg, Reply):
                    if _has_image(getattr(seg, "chain", None), depth + 1):
                        return True
                elif isinstance(seg, Node):
                    if _has_image(getattr(seg, "content", None), depth + 1):
                        return True
                elif isinstance(seg, Nodes):
                    for node in getattr(seg, "nodes", []) or []:
                        if _has_image(getattr(node, "content", None), depth + 1):
                            return True
            return False

        return _has_image(getattr(reply, "chain", None))

    @staticmethod
    def _append_source(sources: list[str], value: Any) -> None:
        if isinstance(value, str):
            value = value.strip()
            if value:
                sources.append(value)

    @staticmethod
    def _dedupe_sources(sources: list[str]) -> list[str]:
        ret = []
        seen = set()
        for src in sources:
            if not isinstance(src, str):
                continue
            src = src.strip()
            if not src or src in seen:
                continue
            seen.add(src)
            ret.append(src)
        return ret

    @staticmethod
    def _unwrap_action_response(resp: Any) -> Any:
        if isinstance(resp, dict) and isinstance(resp.get("data"), dict):
            return resp["data"]
        return resp

    @staticmethod
    def _parse_cq_kv(data: str) -> dict:
        ret = {}
        for part in data.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            ret[k.strip()] = v.strip()
        return ret

    @classmethod
    def _extract_sources_from_onebot_payload(cls, payload: Any) -> tuple[list[str], list[str]]:
        """从 OneBot get_msg/get_forward_msg/raw payload 中提取图片引用和转发 id。"""

        payload = cls._unwrap_action_response(payload)
        sources: list[str] = []
        forward_ids: list[str] = []

        def add_source(value: Any):
            cls._append_source(sources, value)

        def add_forward_id(value: Any):
            if isinstance(value, (str, int)):
                text = str(value).strip()
                if text:
                    forward_ids.append(text)

        def parse_message_value(value: Any, depth: int = 0):
            if depth > 6:
                return

            if isinstance(value, str):
                stripped = value.strip()
                if not stripped:
                    return

                # JSON 字符串形式的消息数组 / 节点内容
                if stripped.startswith(("[", "{")):
                    try:
                        parsed = json.loads(stripped)
                    except Exception:
                        parsed = None
                    if parsed is not None:
                        parse_message_value(parsed, depth + 1)
                        return

                # CQ 码兜底：[CQ:image,file=...,url=...]
                for match in re.finditer(r"\[CQ:image,([^\]]+)\]", stripped, re.IGNORECASE):
                    params = cls._parse_cq_kv(match.group(1))
                    add_source(
                        params.get("url")
                        or params.get("file")
                        or params.get("file_id")
                        or params.get("fileid")
                        or params.get("id")
                    )
                for match in re.finditer(r"\[CQ:forward,([^\]]+)\]", stripped, re.IGNORECASE):
                    params = cls._parse_cq_kv(match.group(1))
                    add_forward_id(
                        params.get("id") or params.get("res_id") or params.get("forward_id")
                    )
                return

            if isinstance(value, list):
                for item in value:
                    parse_message_value(item, depth + 1)
                return

            if not isinstance(value, dict):
                return

            # OneBot segment
            seg_type = value.get("type")
            seg_data = value.get("data") if isinstance(value.get("data"), dict) else {}

            if seg_type == "image":
                for key in ("url", "file", "file_id", "fileid", "id", "image"):
                    add_source(seg_data.get(key))
            elif seg_type in ("forward", "forward_msg"):
                add_forward_id(
                    seg_data.get("id")
                    or seg_data.get("res_id")
                    or seg_data.get("forward_id")
                    or seg_data.get("message_id")
                )
            elif seg_type in ("node", "nodes"):
                parse_message_value(
                    seg_data.get("content")
                    or seg_data.get("message")
                    or seg_data.get("messages")
                    or value.get("content")
                    or value.get("message"),
                    depth + 1,
                )

            # get_msg / get_forward_msg payload，或 forward node 结构。
            for key in ("message", "messages", "content", "nodes", "nodeList"):
                if key in value:
                    parse_message_value(value.get(key), depth + 1)

            raw_message = value.get("raw_message")
            if isinstance(raw_message, str):
                parse_message_value(raw_message, depth + 1)

        parse_message_value(payload)
        return cls._dedupe_sources(sources), cls._dedupe_sources(forward_ids)

    async def _call_onebot_action_compat(
        self,
        action: str,
        params_list: list[dict],
        request_timeout: float = 4.0,
    ) -> Any | None:
        if not hasattr(self.bot, "call_action"):
            return None

        for params in params_list:
            try:
                resp = await asyncio.wait_for(
                    self.bot.call_action(action, **params),
                    timeout=request_timeout,
                )
                if resp:
                    return resp
            except TimeoutError:
                continue
            except Exception:
                continue
        return None

    async def _fetch_reply_image_sources(self, reply_id: int | str) -> list[str]:
        reply_id_str = str(reply_id).strip()
        if not reply_id_str:
            return []

        params_list = []
        if reply_id_str.lstrip("-").isdigit():
            reply_id_int = int(reply_id_str)
            # OneBot 标准 message_id 是 number；数字优先，减少 SnowLuma 等实现的兼容等待。
            params_list.extend([{"message_id": reply_id_int}, {"id": reply_id_int}])
        params_list.extend([{"message_id": reply_id_str}, {"id": reply_id_str}])

        msg_payload = await self._call_onebot_action_compat("get_msg", params_list)
        if not msg_payload:
            return []

        sources, forward_ids = self._extract_sources_from_onebot_payload(msg_payload)

        # 如果引用的是合并转发卡片，再尽力展开其中的图片。
        pending = list(forward_ids)
        seen = set()
        fetch_count = 0
        while pending and fetch_count < 8:
            fid = pending.pop(0)
            if fid in seen:
                continue
            seen.add(fid)
            fetch_count += 1

            forward_payload = await self._call_onebot_action_compat(
                "get_forward_msg",
                [{"id": fid}, {"message_id": fid}],
            )
            if not forward_payload:
                continue
            f_sources, nested_ids = self._extract_sources_from_onebot_payload(forward_payload)
            for src in f_sources:
                self._append_source(sources, src)
            for nested_id in nested_ids:
                if nested_id not in seen:
                    pending.append(nested_id)

        return self._dedupe_sources(sources)

    async def send_payload(self, payload: Any) -> int | str | None:
        if hasattr(self.event, "_parse_onebot_json") and hasattr(self.bot, "call_action"):
            try:
                chain = payload.chain if hasattr(payload, "chain") else payload
                if not isinstance(chain, list):
                    chain = [chain]

                nodes_component = next((x for x in chain if isinstance(x, Nodes)), None)
                obmsg = None

                if nodes_component:
                    obmsg = []
                    for node in nodes_component.nodes:
                        inner_chain = MessageChain(chain=node.content)
                        inner_ob_msg = await self.event._parse_onebot_json(inner_chain)

                        obmsg.append(
                            {
                                "type": "node",
                                "data": {
                                    "name": node.name,
                                    "uin": str(node.uin),
                                    "content": inner_ob_msg,
                                },
                            }
                        )
                else:
                    msg_chain = MessageChain(chain=chain)
                    obmsg = await self.event._parse_onebot_json(msg_chain)

                params = {"message": obmsg}
                if gid := self.event.get_group_id():
                    params["group_id"] = int(gid)
                    action = "send_group_msg"
                elif uid := self.event.get_sender_id():
                    params["user_id"] = int(uid)
                    action = "send_private_msg"
                else:
                    raise ValueError("无法确定发送目标")

                resp = await self.bot.call_action(action, **params)
                return self._extract_message_id(resp)

            except Exception as e:
                if not nodes_component:
                    pass
                else:
                    logger.error(f"[PlatformAdapter] OneBot 合并转发发送失败: {e}")

        try:
            resp = await self.event.send(payload)
            return self._extract_message_id(resp)
        except Exception as e:
            logger.error(f"[PlatformAdapter] 发送消息失败: {e}")
            return None

    async def fetch_user_name(self, user_id: str) -> str:
        # 本人
        if user_id == self.sender_id:
            if name := self.event.get_sender_name():
                return name

        # 群名片
        if self.group_id and hasattr(self.bot, "get_group_member_info"):
            try:
                info = await self.bot.get_group_member_info(
                    group_id=int(self.group_id), user_id=int(user_id), no_cache=True
                )
                if name := (info.get("card") or info.get("nickname")):
                    return name
            except Exception:
                pass

        # 陌生人
        if hasattr(self.bot, "get_stranger_info"):
            try:
                info = await self.bot.get_stranger_info(user_id=int(user_id), no_cache=True)
                if name := info.get("nickname"):
                    return name
            except Exception:
                pass

        return user_id

    async def send_text_as_nodes(self, lines: list[str], header: str = "") -> list[int | str]:
        if not lines:
            return []

        bot_uin = "10000"
        if hasattr(self.event, "message_obj") and hasattr(self.event.message_obj, "self_id"):
            bot_uin = self.event.message_obj.self_id
        if not bot_uin:
            bot_uin = "10000"

        bot_name = "AstrBot"
        try:
            fetched_name = await self.fetch_user_name(bot_uin)
            if fetched_name != bot_uin:
                bot_name = fetched_name
        except Exception as e:
            logger.debug(f"[PlatformAdapter] 获取 Bot 昵称失败: {e}")

        CHUNK_LIMIT = 2500
        all_nodes = []
        current_chunk_lines = []
        current_length = 0

        for line in lines:
            line_len = len(line) + 1
            if current_length + line_len > CHUNK_LIMIT:
                if current_chunk_lines:
                    text_content = "\n".join(current_chunk_lines)
                    all_nodes.append(
                        Node(uin=bot_uin, name=bot_name, content=[Plain(text_content)])
                    )
                current_chunk_lines = [line]
                current_length = line_len
            else:
                current_chunk_lines.append(line)
                current_length += line_len

        if current_chunk_lines:
            text_content = "\n".join(current_chunk_lines)
            all_nodes.append(Node(uin=bot_uin, name=bot_name, content=[Plain(text_content)]))

        if not all_nodes:
            return []

        BATCH_SIZE = 4
        total_batches = math.ceil(len(all_nodes) / BATCH_SIZE)
        sent_msg_ids = []

        for i in range(total_batches):
            start_idx = i * BATCH_SIZE
            end_idx = start_idx + BATCH_SIZE
            batch_nodes = all_nodes[start_idx:end_idx]

            current_header = header
            if total_batches > 1 and header:
                current_header = f"{header} ({i + 1}/{total_batches})"

            if current_header:
                batch_nodes.insert(
                    0, Node(uin=bot_uin, name=bot_name, content=[Plain(current_header)])
                )

            try:
                nodes_container = Nodes(nodes=batch_nodes)
                payload = self.event.chain_result([nodes_container])

                msg_id = await self.send_payload(payload)
                if msg_id:
                    sent_msg_ids.append(msg_id)

                if i < total_batches - 1:
                    await asyncio.sleep(1.0)
            except Exception as e:
                logger.error(f"[PlatformAdapter] 发送第 {i + 1} 批合并转发失败: {e}")
                fallback_id = await self.send_text(f"【{current_header}】(发送失败转文本)\n...")
                if fallback_id:
                    sent_msg_ids.append(fallback_id)

        return sent_msg_ids

    async def fetch_group_name(self) -> str:
        gid = self.group_id
        if not gid:
            return "私聊"
        try:
            if hasattr(self.bot, "get_group_info"):
                info = await self.bot.get_group_info(group_id=int(gid))
                return info.get("group_name", str(gid))
        except Exception:
            pass
        return str(gid)

    def resolve_target_user_id(self, parsed_params: dict) -> str | None:
        # 窗口扫描
        chain_target = self._scan_chain_for_target()
        if chain_target:
            return chain_target

        # Parser 提取
        raw_q = parsed_params.get("target_user_id")
        if isinstance(raw_q, str):
            if match := re.search(r"(\d+)", raw_q):
                return match.group(1)

        # 兜底
        if raw_q is True:
            if hasattr(self.event, "message_obj") and hasattr(self.event.message_obj, "message"):
                for seg in self.event.message_obj.message:
                    if isinstance(seg, At):
                        return str(seg.qq)

        return None

    def _scan_chain_for_target(self) -> str | None:
        if not hasattr(self.event, "message_obj") or not hasattr(self.event.message_obj, "message"):
            return None

        segments = list(self.event.message_obj.message)

        # 定位 --q
        start_index = -1
        start_offset = 0

        for i, seg in enumerate(segments):
            if isinstance(seg, Plain):
                matches = list(re.finditer(r"(?<!\w)--q(?!\w)", seg.text))
                if matches:
                    match = matches[-1]
                    start_index = i
                    start_offset = match.end()

        if start_index == -1:
            return None

        # 向后扫描
        for i in range(start_index, len(segments)):
            seg = segments[i]

            # At 组件
            if isinstance(seg, At):
                return str(seg.qq)

            if isinstance(seg, Plain):
                text = seg.text
                scan_text = text[start_offset:] if i == start_index else text

                # 检查 Flag 边界
                flag_match = re.search(r"(?<!\w)--[a-zA-Z]", scan_text)
                limit_index = flag_match.start() if flag_match else len(scan_text)

                scope_text = scan_text[:limit_index]

                # CQ:at
                if match := re.search(r"\[CQ:at,.*?qq=(\d+)", scope_text):
                    return match.group(1)
                # 数字
                if match := re.search(r"\b(\d{5,})\b", scope_text):
                    return match.group(1)
                if flag_match:
                    return None

        return None

    def schedule_recall(self, message_id: int | str | None, delay: int = 120):
        if not message_id:
            return
        task = asyncio.create_task(self._recall_task(message_id, delay))
        PlatformAdapter._recall_tasks.add(task)
        task.add_done_callback(PlatformAdapter._recall_tasks.discard)

    @classmethod
    async def cancel_recall_tasks(cls):
        tasks = list(cls._recall_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        cls._recall_tasks.difference_update(tasks)

    async def _recall_task(self, message_id, delay):
        try:
            await asyncio.sleep(delay)
            await self.recall_message(message_id)
        except Exception as e:
            logger.debug(f"[PlatformAdapter] 自动撤回异常: {e}")

    async def recall_message(self, message_id: int | str | None):
        if not message_id:
            return

        try:
            if hasattr(self.bot, "delete_msg"):
                await self.bot.delete_msg(message_id=message_id)
            elif hasattr(self.bot, "recall_message"):
                try:
                    await self.bot.recall_message(int(message_id))
                except (ValueError, TypeError):
                    logger.debug(f"[PlatformAdapter] recall_message 不支持 ID: {message_id}")
            else:
                logger.debug("[PlatformAdapter] 未找到撤回方法")
        except Exception as e:
            logger.debug(f"[PlatformAdapter] 撤回消息 {message_id} 失败: {e}")

    @staticmethod
    def _extract_message_id(resp: Any) -> int | str | None:
        if not resp:
            return None

        if isinstance(resp, (int, str)):
            return resp

        if isinstance(resp, dict):
            data = resp.get("data")
            if isinstance(data, dict):
                if "message_id" in data:
                    return data["message_id"]
                if "res_id" in data:
                    return data["res_id"]
                if "forward_id" in data:
                    return data["forward_id"]

            if "message_id" in resp:
                return resp["message_id"]

        if hasattr(resp, "message_id"):
            return resp.message_id

        return None

    async def fetch_onebot_image(self, file_param: str) -> bytes | None:
        resolved = await self.resolve_onebot_image_source(file_param)
        if not resolved:
            return None

        try:
            if resolved.startswith("base64://"):
                return base64.b64decode(resolved.removeprefix("base64://"))
            if resolved.startswith("data:image"):
                _, b64_data = resolved.split(",", 1)
                return base64.b64decode(b64_data)

            file_path = resolved
            if file_path.startswith("file://"):
                file_path = file_path[7:]
                if file_path.startswith("/") and len(file_path) > 3 and file_path[2] == ":":
                    file_path = file_path[1:]
            path_obj = pathlib.Path(file_path)
            if await asyncio.to_thread(path_obj.is_file):
                return await asyncio.to_thread(path_obj.read_bytes)
        except Exception as e:
            logger.debug(f"[PlatformAdapter] 读取 OneBot 图片缓存失败: {e}")

        return None

    async def resolve_onebot_image_source(self, file_param: str) -> str | None:
        """把 OneBot 图片 file/file_id 解析成可加载的 source。

        NapCat 常见返回本地文件或 base64；SnowLuma 的 get_image 可能只返回 url。
        ResourceService 会继续下载这里返回的 URL。
        """

        if not hasattr(self.bot, "call_action"):
            return None

        payloads = []

        try:
            parsed = urlparse(file_param)
            qs = parse_qs(parsed.query or "")
            for key in ("fileid", "file_id", "file", "id", "image"):
                if key in qs and qs[key]:
                    payloads.append({"file": qs[key][0]})
        except ValueError:
            pass

        candidates = [file_param]
        try:
            parsed = urlparse(file_param)
            if parsed.path:
                name = pathlib.PurePosixPath(parsed.path).name
                if name:
                    candidates.append(name)
        except Exception:
            pass

        for candidate in candidates:
            payloads.extend(
                [
                    {"file": candidate},
                    {"file_id": candidate},
                    {"id": candidate},
                    {"image": candidate},
                ]
            )

        dedup_payloads = []
        seen_payloads = set()
        for payload in payloads:
            key = tuple(sorted((k, str(v)) for k, v in payload.items()))
            if key in seen_payloads:
                continue
            seen_payloads.add(key)
            dedup_payloads.append(payload)

        for payload in dedup_payloads:
            try:
                resp = await asyncio.wait_for(
                    self.bot.call_action("get_image", **payload),
                    timeout=4.0,
                )
                resp = self._unwrap_action_response(resp)
                if isinstance(resp, dict):
                    # Base64
                    if base64_str := resp.get("base64"):
                        return f"base64://{base64_str}"

                    # 本地路径
                    if file_path := resp.get("file"):
                        path_obj = pathlib.Path(file_path)
                        if await asyncio.to_thread(path_obj.is_file):
                            return str(path_obj)
                        if isinstance(file_path, str) and file_path.startswith(
                            ("http://", "https://", "file://", "base64://", "data:image")
                        ):
                            return file_path

                    # URL
                    if url := resp.get("url"):
                        if isinstance(url, str) and url.startswith(
                            ("http://", "https://", "file://", "base64://", "data:image")
                        ):
                            return url

            except TimeoutError:
                continue
            except Exception:
                continue
        return None
