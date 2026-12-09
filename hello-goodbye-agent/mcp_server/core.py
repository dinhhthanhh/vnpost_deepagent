from mcp.server.fastmcp import FastMCP

from .log_config import setup_logging

setup_logging()

from .tools import add_tools

# Định nghĩa MCP server
mcp = FastMCP("MCP server", stateless_http=True)

# Thêm tool
add_tools(mcp)
