import contextlib
import os

from starlette.applications import Starlette
from starlette.routing import Mount

from .core import mcp

### Xử lý trường hợp chạy mcp server qua uvicorn:
# Chạy server qua uvicorn với transport sse hoặc streamable http
# Tạo Starlette app và mount the MCP servers
# Server sẽ được serve tại http://localhost:{port}{mount_path}, ví dụ: http://localhost:8000/abcd
# Đối với sse, end point sẽ là http://localhost:{port}{mount_path}/sse
# Đối với streamable-http (được tạo ra để thay thế dần sse), end point sẽ là http://localhost:{port}{mount_path}/mcp

transport = os.getenv("MCP_TRANSPORT", "streamable-http")
mount_path = os.getenv("MCP_MOUNT_PATH", "/")

if transport == "sse":
    app = Starlette(
        routes=[
            Mount(mount_path, mcp.sse_app()),
        ],
    )
elif transport == "streamable-http":

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(mcp.session_manager.run())
            yield

    app = Starlette(
        routes=[
            Mount(mount_path, mcp.streamable_http_app()),
        ],
        lifespan=lifespan,
    )

else:
    raise ValueError(f"Transport không hợp lệ: {transport}")
