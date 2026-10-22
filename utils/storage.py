import asyncio
import copy
import json
from pathlib import Path
from typing import Any, Protocol


class PluginKVStore(Protocol):
    """The plugin-scoped storage API exposed by AstrBot's Star class."""

    async def get_kv_data(self, key: str, default: Any = None) -> Any: ...

    async def put_kv_data(self, key: str, value: Any) -> None: ...


async def load_legacy_json(file_path: Path, default: dict[str, Any]) -> Any:
    """Read the previous storage format without changing or hiding bad data."""
    try:
        content = await asyncio.to_thread(file_path.read_text, encoding="utf-8")
    except FileNotFoundError:
        return copy.deepcopy(default)
    return json.loads(content)
