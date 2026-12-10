"""Unit tests cho bộ nạp cấu hình MCP theo định dạng `.mcp.json` chuẩn Claude."""

import asyncio
import json
import sys

import pytest

from agent.agent import Agent
from agent.mcp_client import load_mcp_servers_config, parse_mcp_servers_config
from agent_fakes import make_fake_client


def test_parse_stdio_http_and_sse_with_env_expansion(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "secret-token")
    monkeypatch.delenv("MCP_BASE_URL", raising=False)

    specs = parse_mcp_servers_config(
        {
            "mcpServers": {
                "local-explicit": {
                    "type": "stdio",
                    "command": "python",
                    "args": ["-m", "mcp_server"],
                    "env": {"TOKEN": "${MCP_AUTH_TOKEN}"},
                    "cwd": "/app",
                    "timeout": 30,
                },
                "local-implicit": {
                    "command": "python",
                    "args": ["-m", "mcp_server"],
                },
                "remote-http": {
                    "type": "http",
                    "url": "${MCP_BASE_URL:-http://localhost:8000}/mcp",
                    "headers": {"Authorization": "Bearer ${MCP_AUTH_TOKEN}"},
                    "timeout": 45,
                    "sse_read_timeout": 120,
                },
                "remote-alias": {
                    "type": "streamable-http",
                    "url": "http://localhost:8001/mcp",
                },
                "remote-sse": {
                    "type": "sse",
                    "url": "http://localhost:8002/sse",
                    "disabled": True,
                },
            }
        }
    )

    by_name = {spec.name: spec for spec in specs}
    assert by_name["local-explicit"].transport == "stdio"
    assert by_name["local-explicit"].args == ("-m", "mcp_server")
    assert by_name["local-explicit"].env == {"TOKEN": "secret-token"}
    assert by_name["local-explicit"].cwd == "/app"
    assert by_name["local-explicit"].timeout == 30.0

    assert by_name["local-implicit"].transport == "stdio"

    assert by_name["remote-http"].transport == "http"
    assert by_name["remote-http"].url == "http://localhost:8000/mcp"
    assert by_name["remote-http"].headers == {"Authorization": "Bearer secret-token"}
    assert by_name["remote-http"].timeout == 45.0
    assert by_name["remote-http"].sse_read_timeout == 120.0

    assert by_name["remote-alias"].transport == "http"
    assert by_name["remote-sse"].transport == "sse"
    assert by_name["remote-sse"].disabled is True


def test_parse_rejects_missing_env_var(monkeypatch):
    monkeypatch.delenv("UNSET_MCP_TOKEN", raising=False)
    with pytest.raises(ValueError, match="UNSET_MCP_TOKEN"):
        parse_mcp_servers_config(
            {
                "mcpServers": {
                    "remote": {
                        "type": "http",
                        "url": "http://localhost:8000/mcp",
                        "headers": {"Authorization": "Bearer ${UNSET_MCP_TOKEN}"},
                    }
                }
            }
        )


@pytest.mark.parametrize(
    "config_data",
    [
        {},
        {"mcpServers": []},
        {"mcpServers": {"remote": {"url": "http://localhost:8000/mcp"}}},
        {"mcpServers": {"socket": {"type": "ws", "url": "ws://localhost:8000"}}},
        {"mcpServers": {"local": {"type": "stdio", "command": ""}}},
        {"mcpServers": {"local": {"type": "stdio", "command": "python", "timeout": True}}},
        {"mcpServers": {"local": {"type": "stdio", "command": "python", "timeout": 0}}},
        {"mcpServers": {"remote": {"type": "sse", "url": ""}}},
    ],
)
def test_parse_rejects_invalid_configs(config_data):
    with pytest.raises(ValueError):
        parse_mcp_servers_config(config_data)


def test_agent_create_loads_mcp_json_and_skips_disabled(tmp_path):
    config_file = tmp_path / ".mcp.json"
    config_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "hello-goodbye": {
                        "type": "stdio",
                        "command": sys.executable,
                        "args": ["-m", "mcp_server"],
                    },
                    "disabled-server": {
                        "type": "http",
                        "url": "http://127.0.0.1:9/mcp",
                        "disabled": True,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    terminology_file = tmp_path / "terminology.json"

    async def _run():
        loaded_specs = load_mcp_servers_config(str(config_file))
        assert len(loaded_specs) == 2

        agent = await Agent.create(
            openai_client=make_fake_client([]),
            model_name="fake-model",
            temperature=0.0,
            get_system_message=lambda meta: "",
            mcp_config_file=str(config_file),
            terminology_file=str(terminology_file),
        )
        try:
            assert len(agent.mcp_servers) == 1
            assert {"greet", "bye", "get_secret_data"}.issubset(agent.tools.keys())
        finally:
            await agent.close()

    asyncio.run(_run())


def test_mcp_client_and_agent_create_close_opened_sessions_on_failure(monkeypatch, tmp_path):
    from agent import agent as agent_module
    from agent.mcp_client import MCPClient

    closed_events: list[str] = []

    class _FailingListClient(MCPClient):
        async def connect(self) -> None:
            pass

        async def list_tools(self):
            raise RuntimeError("list_tools boom")

        async def close(self) -> None:
            closed_events.append("list_tools_client")

    with pytest.raises(RuntimeError, match="list_tools boom"):
        asyncio.run(_FailingListClient.create())
    assert closed_events == ["list_tools_client"]

    class _OpenedClient:
        tools = {}

        async def close(self) -> None:
            closed_events.append("first_server")

    calls = 0

    async def _fake_create_mcp_client(spec):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _OpenedClient()
        raise RuntimeError("second server boom")

    config_file = tmp_path / ".mcp.json"
    config_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "first": {"type": "stdio", "command": "python"},
                    "second": {"type": "stdio", "command": "python"},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(agent_module, "create_mcp_client", _fake_create_mcp_client)

    with pytest.raises(RuntimeError, match="second server boom"):
        asyncio.run(
            Agent.create(
                openai_client=make_fake_client([]),
                model_name="fake-model",
                temperature=0.0,
                get_system_message=lambda meta: "",
                mcp_config_file=str(config_file),
                terminology_file=str(tmp_path / "terminology.json"),
            )
        )
    assert closed_events == ["list_tools_client", "first_server"]
