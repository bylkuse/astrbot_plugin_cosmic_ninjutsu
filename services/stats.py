import asyncio
import copy
import random
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger

from ..domain import QuotaContext
from ..utils.storage import PluginKVStore, load_legacy_json


@dataclass
class _QuotaLock:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    references: int = 0


class StatsService:
    STORAGE_KEY = "stats:v1"

    def __init__(self, data_dir: Path, global_config: dict[str, Any], kv_store: PluginKVStore):
        self.data_dir = Path(data_dir)
        self.global_config = global_config
        self._kv = kv_store

        self.user_counts: dict[str, int] = {}
        self.group_counts: dict[str, int] = {}
        self.checkin_data: dict[str, str] = {}
        self.daily_stats: dict[str, Any] = self._empty_daily_stats()

        self._revision = 0
        self._persisted_revision = 0
        self._flush_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._initialized = False
        self._closing = False
        self._closed = False
        self._shutdown_event = asyncio.Event()
        self._auto_save_task: asyncio.Task[None] | None = None

        self._quota_locks: dict[str, _QuotaLock] = {}
        self._active_scopes = 0
        self._scopes_idle = asyncio.Event()
        self._scopes_idle.set()
        self._rate_limits: dict[str, list[float]] = {}
        self._rate_limit_cleanup = 0.0
        self._rl_lock = asyncio.Lock()

    @staticmethod
    def _empty_daily_stats() -> dict[str, Any]:
        return {"date": datetime.now().strftime("%Y-%m-%d"), "users": {}, "groups": {}}

    @staticmethod
    def _validate_counts(value: Any, name: str) -> dict[str, int]:
        if not isinstance(value, dict) or any(
            not isinstance(key, str) or type(count) is not int or count < 0
            for key, count in value.items()
        ):
            raise ValueError(f"统计数据 {name} 格式无效，请检查 KV 或旧版 JSON 数据。")
        return dict(value)

    def _load_snapshot(self, snapshot: Any) -> None:
        if not isinstance(snapshot, dict) or snapshot.get("version", 1) != 1:
            raise ValueError("统计 KV 数据格式或版本无效，未覆盖原数据。")
        users = self._validate_counts(snapshot.get("user_counts", {}), "user_counts")
        groups = self._validate_counts(snapshot.get("group_counts", {}), "group_counts")
        checkins = snapshot.get("checkin_data", {})
        if not isinstance(checkins, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in checkins.items()
        ):
            raise ValueError("签到数据格式无效，未覆盖原数据。")
        daily = snapshot.get("daily_stats", self._empty_daily_stats())
        if not isinstance(daily, dict) or not isinstance(daily.get("date"), str):
            raise ValueError("每日统计数据格式无效，未覆盖原数据。")
        daily_users = self._validate_counts(daily.get("users", {}), "daily_stats.users")
        daily_groups = self._validate_counts(daily.get("groups", {}), "daily_stats.groups")
        self.user_counts = users
        self.group_counts = groups
        self.checkin_data = dict(checkins)
        self.daily_stats = {"date": daily["date"], "users": daily_users, "groups": daily_groups}

    async def initialize(self) -> None:
        async with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("StatsService 已关闭。")
            if self._initialized:
                return

            snapshot = await self._kv.get_kv_data(self.STORAGE_KEY, None)
            if snapshot is None:
                # Existing KV data, including an empty dict, always takes precedence.
                filenames = {
                    "user_counts": "user_counts.json",
                    "group_counts": "group_counts.json",
                    "checkin_data": "user_checkin.json",
                    "daily_stats": "daily_stats.json",
                }
                snapshot = {"version": 1}
                for name, filename in filenames.items():
                    default = self._empty_daily_stats() if name == "daily_stats" else {}
                    snapshot[name] = await load_legacy_json(self.data_dir / filename, default)
                self._load_snapshot(snapshot)
                self._revision += 1
                # Migration is complete only after the KV write succeeds. Keep JSON backups.
                await self.flush()
            else:
                self._load_snapshot(snapshot)

            self._initialized = True
            self._auto_save_task = asyncio.create_task(self._auto_save())
            logger.info(
                f"[StatsService] KV 数据加载完成 (用户:{len(self.user_counts)}, "
                f"群组:{len(self.group_counts)})"
            )

    async def shutdown(self) -> None:
        async with self._lifecycle_lock:
            self._closing = True
            # An admitted generation must finish updating its balance before storage closes.
            await self._scopes_idle.wait()
            self._closed = True
            self._shutdown_event.set()
            if self._auto_save_task is not None:
                # Never cancel an in-flight database write during plugin shutdown.
                await asyncio.shield(self._auto_save_task)
            else:
                await self.flush()

    def _ensure_active(self) -> None:
        if not self._initialized or self._closed:
            raise RuntimeError("StatsService 尚未初始化或已经关闭。")

    @asynccontextmanager
    async def quota_scope(self, user_id: str | None, group_id: str | None) -> AsyncIterator[None]:
        """Serialize generation and administration for the same quota accounts."""
        self._ensure_active()
        if self._closing:
            raise RuntimeError("StatsService 正在关闭。")
        self._active_scopes += 1
        self._scopes_idle.clear()
        keys = [f"u:{user_id}"] if user_id else []
        if group_id:
            keys.append(f"g:{group_id}")
        entries = [(key, self._quota_locks.setdefault(key, _QuotaLock())) for key in sorted(keys)]
        for _, entry in entries:
            entry.references += 1
        acquired: list[_QuotaLock] = []
        try:
            for _, entry in entries:
                await entry.lock.acquire()
                acquired.append(entry)
            self._ensure_active()
            if self._closing:
                raise RuntimeError("StatsService 正在关闭。")
            yield
        finally:
            for entry in reversed(acquired):
                entry.lock.release()
            for key, entry in entries:
                entry.references -= 1
                if not entry.references:
                    self._quota_locks.pop(key)
            self._active_scopes -= 1
            if not self._active_scopes:
                self._scopes_idle.set()

    async def get_quota_context(
        self, user_id: str, group_id: str | None, is_admin: bool
    ) -> QuotaContext:
        perm_conf = self.global_config.get("Permission_Config", {})
        return QuotaContext(
            user_id=str(user_id),
            group_id=str(group_id) if group_id else None,
            is_admin=is_admin,
            user_balance=self.user_counts.get(str(user_id), 0),
            group_balance=self.group_counts.get(str(group_id), 0) if group_id else 0,
            user_blacklist=[str(value) for value in perm_conf.get("user_blacklist", [])],
            group_blacklist=[str(value) for value in perm_conf.get("group_blacklist", [])],
            user_whitelist=[str(value) for value in perm_conf.get("user_whitelist", [])],
            group_whitelist=[str(value) for value in perm_conf.get("group_whitelist", [])],
            enable_user_limit=perm_conf.get("enable_user_limit", False),
            enable_group_limit=perm_conf.get("enable_group_limit", False),
        )

    async def check_rate_limit(self, group_id: str | None) -> bool:
        if not group_id:
            return True
        perm_conf = self.global_config.get("Permission_Config", {})
        if not perm_conf.get("enable_rate_limit", True):
            return True

        period = max(1, int(perm_conf.get("rate_limit_period", 60)))
        max_requests = max(1, int(perm_conf.get("max_requests_per_group", 3)))
        now = time.monotonic()
        window_start = now - period
        async with self._rl_lock:
            if now - self._rate_limit_cleanup >= max(60, period):
                self._rate_limits = {
                    key: timestamps
                    for key, timestamps in self._rate_limits.items()
                    if timestamps and timestamps[-1] > window_start
                }
                self._rate_limit_cleanup = now
            timestamps = [ts for ts in self._rate_limits.get(group_id, []) if ts > window_start]
            self._rate_limits[group_id] = timestamps
            if len(timestamps) >= max_requests:
                return False
            timestamps.append(now)
            return True

    async def record_success(
        self, user_id: str, group_id: str | None, new_user_bal: int, new_group_bal: int
    ) -> None:
        """Commit successful generation balances and daily usage as one KV snapshot."""
        self._ensure_active()
        if user_id:
            self.user_counts[str(user_id)] = max(0, new_user_bal)
        if group_id:
            self.group_counts[str(group_id)] = max(0, new_group_bal)
        today = datetime.now().strftime("%Y-%m-%d")
        if self.daily_stats.get("date") != today:
            self.daily_stats = self._empty_daily_stats()
        uid = str(user_id)
        self.daily_stats["users"][uid] = self.daily_stats["users"].get(uid, 0) + 1
        if group_id:
            gid = str(group_id)
            self.daily_stats["groups"][gid] = self.daily_stats["groups"].get(gid, 0) + 1
        self._revision += 1
        await self.flush()

    async def perform_checkin(self, user_id: str) -> tuple[bool, int, str]:
        conf = self.global_config.get("Checkin_Config", {})
        if not conf.get("enable_checkin", False):
            return False, 0, "📅 签到功能未开启。"

        uid = str(user_id)
        async with self.quota_scope(uid, None):
            today = datetime.now().strftime("%Y-%m-%d")
            if self.checkin_data.get(uid) == today:
                return False, 0, "📅 您今天已经签到过了。"
            if str(conf.get("enable_random_checkin", False)).lower() == "true":
                reward = random.randint(1, max(1, int(conf.get("checkin_random_reward_max", 5))))
            else:
                reward = max(0, int(conf.get("checkin_fixed_reward", 3)))
            self.checkin_data[uid] = today
            self.user_counts[uid] = self.user_counts.get(uid, 0) + reward
            self._revision += 1
            await self.flush()
            return True, reward, f"🎉 签到成功！获得 {reward} 次。"

    async def admin_modify_balance(self, target_id: str, delta: int, is_group: bool) -> int:
        target_id = str(target_id)
        async with self.quota_scope(
            None if is_group else target_id, target_id if is_group else None
        ):
            balances = self.group_counts if is_group else self.user_counts
            new_value = max(0, balances.get(target_id, 0) + delta)
            balances[target_id] = new_value
            self._revision += 1
            await self.flush()
            return new_value

    async def admin_set_balance(self, target_id: str, value: int, is_group: bool) -> int:
        target_id = str(target_id)
        async with self.quota_scope(
            None if is_group else target_id, target_id if is_group else None
        ):
            balances = self.group_counts if is_group else self.user_counts
            new_value = max(0, value)
            balances[target_id] = new_value
            self._revision += 1
            await self.flush()
            return new_value

    async def _auto_save(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=30)
            except TimeoutError:
                pass
            try:
                await self.flush()
            except Exception:
                logger.exception("[StatsService] KV 数据写入失败，将保留待保存数据以便重试。")
                if self._shutdown_event.is_set():
                    raise
            if self._shutdown_event.is_set():
                return

    async def flush(self) -> None:
        """Persist a consistent snapshot; failed writes remain pending and propagate."""
        async with self._flush_lock:
            while self._persisted_revision < self._revision:
                revision = self._revision
                snapshot = copy.deepcopy(
                    {
                        "version": 1,
                        "user_counts": self.user_counts,
                        "group_counts": self.group_counts,
                        "checkin_data": self.checkin_data,
                        "daily_stats": self.daily_stats,
                    }
                )
                write = asyncio.create_task(self._kv.put_kv_data(self.STORAGE_KEY, snapshot))
                cancelled = False
                while True:
                    try:
                        await asyncio.shield(write)
                        break
                    except asyncio.CancelledError:
                        if write.cancelled():
                            raise
                        # Keep the lock even across repeated cancellation, so an old
                        # database write can never overtake a newer snapshot.
                        cancelled = True
                self._persisted_revision = revision
                if cancelled:
                    raise asyncio.CancelledError

    def get_dashboard_data(self) -> dict[str, Any]:
        today = datetime.now().strftime("%Y-%m-%d")
        if self.daily_stats.get("date") != today:
            return {"date": today, "users": [], "groups": []}
        return {
            "date": today,
            "users": sorted(
                self.daily_stats["users"].items(), key=lambda item: item[1], reverse=True
            )[:10],
            "groups": sorted(
                self.daily_stats["groups"].items(), key=lambda item: item[1], reverse=True
            )[:10],
        }
