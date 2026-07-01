import pytest

from tools import mcp_tool


def test_disable_mcp_discovery_env_short_circuits_before_config(monkeypatch):
    monkeypatch.setenv("HERMES_DISABLE_MCP_DISCOVERY", "1")
    monkeypatch.setattr(mcp_tool, "_MCP_AVAILABLE", True)

    def fail_if_called():  # pragma: no cover - failure path only
        pytest.fail("discover_mcp_tools should not read config when disabled by env")

    monkeypatch.setattr(mcp_tool, "_load_mcp_config", fail_if_called)

    assert mcp_tool.discover_mcp_tools() == []


@pytest.mark.parametrize("value", ["true", "TRUE", "yes", "on"])
def test_disable_mcp_discovery_env_truthy_forms(monkeypatch, value):
    monkeypatch.setenv("HERMES_DISABLE_MCP_DISCOVERY", value)
    monkeypatch.setattr(mcp_tool, "_MCP_AVAILABLE", True)
    monkeypatch.setattr(
        mcp_tool,
        "_load_mcp_config",
        lambda: pytest.fail("truthy disable flag should short-circuit"),
    )

    assert mcp_tool.discover_mcp_tools() == []


def test_disable_mcp_discovery_env_false_form_falls_through(monkeypatch):
    monkeypatch.setenv("HERMES_DISABLE_MCP_DISCOVERY", "0")
    monkeypatch.setattr(mcp_tool, "_MCP_AVAILABLE", True)
    monkeypatch.setattr(mcp_tool, "_load_mcp_config", lambda: {})

    assert mcp_tool.discover_mcp_tools() == []
