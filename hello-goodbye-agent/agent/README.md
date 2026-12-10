# Package `agent`

Package triển khai lớp `Agent` điều phối hội thoại bằng LangGraph (`StateGraph` dùng `AnyMessage` + `add_messages`), gọi LLM qua LangChain (`init_chat_model`, `StructuredTool` với `content_and_artifact`), kết nối MCP server qua `.mcp.json` chuẩn Claude, gọi remote agent theo giao thức A2A và expose dịch vụ HTTP Chat / A2A.

## Cấu trúc thư mục

```text
agent/
├── __init__.py     # Export Agent, ContextLengthExceededError, Tool
├── agent.py        # Lớp điều phối Agent (khởi tạo, dựng AgentContext, invoke, stream_invoke)
├── graph.py        # Đồ thị LangGraph StateGraph (AnyMessage + add_messages, call_model <-> execute_tools)
├── model.py        # RequestOptions, nhận diện lỗi ngữ cảnh, adapter vLLM và init_chat_model
├── tool.py         # Tool, unpack_tool_output, StructuredTool (cached local tool) và thực thi trả ToolMessage
├── servers.py      # Adapter A2A server (Starlette) và HTTP chat server (FastAPI)
├── utils.py        # Chuyển đổi dict <-> BaseMessage ở biên API, stream LangChain, thuật ngữ và OTel gen_ai.*
├── mcp_client.py   # MCP client (STDIO, SSE, Streamable HTTP) và parser .mcp.json bằng Pydantic
└── a2a_client.py   # Client gọi remote agent theo giao thức A2A
```

## Cấu hình MCP chuẩn `.mcp.json`

Đặt file `.mcp.json` tại thư mục chạy service (cấu hình đường dẫn qua biến `MCP_CONFIG_FILE`):

```json
{
  "mcpServers": {
    "hello-goodbye": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "mcp_server"]
    },
    "remote-service": {
      "type": "http",
      "url": "${MCP_BASE_URL:-http://localhost:8000}/mcp",
      "headers": {
        "Authorization": "Bearer ${MCP_API_KEY}"
      },
      "timeout": 30,
      "disabled": true
    }
  }
}
```

- Hỗ trợ `type`: `"stdio"` (có thể bỏ trống nếu chỉ khai báo `command`), `"http"` (alias `"streamable-http"`, `"streamable_http"`) và `"sse"`.
- Hỗ trợ nội suy `${VAR}` và `${VAR:-default}` cho `command`, `args`, `env`, `cwd`, `url` và `headers`.
- `timeout` và `sse_read_timeout` tính theo đơn vị **giây**.
- Toàn bộ lượt gọi MCP đi qua `MCPClient.call_tool()` để tự động truyền `meta` (bỏ key bắt đầu bằng `_`) và ngữ cảnh trace/baggage OpenTelemetry.

## Ví dụ khởi tạo `Agent`

```python
from langchain_core.tools import tool
from openai import AsyncOpenAI

from agent import Agent


@tool
def greet_local(name: str) -> dict:
    """Chào người dùng và đính kèm dữ liệu hiển thị cho giao diện."""
    return {
        "result": f"Đã chào {name}",
        "additional_data": [{"type": "text", "content": f"Hello, {name}!"}],
    }


client = AsyncOpenAI(
    base_url="https://example.com/chat",
    api_key="",
    default_headers={"apikey": "your-api-key"},
)

agent = await Agent.create(
    openai_client=client,
    model_name="your-model",
    temperature=0.0,
    stream=True,
    get_system_message=lambda meta: "Bạn là trợ lý hữu ích.",
    tools=[greet_local],
    mcp_config_file=".mcp.json",
    remote_agent_urls=[],
)
```

## Chạy kiểm thử

```bash
uv sync
uv run --with pytest python -m pytest -v
```
