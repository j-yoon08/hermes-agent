"""Tests for the Personal AI-native gateway router plugin.

The plugin is intentionally conservative: it should only consume Telegram DM
messages from authorized users when the local conversation router both classifies
and successfully executes a capture/status route. Everything else must fall
through to the normal Hermes agent flow.
"""

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from gateway.config import Platform
from gateway.platforms.base import MessageEvent
from gateway.session import SessionSource


def _load_plugin():
    repo_root = Path(__file__).resolve().parents[2]
    plugin_dir = repo_root / "plugins" / "personal-ai-native-router"
    spec = importlib.util.spec_from_file_location(
        "hermes_plugins.personal_ai_native_router",
        plugin_dir / "__init__.py",
        submodule_search_locations=[str(plugin_dir)],
    )
    if "hermes_plugins" not in sys.modules:
        ns = types.ModuleType("hermes_plugins")
        ns.__path__ = []
        sys.modules["hermes_plugins"] = ns
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "hermes_plugins.personal_ai_native_router"
    mod.__path__ = [str(plugin_dir)]
    sys.modules["hermes_plugins.personal_ai_native_router"] = mod
    spec.loader.exec_module(mod)
    return mod


def _event(text="정보보안기사 완료", *, platform=Platform.TELEGRAM, chat_type="dm"):
    return MessageEvent(
        text=text,
        message_id="m1",
        source=SessionSource(
            platform=platform,
            user_id="u1",
            chat_id="c1",
            user_name="jongyun",
            chat_type=chat_type,
        ),
    )


def _gateway(*, authorized=True):
    return SimpleNamespace(
        _is_user_authorized=lambda source: authorized,
        adapters={Platform.TELEGRAM: SimpleNamespace(send=lambda *a, **k: None)},
    )


def test_consumes_authorized_telegram_dm_when_status_execute_succeeds(monkeypatch):
    plugin = _load_plugin()
    acks = []

    monkeypatch.setattr(
        plugin,
        "_run_router",
        lambda text, execute, no_refresh, timeout: {
            "route": "status",
            "confidence": 0.9,
            "executed": {"ok": True, "stdout_json": {"updated": True}},
        },
    )
    monkeypatch.setattr(plugin, "_schedule_ack", lambda gateway, event, message: acks.append(message))

    result = plugin.handle_pre_gateway_dispatch(
        event=_event("정보보안기사 완료"),
        gateway=_gateway(authorized=True),
        session_store=None,
    )

    assert result == {"action": "skip", "reason": "personal_ai_native_router_status"}
    assert acks and "상태" in acks[0]


def test_consumes_authorized_telegram_dm_when_capture_execute_succeeds(monkeypatch):
    plugin = _load_plugin()
    acks = []

    monkeypatch.setattr(
        plugin,
        "_run_router",
        lambda text, execute, no_refresh, timeout: {
            "route": "capture",
            "confidence": 0.92,
            "executed": {"ok": True, "stdout_json": {"captured": True}},
        },
    )
    monkeypatch.setattr(plugin, "_schedule_ack", lambda gateway, event, message: acks.append(message))

    result = plugin.handle_pre_gateway_dispatch(
        event=_event("이 링크 나중에 정리해줘 https://example.com"),
        gateway=_gateway(authorized=True),
        session_store=None,
    )

    assert result == {"action": "skip", "reason": "personal_ai_native_router_capture"}
    assert acks and "저장" in acks[0]


def test_ignore_route_falls_through_without_ack(monkeypatch):
    plugin = _load_plugin()
    calls = []
    acks = []

    def fake_router(text, execute, no_refresh, timeout):
        calls.append((text, execute, no_refresh, timeout))
        return {"route": "ignore", "confidence": 0.98, "executed": {"ok": True, "skipped": True}}

    monkeypatch.setattr(plugin, "_run_router", fake_router)
    monkeypatch.setattr(plugin, "_schedule_ack", lambda gateway, event, message: acks.append(message))

    result = plugin.handle_pre_gateway_dispatch(
        event=_event("계속 진행해"),
        gateway=_gateway(authorized=True),
        session_store=None,
    )

    assert result == {"action": "allow"}
    assert calls
    assert not acks


def test_unauthorized_message_falls_through_without_running_router(monkeypatch):
    plugin = _load_plugin()
    calls = []
    monkeypatch.setattr(plugin, "_run_router", lambda *a, **k: calls.append(True))

    result = plugin.handle_pre_gateway_dispatch(
        event=_event("정보보안기사 완료"),
        gateway=_gateway(authorized=False),
        session_store=None,
    )

    assert result == {"action": "allow"}
    assert calls == []


def test_non_telegram_group_or_slash_command_falls_through(monkeypatch):
    plugin = _load_plugin()
    calls = []
    monkeypatch.setattr(plugin, "_run_router", lambda *a, **k: calls.append(True))

    assert plugin.handle_pre_gateway_dispatch(
        event=_event("정보보안기사 완료", platform=Platform.DISCORD),
        gateway=_gateway(authorized=True),
        session_store=None,
    ) == {"action": "allow"}
    assert plugin.handle_pre_gateway_dispatch(
        event=_event("정보보안기사 완료", chat_type="group"),
        gateway=_gateway(authorized=True),
        session_store=None,
    ) == {"action": "allow"}
    assert plugin.handle_pre_gateway_dispatch(
        event=_event("/new"),
        gateway=_gateway(authorized=True),
        session_store=None,
    ) == {"action": "allow"}
    assert calls == []


def test_failed_execute_falls_through_without_ack(monkeypatch):
    plugin = _load_plugin()
    acks = []
    monkeypatch.setattr(
        plugin,
        "_run_router",
        lambda text, execute, no_refresh, timeout: {
            "route": "status",
            "confidence": 0.9,
            "executed": {"ok": False, "error": "boom"},
        },
    )
    monkeypatch.setattr(plugin, "_schedule_ack", lambda gateway, event, message: acks.append(message))

    result = plugin.handle_pre_gateway_dispatch(
        event=_event("정보보안기사 완료"),
        gateway=_gateway(authorized=True),
        session_store=None,
    )

    assert result == {"action": "allow"}
    assert not acks
