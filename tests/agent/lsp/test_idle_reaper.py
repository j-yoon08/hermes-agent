"""Behavior tests for periodic cleanup of idle LSP clients."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from agent.lsp.manager import LSPService


@pytest.mark.asyncio
async def test_reap_idle_clients_shuts_down_only_stale_clients():
    service = LSPService(
        enabled=False,
        wait_mode="document",
        wait_timeout=2.0,
        install_strategy="manual",
        idle_timeout=10.0,
    )
    stale = AsyncMock()
    fresh = AsyncMock()
    stale_key = ("pyright", "/workspace/stale")
    fresh_key = ("pyright", "/workspace/fresh")
    service._clients = {stale_key: stale, fresh_key: fresh}
    service._last_used = {stale_key: 80.0, fresh_key: 95.0}

    reaped = await service._reap_idle_clients_async(now=100.0)

    assert reaped == 1
    assert stale_key not in service._clients
    assert stale_key not in service._last_used
    assert service._clients[fresh_key] is fresh
    stale.shutdown.assert_awaited_once_with()
    fresh.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_idle_reaper_runs_on_daily_cadence(monkeypatch):
    service = LSPService(
        enabled=False,
        wait_mode="document",
        wait_timeout=2.0,
        install_strategy="manual",
    )
    sleep_delays = []

    async def fake_sleep(delay):
        sleep_delays.append(delay)
        if len(sleep_delays) > 1:
            raise asyncio.CancelledError

    reap = AsyncMock(return_value=0)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(service, "_reap_idle_clients_async", reap)

    with pytest.raises(asyncio.CancelledError):
        await service._idle_reaper_loop()

    assert sleep_delays[0] == 24 * 60 * 60
    reap.assert_awaited_once_with()
