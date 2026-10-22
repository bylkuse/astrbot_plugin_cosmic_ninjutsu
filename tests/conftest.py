"""Small AstrBot doubles keep contract tests runnable without a bot process."""

import logging
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
plugin = types.ModuleType("plugin")
plugin.__path__ = [str(ROOT)]
sys.modules.setdefault("plugin", plugin)


def module(name, **attrs):
    value = types.ModuleType(name)
    value.__dict__.update(attrs)
    sys.modules[name] = value
    return value


class Component:
    def __init__(self, *args, **kwargs):
        self.__dict__.update(kwargs)
        if args:
            self.text = args[0]

    @classmethod
    def fromBytes(cls, value):
        return cls(data=value)


class AstrBotConfig(dict):
    def save_config(self):
        self.saved = getattr(self, "saved", 0) + 1


class Star:
    def __init__(self, context):
        self.context = context


class Filter:
    EventMessageType = types.SimpleNamespace(ALL="all")

    def __getattr__(self, name):
        return lambda *args, **kwargs: lambda function: function


module("astrbot")
module("astrbot.api", logger=logging.getLogger("test.astrbot"), AstrBotConfig=AstrBotConfig)
components = {
    name: type(name, (Component,), {})
    for name in ("At", "Image", "Reply", "Plain", "Node", "Nodes")
}
module("astrbot.api.platform", AstrMessageEvent=type("AstrMessageEvent", (), {}), **components)
module(
    "astrbot.api.event",
    AstrMessageEvent=type("AstrMessageEvent", (), {}),
    MessageChain=Component,
    filter=Filter(),
)
module(
    "astrbot.api.star",
    Context=type("Context", (), {}),
    Star=Star,
    StarTools=types.SimpleNamespace(get_data_dir=lambda: ROOT),
)
module(
    "astrbot.api.util",
    SessionController=Component,
    session_waiter=lambda *args, **kwargs: lambda function: function,
)
