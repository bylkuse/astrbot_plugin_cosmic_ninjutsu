import asyncio
import copy
import json
from typing import Any
from urllib.parse import urlsplit

from astrbot.api import AstrBotConfig, logger
from astrbot.api.star import Context

from ..domain import ApiType, ConnectionPreset


class KVHelper:
    """以兼容AstrBot前端&Dict"""

    @staticmethod
    def parse(text: str, separator: str = ":") -> tuple[str, str] | None:
        if isinstance(text, str) and separator in text:
            k, v = text.split(separator, 1)
            return k.strip(), v.strip()
        return None

    @staticmethod
    def list_to_dict(data_list: list[str]) -> dict[str, str]:
        result = {}
        if not data_list:
            return result
        for item in data_list:
            if kv := KVHelper.parse(item):
                result[kv[0]] = kv[1]
        return result

    @staticmethod
    def dict_to_list(data_dict: dict[str, str], sort: bool = True) -> list[str]:
        if not data_dict:
            return []
        keys = sorted(data_dict.keys()) if sort else data_dict.keys()
        return [f"{k}:{data_dict[k]}" for k in keys]


class ConfigService:
    def __init__(self, astr_config: AstrBotConfig, context: Context):
        self._astr_config = astr_config
        self._context = context

        self.prompts: dict[str, str] = {}
        self.optimizers: dict[str, str] = {}
        self.connections: dict[str, ConnectionPreset] = {}
        self.active_preset_name: str = "None"
        self.prefixes: list[str] = []
        self._unloaded_connections: list[Any] = []
        self._invalid_connection_container = False
        self._needs_connection_migration = False
        self._save_lock = asyncio.Lock()
        self._init_prefixes()

        self._load_all()

    def _init_prefixes(self):
        global_config = self._context.get_config()
        raw = global_config.get("wake_prefix", ["/"])
        if isinstance(raw, str):
            raw = [raw]
        elif not isinstance(raw, (list, tuple)):
            raw = ["/"]

        # shlex 兼容处理
        pset = {p for p in raw if isinstance(p, str)}
        pset.add("#")
        self.prefixes = sorted(list(pset), key=len, reverse=True)

    def get_prefixes(self) -> list[str]:
        return self.prefixes

    def get_display_prefix(self) -> str:
        if not self.prefixes:
            return "/"

        for p in self.prefixes:
            if p != "#":
                return p
        return self.prefixes[0]

    def _load_all(self):
        gen_conf = self._astr_config.get("Generation_Config", {})
        conn_conf = self._astr_config.get("Connection_Config", {})

        # 1. 生图预设
        raw_prompts = gen_conf.get("prompt_list", [])
        self.prompts = KVHelper.list_to_dict(raw_prompts)

        # 2. 优化预设
        raw_opts = gen_conf.get("optimizer_presets", [])
        self.optimizers = KVHelper.list_to_dict(raw_opts)

        if "default" not in self.optimizers:
            self.optimizers["default"] = (
                "身份：你是一名专业的提示词工程师。任务：分析需求，重写以提升提示词质量（精确、稳定、可复现）"
            )

        # 3. 连接预设
        raw_conns = conn_conf.get("connection_presets", [])
        if not isinstance(raw_conns, list):
            logger.warning("[ConfigService] 连接预设必须为列表，请在管理面板检查。")
            self._invalid_connection_container = True
            raw_conns = []
        self.connections = {}
        for raw in raw_conns:
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
                preset = self.connection_from_dict(data)
                if preset.name in self.connections:
                    raise ValueError("duplicate preset name")
                self.connections[preset.name] = preset
                self._needs_connection_migration |= isinstance(raw, str)
            except (ValueError, TypeError, AttributeError):
                # Retain malformed and future-provider entries when another setting is saved.
                self._unloaded_connections.append(copy.deepcopy(raw))

        if self._unloaded_connections:
            logger.warning(
                f"[ConfigService] {len(self._unloaded_connections)} 个连接配置无效或重复，已保留原始内容，请在管理面板检查。"
            )

        # 4. 当前预设
        self.active_preset_name = conn_conf.get("current_preset_name", "None")

        # 兜底
        if self.active_preset_name not in self.connections and self.connections:
            first_key = next(iter(self.connections))
            self.active_preset_name = first_key
            logger.warning(f"[ConfigService] 指定预设不存在，自动切换至: {first_key}")

        logger.info(
            f"[ConfigService] 配置加载完成: {len(self.prompts)}个提示词, {len(self.connections)}个连接"
        )

    @staticmethod
    def parse_stream(value: Any) -> bool | None:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"auto", "none", "null", ""}:
                return None
            if normalized in {"true", "on", "1"}:
                return True
            if normalized in {"false", "off", "0"}:
                return False
        raise ValueError("stream 可选 on、off、auto")

    @staticmethod
    def parse_json_object(value: Any) -> dict[str, Any]:
        if value is None or value == "":
            return {}
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, dict):
            raise ValueError("参数必须是 JSON 对象")
        return copy.deepcopy(value)

    @classmethod
    def connection_from_dict(cls, data: Any) -> ConnectionPreset:
        if not isinstance(data, dict):
            raise ValueError("连接配置必须是对象")
        name = data.get("name", "")
        model = data.get("model", "")
        api_base = data.get("api_url", data.get("api_base", ""))
        if not isinstance(name, str) or not name.strip():
            raise ValueError("预设名称不能为空")
        if not isinstance(model, str) or not isinstance(api_base, str):
            raise ValueError("模型和接口地址必须为字符串")
        api_base = api_base.strip()
        if api_base:
            parsed_url = urlsplit(api_base)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
                raise ValueError("接口地址必须是 HTTP(S) URL")
            if parsed_url.username or parsed_url.password:
                raise ValueError("接口地址不能包含用户名或密码，请使用 api_keys 或 extra_headers")
        raw_keys = data.get("api_keys", [])
        if isinstance(raw_keys, str):
            raw_keys = raw_keys.replace(",", " ").split()
        if not isinstance(raw_keys, list) or any(not isinstance(k, str) for k in raw_keys):
            raise ValueError("api_keys 必须是字符串列表")
        keys = list(dict.fromkeys(k.strip() for k in raw_keys if k.strip()))
        raw_type = data.get("api_type") or data.get("__template_key", "google")
        if not isinstance(raw_type, str):
            raise ValueError("API 协议必须为字符串")
        extra = copy.deepcopy(data)
        for field in ("extra_body", "extra_headers"):
            extra[field] = cls.parse_json_object(data.get(field))
        return ConnectionPreset(
            name=name.strip(),
            api_type=ApiType(raw_type.strip().lower()),
            api_base=api_base,
            model=model.strip(),
            stream=cls.parse_stream(data.get("stream")),
            api_keys=keys,
            extra_config=extra,
        )

    @staticmethod
    def connection_to_dict(preset: ConnectionPreset) -> dict[str, Any]:
        data = copy.deepcopy(preset.extra_config)
        data.update(
            {
                "__template_key": preset.api_type.value,
                "name": preset.name,
                "api_type": preset.api_type.value,
                "api_url": preset.api_base,
                "model": preset.model,
                "stream": "auto" if preset.stream is None else "on" if preset.stream else "off",
                "api_keys": list(preset.api_keys),
            }
        )
        data.pop("api_base", None)
        return data

    async def migrate_legacy_connections(self):
        """Upgrade valid JSON-string lists without discarding unrecognized entries."""
        if self._needs_connection_migration and not self._unloaded_connections:
            await self.save_all()
            self._needs_connection_migration = False
            logger.info("[ConfigService] 连接预设已迁移为 template_list。")

    def find_prompt_by_value(self, value: str) -> str | None:
        target = value.strip()
        for k, v in self.prompts.items():
            if v.strip() == target:
                return k
        return None

    def find_optimizer_by_value(self, value: str) -> str | None:
        target = value.strip()
        for k, v in self.optimizers.items():
            if v.strip() == target:
                return k
        return None

    async def save_all(self):
        async with self._save_lock:
            gen_conf = self._astr_config.setdefault("Generation_Config", {})
            conn_conf = self._astr_config.setdefault("Connection_Config", {})
            gen_conf["prompt_list"] = KVHelper.dict_to_list(self.prompts)
            gen_conf["optimizer_presets"] = KVHelper.dict_to_list(self.optimizers)
            if not self._invalid_connection_container:
                conn_conf["connection_presets"] = [
                    self.connection_to_dict(preset) for preset in self.connections.values()
                ] + copy.deepcopy(self._unloaded_connections)
            conn_conf["current_preset_name"] = self.active_preset_name
            await asyncio.to_thread(self._astr_config.save_config)

    def is_debug_mode(self) -> bool:
        return self._astr_config.get("Basic_Config", {}).get("debug_prompt", False)

    def get_active_preset(self) -> ConnectionPreset | None:
        return self.connections.get(self.active_preset_name)

    def get_prompt(self, key: str) -> str | None:
        return self.prompts.get(key)

    async def update_prompt(self, key: str, value: str):
        self.prompts[key] = value
        await self.save_all()

    async def delete_prompt(self, key: str) -> bool:
        if key in self.prompts:
            del self.prompts[key]
            await self.save_all()
            return True
        return False

    async def rename_prompt(self, old_key: str, new_key: str) -> bool:
        if old_key in self.prompts and new_key not in self.prompts:
            self.prompts[new_key] = self.prompts.pop(old_key)
            await self.save_all()
            return True
        return False

    def get_optimizer(self, key: str) -> str | None:
        return self.optimizers.get(key)

    async def update_optimizer(self, key: str, value: str):
        self.optimizers[key] = value
        await self.save_all()

    async def delete_optimizer(self, key: str) -> bool:
        if key == "default":
            return False
        if key in self.optimizers:
            del self.optimizers[key]
            await self.save_all()
            return True
        return False

    async def rename_optimizer(self, old_key: str, new_key: str) -> bool:
        if old_key == "default":
            return False
        if old_key in self.optimizers and new_key not in self.optimizers:
            self.optimizers[new_key] = self.optimizers.pop(old_key)
            await self.save_all()
            return True
        return False

    async def update_connection(self, preset: ConnectionPreset):
        # Validate before mutating the in-memory configuration.
        if self._invalid_connection_container:
            raise ValueError("请先在管理面板修正连接预设列表格式")
        preset = self.connection_from_dict(self.connection_to_dict(preset))
        self.connections[preset.name] = preset
        if len(self.connections) == 1:
            self.active_preset_name = preset.name
        await self.save_all()

    def _update_unloaded_names(self, old_name: str, new_name: str | None):
        """Apply explicit rename/delete to retained duplicates as well."""
        retained = []
        for raw in self._unloaded_connections:
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                retained.append(raw)
                continue
            name = data.get("name") if isinstance(data, dict) else None
            if not isinstance(name, str) or name.strip() != old_name:
                retained.append(raw)
            elif new_name is not None:
                updated = copy.deepcopy(data)
                updated["name"] = new_name
                retained.append(
                    json.dumps(updated, ensure_ascii=False) if isinstance(raw, str) else updated
                )
        self._unloaded_connections = retained

    async def delete_connection(self, name: str) -> bool:
        if name in self.connections:
            del self.connections[name]
            self._update_unloaded_names(name, None)
            if self.active_preset_name == name:
                if self.connections:
                    self.active_preset_name = next(iter(self.connections))
                else:
                    self.active_preset_name = "None"
            await self.save_all()
            return True
        return False

    async def set_active_connection(self, name: str) -> bool:
        if name in self.connections:
            self.active_preset_name = name
            await self.save_all()
            return True
        return False

    async def rename_connection(self, old_name: str, new_name: str) -> bool:
        new_name = new_name.strip()
        if not new_name:
            return False
        if old_name in self.connections and new_name not in self.connections:
            preset = self.connections.pop(old_name)
            preset.name = new_name
            self.connections[new_name] = preset
            self._update_unloaded_names(old_name, new_name)

            if self.active_preset_name == old_name:
                self.active_preset_name = new_name

            await self.save_all()
            return True
        return False

    async def add_api_keys(self, preset_name: str, keys: list[str]) -> tuple[int, int]:
        if preset_name not in self.connections:
            return 0, 0

        preset = self.connections[preset_name]
        existing = set(preset.api_keys)

        added_count = 0
        dup_count = 0

        for k in keys:
            k = k.strip()
            if not k:
                continue
            if k not in existing:
                preset.api_keys.append(k)
                existing.add(k)
                added_count += 1
            else:
                dup_count += 1

        if added_count > 0:
            await self.save_all()

        return added_count, dup_count

    async def delete_api_key(self, preset_name: str, index: int) -> tuple[bool, int]:
        if preset_name not in self.connections:
            return False, 0

        preset = self.connections[preset_name]

        idx = index - 1
        if 0 <= idx < len(preset.api_keys):
            preset.api_keys.pop(idx)
            await self.save_all()
            return True, len(preset.api_keys)

        return False, len(preset.api_keys)
