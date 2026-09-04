"""Gateway plugin commands retain approval context and never block the loop."""

from __future__ import annotations

import json
import threading

import pytest

from gateway.config import Platform
from gateway.platforms.base import MessageEvent, SendResult
from gateway.session import SessionSource, build_session_key


class ImmediateApprovalAdapter:
    supports_async_delivery = True
    typed_command_prefix = "/"

    def __init__(self) -> None:
        self.approval_calls = []
        self.paused = []

    def pause_typing_for_chat(self, chat_id):
        self.paused.append(chat_id)

    async def send_exec_approval(self, **kwargs):
        from tools.approval import resolve_gateway_approval

        self.approval_calls.append(kwargs)
        resolve_gateway_approval(kwargs["session_key"], "once")
        return SendResult(success=True, message_id="approval-1")

    async def send(self, *_args, **_kwargs):
        raise AssertionError("button-capable adapter must not use text fallback")


@pytest.mark.asyncio
async def test_plugin_command_can_request_inline_gateway_approval():
    from gateway.run import GatewayRunner
    from tools.approval import (
        _is_gateway_approval_context,
        get_current_session_key,
        request_tool_approval,
    )

    source = SessionSource(
        platform=Platform.TELEGRAM,
        user_id="user-1",
        chat_id="chat-1",
        user_name="tester",
        chat_type="dm",
    )
    event = MessageEvent(text="/deploy", source=source, message_id="message-1")
    session_key = build_session_key(source)
    adapter = ImmediateApprovalAdapter()
    runner = object.__new__(GatewayRunner)
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner._thread_metadata_for_source = lambda *_args, **_kwargs: {"thread_id": "thread-1"}
    main_thread = threading.get_ident()

    def handler(_raw_args: str) -> str:
        assert threading.get_ident() != main_thread
        assert get_current_session_key() == session_key
        assert _is_gateway_approval_context() is True
        return json.dumps(
            request_tool_approval(
                "test_plugin_deploy",
                "test deployment",
                rule_key="test-plugin-deploy-inline-approval",
            )
        )

    try:
        result = await runner._run_plugin_gateway_command(
            handler,
            "",
            event=event,
            source=source,
            session_key=session_key,
        )
    finally:
        runner._shutdown_executor()

    assert json.loads(result)["approved"] is True
    assert adapter.paused == ["chat-1"]
    assert len(adapter.approval_calls) == 1
    assert adapter.approval_calls[0]["session_key"] == session_key
    assert adapter.approval_calls[0]["metadata"] == {"thread_id": "thread-1"}
