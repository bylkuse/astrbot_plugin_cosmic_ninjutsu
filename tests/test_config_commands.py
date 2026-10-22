"""Contracts for legacy configuration migration and management command compatibility."""

import asyncio
import copy
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot.api import AstrBotConfig
from plugin.domain import ApiType
from plugin.handlers.management import ManagementHandler
from plugin.services.config import ConfigService


def run(awaitable):
    return asyncio.run(awaitable)


def connection(name="Images", **values):
    return {
        "name": name,
        "api_type": "openai_images",
        "api_url": "https://gateway.example/v1",
        "model": "gpt-image-2.5",
        "api_keys": ["test-key"],
        **values,
    }


def service(entries, active="Images"):
    config = AstrBotConfig(
        {
            "Connection_Config": {"connection_presets": entries, "current_preset_name": active},
            "Generation_Config": {"prompt_list": ["foo:bar"], "optimizer_presets": []},
        }
    )
    context = SimpleNamespace(get_config=lambda: {"wake_prefix": "/"})
    return ConfigService(config, context), config


def test_legacy_migration_preserves_fields_and_typed_values():
    legacy = connection(
        stream=False,
        extra_body='{"seed": 42, "custom": {"enabled": true}}',
        future_option={"nested": [1, 2]},
    )
    cfg, saved = service([json.dumps(legacy)])
    run(cfg.migrate_legacy_connections())
    entry = saved["Connection_Config"]["connection_presets"][0]
    assert entry["__template_key"] == "openai_images"
    assert entry["stream"] == "off"
    assert entry["extra_body"] == {"seed": 42, "custom": {"enabled": True}}
    assert entry["future_option"] == legacy["future_option"]
    assert getattr(saved, "saved", 0) == 1
    reloaded, _ = service([entry])
    assert reloaded.get_active_preset().stream is False
    assert reloaded.get_active_preset().api_type is ApiType.OPENAI_IMAGES


def test_template_key_infers_protocol_and_preserves_keys():
    entry = connection(stream="auto", api_keys=[" a ", "a", "b"])
    entry.pop("api_type")
    entry["__template_key"] = "openai_images"
    cfg, _ = service([entry])
    assert cfg.get_active_preset().api_keys == ["a", "b"]
    assert cfg.get_active_preset().stream is None


def test_invalid_entries_are_retained_and_block_automatic_migration():
    valid = json.dumps(connection())
    broken = "{ invalid-json"
    unknown = connection("Future", api_type="future_protocol")
    cfg, saved = service([valid, broken, unknown])
    run(cfg.migrate_legacy_connections())
    assert saved["Connection_Config"]["connection_presets"] == [valid, broken, unknown]
    assert not getattr(saved, "saved", 0)
    run(cfg.update_prompt("hello", "world"))
    result = saved["Connection_Config"]["connection_presets"]
    assert result[1:] == [broken, unknown]
    assert result[0]["__template_key"] == "openai_images"


def test_invalid_update_does_not_mutate_existing_connection():
    cfg, saved = service([connection()])
    original = cfg.get_active_preset()
    before = copy.deepcopy(saved)
    with pytest.raises(ValueError):
        run(cfg.update_connection(replace(original, api_base="ftp://invalid.example")))
    assert cfg.get_active_preset() is original
    assert saved == before


def test_malformed_connection_container_is_not_overwritten_by_prompt_save():
    malformed = {"future_format": [connection()]}
    cfg, saved = service(malformed)
    run(cfg.update_prompt("hello", "world"))
    assert saved["Connection_Config"]["connection_presets"] == malformed
    with pytest.raises(ValueError):
        run(cfg.update_connection(ConfigService.connection_from_dict(connection())))
    assert not cfg.connections


def test_duplicate_names_do_not_reappear_after_rename_or_deletion():
    duplicate = connection(api_type="future_protocol", future_data={"preserve": True})
    cfg, saved = service([connection(), json.dumps(duplicate), {"name": 42}])
    assert run(cfg.rename_connection("Images", "Renamed"))
    entries = saved["Connection_Config"]["connection_presets"]
    reloaded, _ = service(entries, active="Renamed")
    assert "Images" not in reloaded.connections
    retained = json.loads(entries[1])
    assert retained["name"] == "Renamed"
    assert retained["future_data"] == {"preserve": True}
    assert run(cfg.delete_connection("Renamed"))
    entries = saved["Connection_Config"]["connection_presets"]
    assert entries == [{"name": 42}]


def test_schema_presets_are_typed_without_credentials():
    schema = json.loads(
        (Path(__file__).parents[1] / "_conf_schema.json").read_text(encoding="utf-8")
    )
    field = schema["Connection_Config"]["items"]["connection_presets"]
    assert field["type"] == "template_list"
    expected_models = {
        "grok-imagine-image-2.0",
        "gpt-image-2.5",
        "z-image-turbo",
        "imagen-4",
        "nai-diffusion-4-5-full",
        "FLUX.2-dev",
        "seedream-5.0-lite",
    }
    assert expected_models <= {entry["model"] for entry in field["default"]}
    for entry in field["default"]:
        assert entry["__template_key"] in field["templates"]
        assert not entry["api_keys"]
        ConfigService.connection_from_dict(entry)
    for template in field["templates"].values():
        assert template["display_item"] == "name"
        assert template["items"]["api_keys"]["secret"] is True
        assert template["items"]["extra_body"]["type"] == "dict"


class FakeAdapter:
    def __init__(self, event):
        self.event = event
        self.message_str = event.message_str

    async def send_text(self, text):
        self.event.messages.append(text)
        return None

    async def send_text_as_nodes(self, lines, **kwargs):
        self.event.messages.append("\n".join(lines))

    async def recall_message(self, message_id):
        pass


def handler(monkeypatch, cfg):
    monkeypatch.setattr("plugin.handlers.management.PlatformAdapter", FakeAdapter)
    return ManagementHandler(cfg, None, SimpleNamespace(), None, ["admin"])


def event(text, sender="admin"):
    return SimpleNamespace(message_str=text, messages=[], get_sender_id=lambda: sender)


def test_connection_json_parameters_and_invalid_updates(monkeypatch):
    cfg, _ = service([connection()])
    commands = handler(monkeypatch, cfg)
    request = event('/lmc Images extra_body {"quality": "high", "nested": {"steps": 12}}')
    run(commands.handle_connection_cmd(request))
    assert cfg.get_active_preset().extra_config["extra_body"] == {
        "quality": "high",
        "nested": {"steps": 12},
    }
    request = event("/lmc Images param seed 42")
    run(commands.handle_connection_cmd(request))
    assert cfg.get_active_preset().extra_config["extra_body"]["seed"] == 42
    request = event("/lmc Images param seed --del")
    run(commands.handle_connection_cmd(request))
    assert "seed" not in cfg.get_active_preset().extra_config["extra_body"]
    request = event("/lmc Images extra_body [1,2]")
    before = copy.deepcopy(cfg.get_active_preset().extra_config)
    run(commands.handle_connection_cmd(request))
    assert cfg.get_active_preset().extra_config == before
    assert "参数无效" in request.messages[-1]


def test_add_json_duplicate_and_switch_permissions(monkeypatch):
    cfg, _ = service([connection()])
    commands = handler(monkeypatch, cfg)
    request = event("/lmc add " + json.dumps(connection("Second")))
    run(commands.handle_connection_cmd(request))
    assert "Second" in cfg.connections
    request = event("/lmc add " + json.dumps(connection("Images", model="unexpected")))
    run(commands.handle_connection_cmd(request))
    assert cfg.connections["Images"].model == "gpt-image-2.5"
    request = event("/lmc to Second", sender="member")
    run(commands.handle_connection_cmd(request))
    assert cfg.active_preset_name == "Images"
    assert "管理员" in request.messages[-1]
    run(commands.handle_connection_cmd(event("/lmc to Second")))
    assert cfg.active_preset_name == "Second"


def test_key_commands_accept_both_target_positions_and_never_echo_duplicate(monkeypatch):
    cfg, _ = service([connection()])
    commands = handler(monkeypatch, cfg)
    run(commands.handle_key_cmd(event("/lmk Images add first,second third")))
    assert cfg.get_active_preset().api_keys == ["test-key", "first", "second", "third"]
    run(commands.handle_key_cmd(event("/lmk del Images 2")))
    assert cfg.get_active_preset().api_keys == ["test-key", "second", "third"]
    run(commands.handle_key_cmd(event("/lmk Images del 2")))
    assert cfg.get_active_preset().api_keys == ["test-key", "third"]
    request = event("/lmk Images add test-key")
    run(commands.handle_key_cmd(request))
    assert "test-key" not in "\n".join(request.messages)
    assert "已存在" in request.messages[-1]


@pytest.mark.parametrize(
    "text",
    [
        "/lmk Misspelled add new-key",
        "/lmk del Misspelled 1",
        "/lmk list Misspelled",
    ],
)
def test_explicit_unknown_key_target_never_changes_active_preset(monkeypatch, text):
    cfg, saved = service([connection()])
    commands = handler(monkeypatch, cfg)
    request = event(text)
    before = copy.deepcopy(saved)
    run(commands.handle_key_cmd(request))
    assert cfg.get_active_preset().api_keys == ["test-key"]
    assert saved == before
    assert "不存在" in request.messages[-1]


@pytest.mark.parametrize(
    "raw, expected",
    [
        ('"123"', "123"),
        ('"true"', "true"),
        ('"null"', "null"),
        ('"a b"', "a b"),
        ("'\"123\"'", "123"),
        ("123", 123),
        ("true", True),
        ("null", None),
        ('{"nested": [true, "12"]}', {"nested": [True, "12"]}),
        ("high", "high"),
    ],
)
def test_parameter_values_preserve_scalar_json_types(monkeypatch, raw, expected):
    cfg, _ = service([connection("Images two")], active="Images two")
    commands = handler(monkeypatch, cfg)
    request = event(f'/lmc "Images two" param custom {raw}')
    run(commands.handle_connection_cmd(request))
    value = cfg.get_active_preset().extra_config["extra_body"]["custom"]
    assert value == expected
    assert type(value) is type(expected)


def test_active_key_add_keeps_legacy_multiple_positionals(monkeypatch):
    cfg, _ = service([connection()])
    commands = handler(monkeypatch, cfg)
    run(commands.handle_key_cmd(event("/lmk add first second")))
    assert cfg.get_active_preset().api_keys == ["test-key", "first", "second"]
