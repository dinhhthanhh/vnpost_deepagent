# ⚡ mcp_server

`mcp_server` là một package được dùng để triển khai **Model Context Protocol (MCP) server**, cho phép định nghĩa và cung cấp các **tool** để các agent có thể kết nối và gọi.  

Server hỗ trợ nhiều loại **transport**:
- `stdio`
- `sse` (Server-Sent Events)
- `streamable-http` (phiên bản cải tiến dần thay thế SSE)

---

## 📂 Cấu trúc thư mục

```
mcp_server/
│── __main__.py          # File để chạy package
│── __init__.py          # Đánh dấu package
│── README.md            # Tài liệu mô tả package
│── log_config.py        # Cấu hình logging
│── tools.py             # Định nghĩa các tool
└── utils/
    └── mcp_server_utils.py  # Các hàm tiện ích hỗ trợ server

````

---

## 🧩 Chức năng chi tiết

### 1. `__main__.py`
- Điểm vào chính của server khi chạy bằng lệnh:
```bash
  python -m mcp_server --transport streamable-http --port 12001 --mount-path /abcd
```

### 2. `log_config.py`

* Cấu hình logging mặc định cho server.

### 3. `tools.py`

* Đây là nơi sẽ định nghĩa các tool của mcp server.
* Hàm `add_tools(mcp)` để đăng ký tool vào server.

### 4. `utils/mcp_server_utils.py`

* Chứa các hàm tiện ích phục vụ cho MCP server.

---

## 🚀 Cách chạy server

### 1. Cài đặt môi trường
Tại thư mục gốc của project:
```bash
uv sync
```

### 2. Định nghĩa các tool của mcp server
Định nghĩa các tool trong file mcp_server/tools.py, hàm add_tool

Cấu trúc của tool:
```python
    @mcp.tool() # Decorator mặc định của thư viện mcp, đánh dấu đây là một tool
    @tool_wrapper # Cung cấp xử lý ngoại lệ, tính toán thời gian chạy tool
    def bye(name: str) -> str:
        """Tool này dùng để làm gì. Các tham số đầu vào định dạng như thế nào."""
        ... # Code tool
        return res
```

Lưu ý:
- Luôn định nghĩa tool **bên trong** hàm add_tool
- Giá trị trả về của tool cần phải có kiểu string hoặc dict, không để là kiểu list (do mặc định thư viện mcp coi kiểu list có nghĩa là nhiều response). Nếu kiểu trả về là kiểu list, gói nó vào một dict, ví dụ:
```python
    return {"result": list_response}
```

### 3. Chạy server

### Chạy server với stdio
```bash
python -m mcp_server
```
* Transport: `stdio`
* Port: **không sử dụng** (vì stdio không cần cổng).
* Cách chạy này chỉ được sử dụng khi kết nối trực tiếp mcp server với agent trên cùng một máy. Lệnh chạy ```python -m mcp_server``` cũng không cần chạy trên terminal mà sẽ được cung cấp trực tiếp cho agent.
* Ưu điểm
    - tốc độ của stdio nhanh hơn một chút so với SSE và Streamable HTTP do không cần giao tiếp qua mạng
    - đơn giản, không cần tạo server với cổng riêng
* Nhược điểm
    - stdio chỉ cho phép kết nối 1-1 giữa server và client, ràng buộc server và client ở trên cùng một máy
    - không thể scale số lượng mcp server (do kết nối là 1-1). Đối với transport là SSE hoặc Streamable HTTP, có thể đặt tham số workers để tạo nhiều worker song song.

### Chạy server với SSE

```bash
# Windows
set MCP_TRANSPORT=sse # mặc định là streamable-http
set MCP_MOUNT_PATH=/abcd  # mặc định là /
uvicorn mcp_server:app --host 0.0.0.0 --port 12001 --workers 1

# Linux
MCP_TRANSPORT=sse MCP_MOUNT_PATH=/abcd uvicorn mcp_server:app --host 0.0.0.0 --port 12001 --workers 1
```

* Endpoint SSE:

  ```
  http://localhost:12001/abcd/sse
  ```

* Lưu ý: SSE đã deprecated, được thay thế bằng Streamable HTTP

* Ghi chú: transport SSE là stateful. Điều này khiến cho --workers khi khởi tạo uvicorn cần để là 1 (giá trị mặc định). Nếu đặt --workers >1, session có thể được tạo ở một worker và thực thi tool ở worker khác, tạo ra lỗi 404. Streamable HTTP (phương thức đang thay thế dần SSE) cho phép chọn giao tiếp là stateful hoặc stateless (không tạo session, có thể scale bằng cách đặt --workers >1)

### Chạy server với Streamable HTTP

```bash
# Windows
set MCP_TRANSPORT=streamable-http # mặc định là streamable-http
set MCP_MOUNT_PATH=/abcd  # mặc định là /
uvicorn mcp_server:app --host 0.0.0.0 --port 12001 --workers 4

# Linux
MCP_TRANSPORT=streamable-http MCP_MOUNT_PATH=/abcd uvicorn mcp_server:app --host 0.0.0.0 --port 12001 --workers 4
```

* Endpoint Streamable HTTP:

  ```
  http://localhost:12001/abcd/mcp
  ```

* Ghi chú: Ở windows khi chạy uvicorn với --workers >1 có thể xảy ra lỗi OSError: [WinError 10022] An invalid argument was supplied. Lỗi này do uvicorn tạo nhiều process sử dụng chung cổng trong windows, làm các process được tạo sau bị chết. Tuy nhiên sau đó các process chết sẽ được tạo lại, chương trình chạy bình thường.