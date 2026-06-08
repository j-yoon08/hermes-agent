"""Personal AI-native gateway router plugin.

This plugin connects authorized Telegram DM messages to Jongyun's conservative
``personal_ai_native_conversation_router.py`` helper. It is intentionally narrow:
only clear capture/status intents that execute successfully are consumed. All
ordinary chat, commands, groups, unauthorized senders, and failed executions fall
through to the normal Hermes agent flow.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_KEY = "personal-ai-native-router"
DEFAULT_PLATFORMS = {"telegram"}
ROUTES_TO_CONSUME = {"capture", "status"}
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_MIN_CONFIDENCE = 0.88
MAX_MESSAGE_CHARS = 12000


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))).expanduser()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _enabled_platforms() -> set[str]:
    raw = os.environ.get("HERMES_PERSONAL_AI_NATIVE_ROUTER_PLATFORMS", "")
    if not raw:
        return set(DEFAULT_PLATFORMS)
    values = {part.strip().lower() for part in raw.split(",") if part.strip()}
    return values or set(DEFAULT_PLATFORMS)


def _router_script() -> Path:
    override = os.environ.get("HERMES_PERSONAL_AI_NATIVE_ROUTER_SCRIPT", "").strip()
    if override:
        return Path(override).expanduser()
    return _hermes_home() / "scripts" / "personal_ai_native_conversation_router.py"


def _source_platform_value(source: Any) -> str:
    platform = getattr(source, "platform", None)
    return str(getattr(platform, "value", platform) or "").lower()


def _allow() -> dict[str, str]:
    return {"action": "allow"}


def _is_authorized(gateway: Any, source: Any) -> bool:
    checker = getattr(gateway, "_is_user_authorized", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(source))
    except Exception as exc:  # pragma: no cover - defensive only
        logger.debug("Personal AI-native router auth check failed: %s", exc)
        return False


def _eligible_event(event: Any, gateway: Any) -> bool:
    if event is None or getattr(event, "internal", False):
        return False
    text = (getattr(event, "text", "") or "").strip()
    if not text or len(text) > MAX_MESSAGE_CHARS:
        return False
    if text.startswith("/"):
        return False
    source = getattr(event, "source", None)
    if source is None:
        return False
    if _source_platform_value(source) not in _enabled_platforms():
        return False
    if getattr(source, "chat_type", None) != "dm":
        return False
    return _is_authorized(gateway, source)


def _run_router(
    text: str,
    *,
    execute: bool = True,
    no_refresh: bool = True,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    script = _router_script()
    if not script.exists():
        return {"route": "ignore", "confidence": 0.0, "executed": {"ok": False, "error": f"router not found: {script}"}}

    cmd = [sys.executable or "python3", str(script), "--json"]
    if execute:
        cmd.append("--execute")
    if no_refresh:
        cmd.append("--no-refresh")
    cmd.extend(["--stdin"])

    try:
        proc = subprocess.run(
            cmd,
            input=text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"route": "ignore", "confidence": 0.0, "executed": {"ok": False, "error": "router_timeout"}}
    except Exception as exc:  # pragma: no cover - defensive only
        return {"route": "ignore", "confidence": 0.0, "executed": {"ok": False, "error": f"router_error: {exc}"}}

    stdout = (proc.stdout or "").strip()
    try:
        payload = json.loads(stdout) if stdout else {}
    except json.JSONDecodeError:
        payload = {"route": "ignore", "confidence": 0.0, "executed": {"ok": False, "error": "router_invalid_json"}}
    if proc.returncode != 0:
        payload.setdefault("executed", {"ok": False})
        if isinstance(payload.get("executed"), dict):
            payload["executed"].setdefault("ok", False)
            payload["executed"].setdefault("exit_code", proc.returncode)
    return payload


def _executed_ok(result: dict[str, Any]) -> bool:
    executed = result.get("executed")
    return isinstance(executed, dict) and bool(executed.get("ok"))


def _should_consume(result: dict[str, Any]) -> tuple[bool, str]:
    route = str(result.get("route") or "ignore").lower()
    try:
        confidence = float(result.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    min_confidence = _env_float("HERMES_PERSONAL_AI_NATIVE_ROUTER_MIN_CONFIDENCE", DEFAULT_MIN_CONFIDENCE)
    if route not in ROUTES_TO_CONSUME:
        return False, route
    if confidence < min_confidence:
        return False, route
    if not _executed_ok(result):
        return False, route
    return True, route


def _ack_message(route: str) -> str:
    if route == "capture":
        return "저장했어요. Personal AI-native 큐에 반영했습니다."
    if route == "status":
        return "상태 업데이트했어요. Personal AI-native에 반영했습니다."
    return "Personal AI-native에 반영했습니다."


def _schedule_ack(gateway: Any, event: Any, message: str) -> None:
    source = getattr(event, "source", None)
    platform = getattr(source, "platform", None)
    chat_id = getattr(source, "chat_id", None)
    if platform is None or not chat_id:
        return
    adapter = getattr(gateway, "adapters", {}).get(platform)
    if adapter is None:
        return

    async def _send() -> None:
        try:
            send = getattr(adapter, "send", None)
            if callable(send):
                result = send(chat_id, message)
                if asyncio.iscoroutine(result):
                    await result
        except Exception as exc:  # pragma: no cover - best effort ack
            logger.debug("Personal AI-native router ack send failed: %s", exc)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_send())


def handle_pre_gateway_dispatch(*, event: Any, gateway: Any, session_store: Any = None, **_: Any) -> dict[str, str]:
    del session_store
    if not _env_bool("HERMES_PERSONAL_AI_NATIVE_ROUTER_ENABLED", True):
        return _allow()
    if not _eligible_event(event, gateway):
        return _allow()

    text = (getattr(event, "text", "") or "").strip()
    result = _run_router(
        text,
        execute=True,
        no_refresh=_env_bool("HERMES_PERSONAL_AI_NATIVE_ROUTER_NO_REFRESH", True),
        timeout=_env_float("HERMES_PERSONAL_AI_NATIVE_ROUTER_TIMEOUT", DEFAULT_TIMEOUT_SECONDS),
    )
    consume, route = _should_consume(result)
    if not consume:
        logger.debug(
            "Personal AI-native router allowed message: route=%s confidence=%s executed_ok=%s",
            result.get("route"),
            result.get("confidence"),
            _executed_ok(result),
        )
        return _allow()

    _schedule_ack(gateway, event, _ack_message(route))
    logger.info("Personal AI-native router consumed gateway message: route=%s", route)
    return {"action": "skip", "reason": f"personal_ai_native_router_{route}"}


def register(ctx) -> None:
    """Register the gateway pre-dispatch hook."""
    ctx.register_hook("pre_gateway_dispatch", handle_pre_gateway_dispatch)
