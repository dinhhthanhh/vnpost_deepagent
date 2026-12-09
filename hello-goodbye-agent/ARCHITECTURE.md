# 🏗️ Kiến trúc hệ thống Agent

Tài liệu này mô tả **kiến trúc và luồng thực thi** của chương trình agent, giúp người đọc (bao gồm quản lý và lập trình viên) nhanh chóng nắm được cách hệ thống vận hành mà không cần đi sâu ngay vào chi tiết code.

---

## 🔑 Mục đích
- Giải thích **các thành phần chính** trong hệ thống và **vai trò** của chúng.  
- Thể hiện **luồng xử lý** từ khi client gửi request cho đến khi nhận được câu trả lời.  
- Hỗ trợ cho việc **bảo trì**, **mở rộng**, và **onboarding** người mới vào dự án.  

---

## 📊 Sequence Diagram

```mermaid
sequenceDiagram
    participant Client as Client
    participant Server as agent_server.py (FastAPI)
    participant Agent
    participant MCP_Server as MCP Server
    participant RemoteAgent as Remote Agent
    participant LLM as LLM Server

    Note over Server: Khởi động (lifespan)
    Server->>Agent: Agent.create(openai_client, config...)
    Agent->>MCP_Server: Kết nối & lấy danh sách tool (nếu có)
    Agent->>RemoteAgent: Kết nối remote agents (nếu có)
    Server->>Agent: get_remote_agent_instance() -> mount /a2a
    Server->>Agent: get_chat_server_instance() -> mount /chat

    loop Cho mỗi request
        Client->>Server: POST /chat (messages + meta) hoặc POST /a2a
        Server->>Agent: agent.invoke(messages, meta)

        loop Cho đến khi không còn tool call
            Agent->>LLM: Gọi LLM với messages + system prompt
            LLM-->>Agent: Trả lời assistant (có thể kèm tool calls)

            loop Với từng tool call
                alt Tool thuộc MCP server
                    Agent->>MCP_Server: Thực thi tool
                    MCP_Server-->>Agent: Trả về kết quả tool
                else Tool là call_agent
                    Agent->>RemoteAgent: Gửi input dạng text
                    RemoteAgent-->>Agent: Trả về output dạng text
                end
            end
        end

        Agent-->>Server: Trả về list message mới
        Server->>Client: Phản hồi (JSON)
    end

    Note over Server: Khi server dừng (lifespan)
    Server->>Agent: agent.close()
    Agent->>MCP_Server: Đóng kết nối
````

---

## 🗂️ Ánh xạ thành phần trong diagram ↔ code

| Đối tượng trong diagram | Thành phần trong code/project                                                                             |
| ----------------------- | --------------------------------------------------------------------------------------------------------- |
| **Client**              | Bên gọi đến server qua HTTP (endpoint `/chat`) hoặc qua A2A (endpoint `/a2a`)                             |
| **agent_server.py**     | File `agent_server.py` – entrypoint: khởi tạo agent, cấu hình model, kết nối MCP/Remote agent, mount endpoint `/a2a` và `/chat` |
| **Agent**               | `agent/agent.py` (class Agent), cùng với các helper trong package agent: `a2a_client.py`, `mcp_client.py`, `tool.py` |
| **MCP Server**          | Thư mục `mcp_server/` (gồm `__main__.py`, `tools.py`, `utils/`). Về cách chạy, đọc README bên trong thư mục   |
| **Remote Agent**        | Agent Server để các agent khác kết nối đến (chính server này expose qua endpoint `/a2a`)                  |
| **LLM Server**          | Server LLM (vLLM, OpenAI, Groq,...) cấu hình trong `.env`                                                 |

---

## 🔄 Luồng hoạt động tóm tắt

1. Người dùng khởi chạy server bằng lệnh `uvicorn agent_server:app ...` (hoặc `python agent_server.py`).
2. Trong `lifespan` của FastAPI, **agent_server.py** khởi tạo `Agent` với client LLM, config, và kết nối tới:

   * **MCP Server** (lấy danh sách tool)
   * **Remote Agent** (load agent card để biết khả năng của remote agent)
3. Server mount hai ứng dụng con:

   * **`/a2a`** – remote agent instance (A2A protocol).
   * **`/chat`** – chat server (FastAPI) nhận danh sách message.
4. Khi client gửi request (`/chat` hoặc `/a2a`):

   * Request gửi đến **Agent**, Agent gọi **LLM Server** qua `agent.invoke()`.
   * LLM trả về câu trả lời, có thể kèm theo **yêu cầu gọi tool**.
   * Với mỗi tool call:

     * Nếu tool thuộc **MCP Server** → Agent gọi đến mcp server và lấy kết quả.
     * Nếu tool là **call_agent** → Agent gửi text tới **Remote Agent** và nhận output text.
   * Agent có thể lặp lại vòng gọi LLM → tool call nhiều lần, cho đến khi phản hồi từ LLM không còn tool call.
5. Kết quả (list message mới) được trả về cho **Client** dưới dạng JSON.
6. Khi server dừng, `agent.close()` được gọi để đóng kết nối với MCP Server.
