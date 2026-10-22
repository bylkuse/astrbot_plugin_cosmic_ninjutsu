import json
import re
import shlex
from dataclasses import dataclass
from typing import Any


@dataclass
class ParsedCommand:
    raw_text: str  # 原始文本
    clean_text: str  # Prompt
    params: dict[str, Any]  # 参数字典
    args: list[str]  # 位置参数列表


class CommandParser:
    # 参数别名映射
    KEY_ALIASES = {
        "s": "enable_search",
        "gs": "enable_search",
        "t": "enable_thinking",
        "th": "enable_thinking",
        "ar": "aspect_ratio",
        "r": "image_size",
        "size": "image_size",
        "to": "timeout",
        "up": "upscale_instruction",
        "q": "target_user_id",
        "a": "additional_prompt",
        "add": "additional_prompt",
        "params": "extra_params",
        "negative": "negative_prompt",
        "steps": "steps",
        # p, p1, p2... 特殊处理
    }

    # 需值参数
    VALUE_KEYS = {
        "aspect_ratio",
        "image_size",
        "timeout",
        "target_user_id",
        "additional_prompt",
        "upscale_instruction",
        "extra_params",
        "negative_prompt",
        "steps",
    }

    # 布尔开关 (无值为 True)
    BOOLEAN_KEYS = {"enable_search", "enable_thinking"}

    @classmethod
    def extract_pure_command(cls, text: str, prefixes: list[str]) -> str | None:
        if not text:
            return None

        text = cls.normalize_command_text(text)
        matched_prefix = ""

        for p in prefixes:
            if text.startswith(p):
                matched_prefix = p
                break

        content = text[len(matched_prefix) :].strip()
        if not content:
            return None

        parts = content.split(maxsplit=1)
        return parts[0] if parts else None

    @classmethod
    def extract_event_text(cls, event: Any) -> str:
        """优先从顶层 Plain 段拼出指令文本，避免 Reply/At 段污染命令解析。

        在 SnowLuma + AstrBot 下，引用回复可能变成：
        Reply + At(被回复人) + Plain(" /预设")
        如果直接使用 event.message_str，会得到 "@昵称(QQ) /预设"，从而无法匹配预设名。
        """

        fallback = getattr(event, "message_str", "") or ""
        msg_obj = getattr(event, "message_obj", None)
        segments = getattr(msg_obj, "message", None)
        if not isinstance(segments, list):
            return cls.normalize_command_text(fallback)

        plain_parts: list[str] = []
        for seg in segments:
            cls_name = seg.__class__.__name__
            if cls_name == "Plain":
                text = getattr(seg, "text", "")
                if isinstance(text, str):
                    plain_parts.append(text)

        plain_text = "".join(plain_parts).strip()
        if plain_text:
            return cls.normalize_command_text(plain_text)
        return cls.normalize_command_text(fallback)

    @staticmethod
    def normalize_command_text(text: str) -> str:
        """去掉消息开头的引用/at 前缀，保留真正的命令文本。"""

        if not isinstance(text, str):
            return ""

        text = text.strip()
        if not text:
            return ""

        # CQ 原始字符串兜底: [CQ:reply,...][CQ:at,...] /cmd
        text = re.sub(
            r"^(?:\s*\[CQ:(?:reply|at),[^\]]+\]\s*)+", "", text, flags=re.IGNORECASE
        ).strip()

        # AstrBot message_str 兜底: @昵称(123456) /cmd 或 @123456 /cmd
        # 只剥离出现在命令前面的 @，避免影响命令参数中的 @。
        while True:
            new_text = re.sub(
                r"^@\S+(?:\(\d+\))?\s+",
                "",
                text,
                count=1,
            ).strip()
            if new_text == text:
                break
            text = new_text

        return text

    @classmethod
    def tokenize(cls, content: str) -> list[str]:
        """Preserve unquoted JSON objects/arrays, including nested whitespace.

        Other tokens retain shell-style quoting used by existing commands.
        """
        decoder = json.JSONDecoder()
        replacements = {}
        protected = []
        index = 0
        quote = None
        while index < len(content):
            char = content[index]
            if char == "\\" and quote != "'" and index + 1 < len(content):
                protected.append(content[index : index + 2])
                index += 2
                continue
            if char in ("'", '"'):
                if quote is None:
                    quote = char
                elif quote == char:
                    quote = None
            if quote is None and char in "{[":
                try:
                    _, length = decoder.raw_decode(content[index:])
                except ValueError:
                    pass
                else:
                    marker = f"__ninjutsu_json_{index}__"
                    while marker in content:
                        marker += "_"
                    replacements[marker] = content[index : index + length]
                    protected.append(marker)
                    index += length
                    continue
            protected.append(char)
            index += 1
        protected_text = "".join(protected)
        try:
            tokens = shlex.split(protected_text, posix=True)
        except ValueError:
            tokens = protected_text.split()
        for marker, original in replacements.items():
            tokens = [token.replace(marker, original) for token in tokens]
        return tokens

    @classmethod
    def parse(
        cls, text: str, prefixes: list[str] = None, cmd_aliases: set[str] = None
    ) -> ParsedCommand:
        if prefixes is None:
            prefixes = []
        if cmd_aliases is None:
            cmd_aliases = set()

        text = cls.normalize_command_text(text)

        # 1. 剥离前缀
        matched_prefix = ""
        for p in prefixes:
            if text.startswith(p):
                matched_prefix = p
                break

        content = text[len(matched_prefix) :].strip()

        # 2. Tokenize
        tokens = cls.tokenize(content)
        expanded_tokens = []
        for token in tokens:
            if token.startswith("--") and "=" in token:
                key, value = token.split("=", 1)
                expanded_tokens.extend((key, value))
            else:
                expanded_tokens.append(token)
        tokens = expanded_tokens

        params: dict[str, Any] = {}
        text_parts: list[str] = []
        args: list[str] = []

        i = 0
        while i < len(tokens):
            token = tokens[i]

            # 3. 剥离指令名
            if i == 0 and token.lower() in [a.lower() for a in cmd_aliases]:
                i += 1
                continue

            # 4. 解析参数
            if token.startswith("--") and len(token) > 2:
                raw_key = token[2:]

                if raw_key.startswith("p") and (len(raw_key) == 1 or raw_key[1:].isdigit()):
                    key = raw_key
                    is_p = True
                else:
                    key = cls.KEY_ALIASES.get(raw_key, raw_key)
                    is_p = False

                next_token = tokens[i + 1] if i + 1 < len(tokens) else None
                is_next_flag = next_token is not None and next_token.startswith("--")

                if is_p or key in cls.VALUE_KEYS:
                    if next_token is not None and not is_next_flag:
                        params[key] = next_token
                        i += 2
                    else:
                        if key == "upscale_instruction":
                            params[key] = "default"
                        else:
                            params[key] = True
                        i += 1
                elif key in cls.BOOLEAN_KEYS:
                    if next_token is not None and next_token.lower() in (
                        "true",
                        "false",
                        "1",
                        "0",
                        "on",
                        "off",
                    ):
                        params[key] = next_token.lower() in ("true", "1", "on", "yes")
                        i += 2
                    else:
                        params[key] = True
                        i += 1
                else:
                    params[key] = True
                    i += 1
            else:
                if not token.startswith("@") and not token.startswith("[CQ:at"):
                    text_parts.append(token)

                args.append(token)
                i += 1

        clean_text = " ".join(text_parts)

        return ParsedCommand(raw_text=text, clean_text=clean_text, params=params, args=args)
