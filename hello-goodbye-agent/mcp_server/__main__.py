from .core import mcp

# Khi file main được chạy trực tiếp (không qua uvicorn), chạy server với stdio
mcp.run(transport="stdio")