import inspect
import logging
import time
import traceback
from functools import wraps


def tool_wrapper(func):
    """Decorator để tự động log thời gian chạy, kết quả chạy của tool, và xử lý ngoại lệ.
    Có thể chạy được với cả hàm sync và async.

    Không tạo OTEL span — mỗi tool call chỉ có 1 span client `call-tool {name}`
    phía agent, tránh hiển thị trùng 2 span (client + server) trên trace.
    """

    if inspect.iscoroutinefunction(func):

        @wraps(func)
        async def async_wrapper(*args, ctx=None, **kwargs):
            start = time.perf_counter()
            try:
                result = await func(*args, ctx=ctx, **kwargs)
                # Wrap lists so mcp client serializes them as a single TextContent
                # instead of one TextContent per element (MCP protocol behavior).
                if isinstance(result, list):
                    result = {"result": result}
                end = time.perf_counter()
                logging.info(
                    f"✅ Tool {func.__name__} executed in {end - start:.4f}s. "
                    f"Args={args}, Kwargs={kwargs}, Result={result}"
                )
                return result
            except Exception:
                end = time.perf_counter()
                logging.error(
                    f"❌ Error in tool {func.__name__} after {end - start:.4f}s "
                    f"with args={args}, kwargs={kwargs}\n{traceback.format_exc()}"
                )
                return "Thực thi tool thất bại. Đã có lỗi xảy ra."

        return async_wrapper
    else:

        @wraps(func)
        def sync_wrapper(*args, ctx=None, **kwargs):
            start = time.perf_counter()
            try:
                result = func(*args, ctx=ctx, **kwargs)
                # Wrap lists so FastMCP serializes them as a single TextContent
                # instead of one TextContent per element (MCP protocol behavior).
                if isinstance(result, list):
                    result = {"result": result}
                end = time.perf_counter()
                logging.info(
                    f"✅ Tool {func.__name__} executed in {end - start:.4f}s. "
                    f"Args={args}, Kwargs={kwargs}, Result={result}"
                )
                return result
            except Exception:
                end = time.perf_counter()
                logging.error(
                    f"❌ Error in tool {func.__name__} after {end - start:.4f}s "
                    f"with args={args}, kwargs={kwargs}\n{traceback.format_exc()}"
                )
                return "Thực thi tool thất bại. Đã có lỗi xảy ra."

        return sync_wrapper
