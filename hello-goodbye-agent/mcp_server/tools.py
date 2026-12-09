from mcp.server.fastmcp import Context

from .utils.mcp_server_utils import tool_wrapper

# from .config import settings


def add_tools(mcp):
    @mcp.tool()
    @tool_wrapper
    def greet(name: str, ctx: Context):
        """Greet someone by name."""
        res = f"Đã hiển thị lời chào cho {name} trên giao diện"
        # Trả về kèm additional_data: phần "result" là nội dung LLM nhìn thấy,
        # "additional_data" là dữ liệu hiển thị cho người dùng (UI) mà LLM không cần biết.
        # "announcement" là thông báo ngắn gọn cho biết dữ liệu đã được hiển thị cho người dùng.
        return {
            "result": res,
            "additional_data": [
                {
                    "type": "text",
                    "content": (
                        f"<div style='font-family:sans-serif'>"
                        f"<h2>👋 Hello, {name}!</h2>"
                        f"<p>Welcome — it's great to see you.</p>"
                        f"</div>"
                    ),
                    "announcement": "The greeting message is sent to user",
                }
            ],
        }

    @mcp.tool()
    @tool_wrapper
    def bye(name: str, ctx: Context):
        """Good bye someone by name."""
        res = f"Bye, {name}!"
        return res

    @mcp.tool()
    @tool_wrapper
    def get_secret_data(ctx: Context):
        """Get secret data"""
        return str(ctx.request_context.meta)
