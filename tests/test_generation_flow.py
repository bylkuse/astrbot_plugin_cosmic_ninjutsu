import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from plugin.domain import (
    APIErrorType,
    ApiType,
    ConnectionPreset,
    GenerationConfig,
    GenResult,
    PromptResolver,
)
from plugin.handlers.workflow import WorkflowHandler
from plugin.services.generation import GenerationService
from plugin.services.stats import StatsService
from plugin.utils import CommandParser, Ok


class KV:
    def __init__(self):
        self.values = {}

    async def get_kv_data(self, key, default=None):
        return self.values.get(key, default)

    async def put_kv_data(self, key, value):
        self.values[key] = value


@pytest.mark.parametrize(
    "argument",
    [
        '--params {"quality":"high", "nested":{"seed":7,"text":"a b"}}',
        """--params '{"quality":"high", "nested":{"seed":7,"text":"a b"}}' """.strip(),
        '--params={"quality":"high", "nested":{"seed":7,"text":"a b"}}',
    ],
)
def test_json_parameters_preserve_quotes_and_nested_values(argument):
    parsed = CommandParser.parse("/lmt a cat " + argument, ["/"], {"lmt"})
    handler = WorkflowHandler.__new__(WorkflowHandler)
    handler.cfg = SimpleNamespace(_astr_config={"Connection_Config": {"timeout": 91}})
    config = handler._build_generation_config(parsed.clean_text, parsed)
    assert config.extra_params == {"quality": "high", "nested": {"seed": 7, "text": "a b"}}
    assert config.prompt == "a cat"
    assert config.timeout == 91


@pytest.mark.parametrize(
    "argument", ["--params []", "--params true", "--to", "--to -1", "--steps", "--ar"]
)
def test_bad_generation_arguments_fail_before_network(argument):
    parsed = CommandParser.parse("/lmt cat " + argument, ["/"], {"lmt"})
    handler = WorkflowHandler.__new__(WorkflowHandler)
    handler.cfg = SimpleNamespace(_astr_config={})
    with pytest.raises((ValueError, TypeError)):
        handler._build_generation_config("cat", parsed)


def test_quoted_reply_does_not_hide_command_or_use_reply_at_as_target():
    plain = type("Plain", (), {})()
    plain.text = " /lmt kitten --ar 1:1"
    event = SimpleNamespace(
        message_str="@someone(10000) /lmt kitten --ar 1:1",
        message_obj=SimpleNamespace(message=[SimpleNamespace(), plain]),
    )
    assert CommandParser.extract_event_text(event) == "/lmt kitten --ar 1:1"


def test_random_variables_support_negative_bounds_and_limit_allocations():
    resolver = PromptResolver()
    assert resolver.resolve("%rn:-2--2%", {}, {}) == "-2"
    assert resolver.resolve("%rl:1000000000%", {}, {}) == "%rl:1000000000%"


@pytest.mark.asyncio
async def test_concurrent_generations_do_not_overspend(tmp_path):
    stats = StatsService(
        tmp_path,
        {"Permission_Config": {"enable_user_limit": True, "enable_rate_limit": False}},
        kv_store=KV(),
    )
    await stats.initialize()
    await stats.admin_set_balance("u", 1, False)
    preset = ConnectionPreset("test", ApiType.OPENAI_IMAGES, "https://example.com", "image")
    config = SimpleNamespace(get_active_preset=lambda: preset, is_debug_mode=lambda: False)
    calls = []

    async def generate(request):
        calls.append(request)
        await asyncio.sleep(0)
        return Ok(GenResult(images=[b"image"]))

    service = GenerationService(
        SimpleNamespace(generate=generate, get_request_cost=AsyncMock(return_value=1)),
        config,
        stats,
    )
    try:
        results = await asyncio.gather(
            *[
                service.generate_image({"user_id": "u"}, GenerationConfig("cat"), [])
                for _ in range(2)
            ]
        )
        assert len(calls) == 1
        assert sum(result.is_ok() for result in results) == 1
        assert stats.user_counts["u"] == 0
        assert (
            next(result.error for result in results if result.is_err()).error_type
            == APIErrorType.QUOTA_EXHAUSTED
        )
    finally:
        await stats.shutdown()


@pytest.mark.asyncio
async def test_failed_generation_does_not_charge_and_rate_limit_is_active(tmp_path):
    stats = StatsService(
        tmp_path,
        {
            "Permission_Config": {
                "enable_user_limit": True,
                "enable_rate_limit": True,
                "max_requests_per_group": 1,
            }
        },
        kv_store=KV(),
    )
    await stats.initialize()
    await stats.admin_set_balance("u", 2, False)
    preset = ConnectionPreset("test", ApiType.OPENAI_IMAGES, "https://example.com", "image")
    config = SimpleNamespace(get_active_preset=lambda: preset, is_debug_mode=lambda: False)
    calls = []

    async def generate(request):
        calls.append(request)
        return Ok(GenResult(images=[]))

    service = GenerationService(
        SimpleNamespace(generate=generate, get_request_cost=AsyncMock(return_value=1)),
        config,
        stats,
    )
    try:
        first = await service.generate_image(
            {"user_id": "u", "group_id": "g"}, GenerationConfig("cat"), []
        )
        second = await service.generate_image(
            {"user_id": "u", "group_id": "g"}, GenerationConfig("cat"), []
        )
        assert first.is_err()
        assert second.error.error_type == APIErrorType.RATE_LIMIT
        assert len(calls) == 1
        assert stats.user_counts["u"] == 2
    finally:
        await stats.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_active", [False, True])
async def test_generation_result_keeps_connection_used_when_active_changes(tmp_path, delete_active):
    stats = StatsService(tmp_path, {}, kv_store=KV())
    await stats.initialize()
    original = ConnectionPreset("original", ApiType.OPENAI_IMAGES, "https://first.example", "first")
    replacement = ConnectionPreset("other", ApiType.OPENAI_IMAGES, "https://other.example", "other")
    active = {"preset": original}
    started = asyncio.Event()
    release = asyncio.Event()

    async def generate(request):
        assert request.preset is original
        started.set()
        await release.wait()
        return Ok(GenResult(images=[b"image"], model_name=request.preset.model))

    config = SimpleNamespace(
        get_active_preset=lambda: active["preset"], is_debug_mode=lambda: False
    )
    service = GenerationService(
        SimpleNamespace(generate=generate, get_request_cost=AsyncMock(return_value=1)),
        config,
        stats,
    )
    try:
        generation = asyncio.create_task(
            service.generate_image({"user_id": "u"}, GenerationConfig("cat"), [])
        )
        await started.wait()
        active["preset"] = None if delete_active else replacement
        release.set()
        result = (await generation).unwrap()
        assert result.connection_preset is original
        assert result.connection_preset.name == "original"
        assert result.connection_preset.model == "first"
        assert result.model_name == "first"
        assert result.actual_cost == 0
    finally:
        await stats.shutdown()


@pytest.mark.asyncio
async def test_generated_image_survives_kv_failure_and_pending_charge_is_retried(tmp_path):
    kv = KV()
    stats = StatsService(
        tmp_path,
        {"Permission_Config": {"enable_user_limit": True, "enable_rate_limit": False}},
        kv_store=kv,
    )
    await stats.initialize()
    await stats.admin_set_balance("u", 2, False)
    preset = ConnectionPreset("test", ApiType.OPENAI_IMAGES, "https://example.com", "image")
    config = SimpleNamespace(get_active_preset=lambda: preset, is_debug_mode=lambda: False)
    manager = SimpleNamespace(
        generate=AsyncMock(return_value=Ok(GenResult(images=[b"image"]))),
        get_request_cost=AsyncMock(return_value=1),
    )
    service = GenerationService(manager, config, stats)
    original_write = kv.put_kv_data
    kv.put_kv_data = AsyncMock(side_effect=OSError("storage unavailable"))
    try:
        outcome = await service.generate_image({"user_id": "u"}, GenerationConfig("cat"), [])
        assert outcome.is_ok()
        result = outcome.unwrap()
        assert result.images == [b"image"]
        assert result.storage_warning
        assert result.actual_cost == 1
        assert result.connection_preset is preset
        assert stats.user_counts["u"] == 1
        assert stats.daily_stats["users"] == {"u": 1}
        assert kv.values[StatsService.STORAGE_KEY]["user_counts"]["u"] == 2

        kv.put_kv_data = original_write
        await stats.flush()
        assert kv.values[StatsService.STORAGE_KEY]["user_counts"]["u"] == 1
        assert kv.values[StatsService.STORAGE_KEY]["daily_stats"]["users"] == {"u": 1}
    finally:
        kv.put_kv_data = original_write
        await stats.shutdown()
