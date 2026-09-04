"""Tests for Telegram proactive context rollover."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.config import GatewayConfig, Platform, SessionResetPolicy
from gateway.run import GatewayRunner
from gateway.session import SessionEntry, SessionSource, SessionStore


def _source() -> SessionSource:
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="12345",
        chat_type="dm",
        user_id="12345",
        user_name="owner",
    )


def _entry(session_id: str = "parent") -> SessionEntry:
    now = datetime.now()
    source = _source()
    return SessionEntry(
        session_key="agent:main:telegram:dm:12345",
        session_id=session_id,
        created_at=now,
        updated_at=now,
        origin=source,
        platform=Platform.TELEGRAM,
        chat_type="dm",
    )


def _store(tmp_path, db: MagicMock) -> SessionStore:
    config = GatewayConfig(
        default_reset_policy=SessionResetPolicy(mode="none")
    )
    with patch("gateway.session.SessionStore._ensure_loaded"):
        store = SessionStore(tmp_path, config)
    store._db = db
    store._loaded = True
    store._write_sessions_json = False
    return store


def test_adopt_compression_child_is_compare_and_swap(tmp_path) -> None:
    db = MagicMock()
    db.get_session.return_value = {
        "id": "child",
        "parent_session_id": "parent",
        "end_reason": None,
    }
    store = _store(tmp_path, db)
    entry = _entry()
    store._entries[entry.session_key] = entry
    writes_under_lock: list[bool] = []
    db.replace_gateway_routing_entries.side_effect = (
        lambda *_args, **_kwargs: writes_under_lock.append(store._lock.locked())
    )

    adopted = store.adopt_compression_child(
        entry.session_key,
        "parent",
        "child",
    )

    assert adopted is entry
    assert entry.session_id == "child"
    assert entry.last_prompt_tokens == 0
    assert writes_under_lock == [False]
    db.replace_gateway_routing_entries.assert_called_once()
    db.end_session.assert_not_called()
    db.reopen_session.assert_not_called()


def test_adopt_compression_child_never_overwrites_newer_routing(tmp_path) -> None:
    db = MagicMock()
    db.get_session.return_value = {
        "id": "child",
        "parent_session_id": "parent",
        "end_reason": None,
    }
    store = _store(tmp_path, db)
    entry = _entry("newer-session")
    store._entries[entry.session_key] = entry

    adopted = store.adopt_compression_child(
        entry.session_key,
        "parent",
        "child",
    )

    assert adopted is None
    assert entry.session_id == "newer-session"
    db.replace_gateway_routing_entries.assert_not_called()


def test_rollover_settings_are_validated_and_platform_scoped() -> None:
    settings = GatewayRunner._proactive_rollover_settings(
        {
            "compression": {
                "proactive_rollover": "yes",
                "rollover_threshold": 2,
                "rollover_after_turn": True,
                "rollover_idle_minutes": "360",
                "rollover_notify": True,
                "rollover_platforms": "telegram, discord",
                "hygiene_hard_message_limit": "400",
            }
        }
    )

    assert settings["enabled"] is True
    assert settings["threshold"] == 0.95
    assert settings["idle_minutes"] == 360
    assert settings["platforms"] == {"telegram", "discord"}
    assert settings["hard_message_limit"] == 400
    assert GatewayRunner._proactive_rollover_platform_allowed(
        _source(), settings
    )


@pytest.mark.asyncio
async def test_proactive_rollover_rewrites_child_before_publishing() -> None:
    parent_id = "parent"
    child_id = "child"
    session_entry = _entry(parent_id)
    events: list[str] = []

    async_store = MagicMock()
    async_store.peek_session_id = AsyncMock(return_value=parent_id)
    async_store.load_transcript = AsyncMock(
        return_value=[
            {"role": "user" if i % 2 == 0 else "assistant", "content": str(i)}
            for i in range(14)
        ]
    )
    async_store.lookup_by_session_id = AsyncMock(return_value=session_entry)

    async def _rewrite(*_args, **_kwargs):
        events.append("rewrite")

    async def _adopt(*_args, **_kwargs):
        events.append("adopt")
        session_entry.session_id = child_id
        return session_entry

    async_store.rewrite_transcript = AsyncMock(side_effect=_rewrite)
    async_store.adopt_compression_child = AsyncMock(side_effect=_adopt)

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._draining = False
    runner._running_agents = {}
    runner._pending_approvals = {}
    runner.session_store = SimpleNamespace(_has_active_processes_fn=None)
    async_store._store = runner.session_store
    runner._async_session_store = async_store
    runner._session_db = MagicMock()
    runner._resolve_session_agent_runtime = MagicMock(
        return_value=(
            "gpt-5.6-sol",
            {
                "provider": "openai-codex",
                "base_url": "https://chatgpt.com/backend-api/codex",
                "api_key": "test-token",
            },
        )
    )
    runner._sync_telegram_topic_binding = MagicMock()
    runner._evict_cached_agent = MagicMock()
    runner._refresh_agent_cache_message_count = AsyncMock()
    runner._cleanup_agent_resources_off_loop = AsyncMock()
    runner.hooks = SimpleNamespace(emit=AsyncMock())
    adapter = SimpleNamespace(send=AsyncMock())
    runner._adapter_for_source = MagicMock(return_value=adapter)
    runner._thread_metadata_for_source = MagicMock(return_value=None)

    async def _run_sync(fn, *args):
        return fn(*args)

    runner._run_in_executor_with_context = _run_sync

    class _FakeAgent:
        def __init__(self, **kwargs):
            self.session_id = kwargs["session_id"]
            self.context_compressor = SimpleNamespace(
                compression_count=1,
                _last_compress_aborted=False,
                bind_session_state=lambda *_args: None,
            )
            self._end_session_on_close = True
            self._print_fn = None

        def _compress_context(self, messages, _system, *, approx_tokens):
            assert approx_tokens == 200_000
            self.session_id = child_id
            return messages[:5], "system"

    config = {
        "compression": {
            "proactive_rollover": True,
            "rollover_threshold": 0.65,
            "rollover_after_turn": True,
            "rollover_idle_minutes": 360,
            "rollover_notify": True,
            "rollover_platforms": ["telegram"],
            "hygiene_hard_message_limit": 400,
        }
    }
    with (
        patch("gateway.run._load_gateway_config", return_value=config),
        patch("run_agent.AIAgent", _FakeAgent),
    ):
        completed = await runner._proactive_rollover_session(
            session_key=session_entry.session_key,
            source=session_entry.origin,
            expected_session_id=parent_id,
            trigger="threshold",
            prompt_tokens=200_000,
            context_length=272_000,
        )

    assert completed is True
    assert events == ["rewrite", "adopt"]
    async_store.rewrite_transcript.assert_awaited_once_with(
        child_id,
        async_store.load_transcript.return_value[:5],
    )
    async_store.adopt_compression_child.assert_awaited_once_with(
        session_entry.session_key,
        parent_id,
        child_id,
    )
    runner._evict_cached_agent.assert_called_once_with(session_entry.session_key)
    adapter.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_proactive_rollover_below_threshold_is_noop() -> None:
    session_entry = _entry("parent")
    async_store = MagicMock()
    async_store.peek_session_id = AsyncMock(return_value="parent")
    async_store.load_transcript = AsyncMock(
        return_value=[
            {"role": "user" if i % 2 == 0 else "assistant", "content": str(i)}
            for i in range(10)
        ]
    )

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._draining = False
    runner._running_agents = {}
    runner._pending_approvals = {}
    runner.session_store = SimpleNamespace(_has_active_processes_fn=None)
    async_store._store = runner.session_store
    runner._async_session_store = async_store
    runner._resolve_session_agent_runtime = MagicMock(
        return_value=("gpt-5.6-sol", {"provider": "openai-codex"})
    )

    config = {
        "compression": {
            "proactive_rollover": True,
            "rollover_threshold": 0.65,
            "rollover_platforms": ["telegram"],
        }
    }
    with patch("gateway.run._load_gateway_config", return_value=config):
        completed = await runner._proactive_rollover_session(
            session_key=session_entry.session_key,
            source=session_entry.origin,
            expected_session_id="parent",
            trigger="threshold",
            prompt_tokens=100_000,
            context_length=272_000,
        )

    assert completed is False
    async_store.rewrite_transcript.assert_not_called()
