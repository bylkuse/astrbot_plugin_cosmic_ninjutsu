import asyncio
import copy
import json
from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from plugin.domain import QuotaContext, QuotaTransaction
from plugin.services.stats import StatsService


class MemoryKV:
    def __init__(self, value=None):
        self.value = value
        self.writes = []
        self.fail = False
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def get_kv_data(self, key, default=None):
        return copy.deepcopy(self.value) if self.value is not None else default

    async def put_kv_data(self, key, value):
        self.started.set()
        await self.release.wait()
        if self.fail:
            raise OSError("storage unavailable")
        self.value = copy.deepcopy(value)
        self.writes.append(self.value)


@asynccontextmanager
async def stats_service(tmp_path, config=None, kv=None):
    service = StatsService(tmp_path, config or {}, kv or MemoryKV())
    await service.initialize()
    try:
        yield service
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_legacy_migration_is_saved_once_without_changing_original_files(tmp_path):
    legacy = {
        "user_counts.json": {"7": 12},
        "group_counts.json": {"8": 34},
        "user_checkin.json": {"7": "2026-10-21"},
        "daily_stats.json": {"date": "2026-10-21", "users": {"7": 2}, "groups": {"8": 2}},
    }
    for name, value in legacy.items():
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    kv = MemoryKV()
    async with stats_service(tmp_path, kv=kv) as service:
        assert service.user_counts == {"7": 12}
        assert service.group_counts == {"8": 34}
        assert kv.value["checkin_data"] == {"7": "2026-10-21"}
        assert kv.value["daily_stats"]["users"] == {"7": 2}
        await service.initialize()
        assert len(kv.writes) == 1

    (tmp_path / "user_counts.json").write_text('{"7": 999}', encoding="utf-8")
    async with stats_service(tmp_path, kv=kv) as service:
        assert service.user_counts == {"7": 12}
    assert len(kv.writes) == 1
    assert json.loads((tmp_path / "user_counts.json").read_text(encoding="utf-8")) == {"7": 999}


@pytest.mark.asyncio
async def test_existing_empty_kv_does_not_reimport_legacy_balance(tmp_path):
    (tmp_path / "user_counts.json").write_text('{"7": 999}', encoding="utf-8")
    kv = MemoryKV({})
    async with stats_service(tmp_path, kv=kv) as service:
        assert not service.user_counts
    assert kv.writes == []


@pytest.mark.asyncio
async def test_invalid_legacy_or_kv_data_never_overwrites_storage(tmp_path):
    (tmp_path / "user_counts.json").write_text("{broken", encoding="utf-8")
    kv = MemoryKV()
    service = StatsService(tmp_path, {}, kv)
    with pytest.raises(json.JSONDecodeError):
        await service.initialize()
    assert kv.writes == []
    assert (tmp_path / "user_counts.json").read_text(encoding="utf-8") == "{broken"
    await service.shutdown()

    kv = MemoryKV({"user_counts": {"7": -1}})
    service = StatsService(tmp_path, {}, kv)
    with pytest.raises(ValueError):
        await service.initialize()
    assert kv.writes == []
    await service.shutdown()


@pytest.mark.asyncio
async def test_kv_failure_propagates_and_pending_balance_can_be_retried(tmp_path):
    kv = MemoryKV({})
    async with stats_service(tmp_path, kv=kv) as service:
        kv.fail = True
        with pytest.raises(OSError, match="storage unavailable"):
            await service.admin_set_balance("7", 9, False)
        assert service.user_counts["7"] == 9
        assert kv.value == {}
        kv.fail = False
        await service.flush()
        assert kv.value["user_counts"] == {"7": 9}


@pytest.mark.asyncio
async def test_concurrent_flush_does_not_clear_changes_made_during_write(tmp_path):
    kv = MemoryKV({})
    async with stats_service(tmp_path, kv=kv) as service:
        kv.release.clear()
        first = asyncio.create_task(service.admin_set_balance("7", 5, False))
        await kv.started.wait()
        second = asyncio.create_task(service.admin_set_balance("8", 6, False))
        await asyncio.sleep(0)
        assert service.user_counts == {"7": 5, "8": 6}
        kv.release.set()
        await asyncio.gather(first, second)
        assert kv.value["user_counts"] == {"7": 5, "8": 6}
        assert len(kv.writes) == 2


@pytest.mark.asyncio
async def test_cancelled_writer_finishes_before_next_write(tmp_path):
    kv = MemoryKV({})
    async with stats_service(tmp_path, kv=kv) as service:
        kv.release.clear()
        first = asyncio.create_task(service.admin_set_balance("7", 5, False))
        await kv.started.wait()
        first.cancel()
        await asyncio.sleep(0)
        assert not first.done()
        first.cancel()
        await asyncio.sleep(0)
        assert not first.done()
        second = asyncio.create_task(service.admin_set_balance("8", 6, False))
        kv.release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        assert kv.value["user_counts"] == {"7": 5, "8": 6}


@pytest.mark.asyncio
async def test_checkin_and_admin_changes_are_saved_before_returning(tmp_path):
    config = {
        "Checkin_Config": {
            "enable_checkin": True,
            "enable_random_checkin": "false",
            "checkin_fixed_reward": 3,
        }
    }
    kv = MemoryKV({})
    async with stats_service(tmp_path, config, kv) as service:
        results = await asyncio.gather(*(service.perform_checkin("7") for _ in range(8)))
        assert sum(success for success, _, _ in results) == 1
        assert kv.value["user_counts"]["7"] == 3
        assert kv.value["checkin_data"]["7"] == datetime.now().strftime("%Y-%m-%d")
        await service.admin_modify_balance("7", 2, False)
        await service.admin_set_balance("8", 4, True)
        await service.record_success("7", "8", 5, 4)
        assert kv.value["user_counts"]["7"] == 5
        assert kv.value["group_counts"]["8"] == 4
        assert kv.value["daily_stats"]["users"]["7"] == 1


@pytest.mark.asyncio
async def test_administration_waits_for_same_quota_and_cancelled_waiters_are_released(tmp_path):
    async with stats_service(tmp_path) as service:
        async with service.quota_scope("7", "8"):
            blocked = asyncio.create_task(service.admin_set_balance("7", 2, False))
            cancelled = asyncio.create_task(service.admin_set_balance("8", 2, True))
            await asyncio.sleep(0)
            assert not blocked.done()
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert len(service._quota_locks) == 2
        await blocked
        assert service._quota_locks == {}


@pytest.mark.asyncio
async def test_shutdown_waits_for_admitted_generation_and_flushes_it(tmp_path):
    kv = MemoryKV({})
    service = StatsService(tmp_path, {}, kv)
    await service.initialize()
    async with service.quota_scope("7", "8"):
        shutdown = asyncio.create_task(service.shutdown())
        await asyncio.sleep(0)
        assert not shutdown.done()
        await service.record_success("7", "8", 3, 4)
    await shutdown
    assert kv.value["user_counts"]["7"] == 3
    assert kv.value["group_counts"]["8"] == 4
    assert service._auto_save_task.done()


def context(**changes):
    values = {
        "user_id": "7",
        "group_id": "8",
        "is_admin": False,
        "user_balance": 10,
        "group_balance": 10,
        "user_blacklist": [],
        "group_blacklist": [],
        "user_whitelist": [],
        "group_whitelist": [],
        "enable_user_limit": True,
        "enable_group_limit": True,
    }
    values.update(changes)
    return QuotaContext(**values)


@pytest.mark.parametrize(
    "changes, allowed, balances, charged",
    [
        ({}, True, (10, 8), 2),
        ({"group_balance": 1}, True, (8, 1), 2),
        ({"enable_user_limit": False}, True, (10, 8), 2),
        ({"enable_user_limit": False, "group_balance": 0}, False, (10, 0), 0),
        ({"enable_user_limit": False, "group_id": None}, False, (10, 10), 0),
        ({"enable_user_limit": False, "enable_group_limit": False}, True, (10, 10), 0),
        ({"is_admin": True, "user_blacklist": ["7"]}, True, (10, 10), 0),
        ({"user_blacklist": ["7"]}, False, (10, 10), 0),
    ],
)
def test_quota_enabled_accounts_and_group_priority(changes, allowed, balances, charged):
    ctx = context(**changes)
    transaction = QuotaTransaction()
    assert transaction.check_permission(ctx, 2) is allowed
    assert transaction.commit(ctx) == balances
    assert transaction.commit(ctx) == balances
    assert transaction.real_cost == charged


def test_reusing_quota_transaction_does_not_keep_admin_or_committed_state():
    transaction = QuotaTransaction()
    assert transaction.check_permission(context(is_admin=True), 2)
    assert transaction.commit(context(is_admin=True)) == (10, 10)
    assert not transaction.check_permission(context(user_blacklist=["7"]), 2)
    assert transaction.commit(context(user_blacklist=["7"])) == (10, 10)
    assert not transaction.is_free
    assert transaction.check_permission(context(), 2)
    assert transaction.commit(context()) == (10, 8)
