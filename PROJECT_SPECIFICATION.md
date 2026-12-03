# PROJECT SPECIFICATION

# Reusable AI Agent Framework & AI Research Assistant

## 1. Tên đề tài

**Thiết kế và xây dựng nền tảng AI Agent có khả năng tái sử dụng và điều phối đa Agent sử dụng LangChain, LangGraph và Deep Agents.**

## 2. Mô tả bài toán

Xây dựng một nền tảng AI Agent Framework cho phép người dùng khởi tạo, cấu hình, quản lý và thực thi nhiều loại AI Agent thông qua các Template có sẵn.

Hệ thống hỗ trợ các khả năng: hội thoại, Tool Calling, RAG, Memory, Workflow, Planning và Multi-Agent Collaboration.

Ba công nghệ chính:

- **LangChain:** Xây dựng Chat Model, Prompt, Tools, Agent, Tool Calling, Structured Output, Middleware và RAG.
- **LangGraph:** Quản lý State, Workflow, Routing, Conditional Edges, Checkpoint và Human-in-the-loop.
- **Deep Agents:** Xây dựng Agent có khả năng lập kế hoạch, chia nhỏ nhiệm vụ, giao việc cho Subagents, quản lý Filesystem và Skills.

Ứng dụng chính sử dụng Framework là **AI Research Assistant**, cho phép người dùng cung cấp nhiều tài liệu nghiên cứu, yêu cầu hệ thống phân tích, so sánh phương pháp, đánh giá ưu nhược điểm, xác định Research Gap và tổng hợp thành báo cáo.

Mục tiêu là xây dựng hệ thống theo nguyên tắc:

**Build Once, Configure Many Agents.**

## 3. Mục tiêu

1. Xây dựng Agent Framework có kiến trúc module hóa.
2. Xây dựng sáu Agent Template có khả năng tái sử dụng.
3. Hỗ trợ khởi tạo Agent bằng AgentFactory và YAML Configuration.
4. Xây dựng hệ thống Tools dùng chung.
5. Xây dựng RAG Pipeline phục vụ truy xuất tài liệu.
6. Xây dựng Workflow có trạng thái bằng LangGraph.
7. Xây dựng Deep Agent có Planning và Subagent Delegation.
8. Hỗ trợ Memory, Persistence và Human-in-the-loop.
9. Xây dựng AI Research Assistant sử dụng các thành phần của Framework.
10. Hoàn thiện API, cấu hình triển khai và tài liệu hướng dẫn demo.

## 4. Đầu vào (Input)

### 4.1. Framework Input

- YAML Agent Configuration.
- Model Profile.
- System Prompt.
- Tool Configuration.
- Memory Configuration.
- Workflow Configuration.
- User Query.
- Conversation History.
- Session ID.

### 4.2. Research Assistant Input

- Yêu cầu nghiên cứu bằng ngôn ngữ tự nhiên.
- Tài liệu PDF, DOCX, TXT.
- Danh sách tài liệu cần phân tích.
- Session ID.
- Cấu hình định dạng báo cáo và ngôn ngữ đầu ra.

Ví dụ:

```json
{
  "session_id": "research_001",
  "query": "Phân tích và so sánh phương pháp nghiên cứu trong ba tài liệu.",
  "file_ids": [
    "paper_01",
    "paper_02",
    "paper_03"
  ],
  "output_format": "research_report"
}
```

## 5. Đầu ra (Output)

### 5.1. Framework Output

- Agent ID.
- Agent Type.
- Execution ID.
- Execution Status.
- Agent Result.
- Tool Execution Result.
- Error Information.
- Token Usage và Execution Latency khi có dữ liệu.

### 5.2. Research Assistant Output

Báo cáo nghiên cứu gồm:

1. Introduction.
2. Document Overview.
3. Research Methodology Analysis.
4. Comparative Analysis.
5. Advantages and Limitations.
6. Research Gaps.
7. Recommendations.
8. Conclusion.
9. References and Citations.

Các nhận định trong báo cáo phải có căn cứ từ tài liệu đã truy xuất.

## 6. Phạm vi chức năng (Scope)

### 6.1. Core Framework

- Settings Management.
- Model Factory.
- Agent Configuration.
- AgentFactory.
- TemplateRegistry.
- ToolRegistry.
- Prompt Registry.
- Logging.
- Exception Handling.
- Middleware.

### 6.2. Agent Templates

Triển khai sáu template:

| Template         | Chức năng                                    |
| ---------------- | ---------------------------------------------- |
| ChatAgent        | Hội thoại nhiều lượt                      |
| ToolCallingAgent | Lựa chọn và thực thi Tools                 |
| RAGAgent         | Truy xuất và trả lời dựa trên tài liệu |
| MemoryAgent      | Quản lý Memory và Persistence               |
| WorkflowAgent    | Thực thi quy trình nhiều bước             |
| DeepAgent        | Planning và Multi-Agent Collaboration         |

Các Agent phải có thể được khởi tạo thông qua AgentFactory và cấu hình YAML.

### 6.3. LangChain

Triển khai:

- Chat Model Integration.
- Prompt Templates.
- Tool Definition.
- Tool Calling.
- `create_agent`.
- Structured Output.
- Middleware.
- RAG và Retriever.
- Streaming.

### 6.4. LangGraph

Triển khai:

- StateGraph.
- State Management.
- Node và Edge.
- Conditional Routing.
- Subgraphs.
- Checkpoint Persistence.
- Thread Management.
- Interrupt và Resume.
- Human-in-the-loop.
- Error Handling và Retry.
- Streaming Events.

### 6.5. Deep Agents

Triển khai:

- Deep Agent Initialization.
- Planning và Todo Management.
- Subagent Creation.
- Task Delegation.
- Virtual Filesystem.
- Context Management.
- Skills.
- Filesystem Access Control.

### 6.6. Tools và Services

Xây dựng các công cụ:

- Calculator.
- Document Search.
- Document Read.
- Web Search.

Các Tool được đăng ký thông qua ToolRegistry và sử dụng lại bởi những Agent được cấp quyền.

### 6.7. RAG Pipeline

Triển khai:

- Document Loading.
- Text Extraction.
- Text Cleaning.
- Text Chunking.
- Embedding Generation.
- Vector Storage.
- Similarity Search.
- Metadata Filtering.
- Reranking.
- Source Citation.

### 6.8. Memory và Persistence

Triển khai:

- Conversation History.
- Thread Management.
- Checkpoint Storage.
- Workflow Recovery.
- Long-term Memory.

### 6.9. API và Application

Sử dụng FastAPI để cung cấp:

- Chat API.
- Agent Execution API.
- Agent Configuration API.
- Document Upload API.
- Session Management API.
- Workflow Resume API.
- Human Approval API.
- Health Check API.

Ứng dụng AI Research Assistant sử dụng các API và Agent Template để thực hiện bài toán nghiên cứu tài liệu.

## 7. Kiến trúc hệ thống (Architecture)

```text
                 USER
                   |
                   v
              FASTAPI
                   |
                   v
            FRAMEWORK RUNTIME
                   |
                   v
           LANGGRAPH ROUTER
                   |
          +--------+--------+
          |        |        |
          v        v        v
         CHAT     TOOL     RAG
         AGENT    AGENT    AGENT
          |        |        |
          +--------+--------+
                   |
                   v
             RESEARCH GRAPH
                   |
                   v
             DEEP RESEARCH
                AGENT
                   |
                   v
               PLANNING
                   |
                   v
              SUBAGENTS
            /     |      \
           v      v       v
       ANALYST  COMPARE  REVIEWER
           \      |       /
            \     |      /
             v    v     v
              SYNTHESIS
                   |
                   v
             FINAL REPORT
                   |
                   v
              POSTGRESQL
```

Các thành phần dùng chung:

- Model Factory.
- Tool Registry.
- Prompt Registry.
- RAG Pipeline.
- Memory Manager.
- Persistence Manager.

## 8. Luồng hoạt động chính

1. Người dùng gửi yêu cầu và tài liệu.
2. FastAPI tiếp nhận và xác thực dữ liệu.
3. Framework Runtime tiếp nhận request.
4. LangGraph Router phân loại ý định và độ phức tạp.
5. Hệ thống chọn Agent phù hợp.
6. Agent thực thi thông qua LLM và Tools.
7. Với nhiệm vụ nghiên cứu phức tạp, Deep Agent lập kế hoạch và phân công Subagents.
8. Các Subagents truy xuất và phân tích tài liệu.
9. Supervisor tổng hợp kết quả.
10. LangGraph thực hiện Verification và Human Approval.
11. Synthesis Agent tạo báo cáo.
12. Hệ thống lưu trạng thái và trả kết quả cho người dùng.

## 9. Yêu cầu phi chức năng

- **Modularity:** Các thành phần được tách biệt theo trách nhiệm.
- **Reusability:** Agent có thể tái sử dụng thông qua Template.
- **Extensibility:** Có thể đăng ký thêm Agent và Tools theo cùng cơ chế.
- **Reliability:** Có Timeout, Retry và Error Handling.
- **Security:** Quản lý API Key, quyền truy cập Tool và dữ liệu người dùng.
- **Persistence:** Lưu và khôi phục trạng thái Workflow.
- **Observability:** Theo dõi Model Calls, Tool Calls và lỗi.
- **Maintainability:** Code dễ bảo trì và có tài liệu hướng dẫn.

## 10. Kịch bản Demo (Demonstration Scenarios)

Dự án được nghiệm thu thông qua khả năng chạy thực tế các kịch bản sau.

### Demo 1: Basic Chat Agent

Người dùng gửi câu hỏi thông thường.

Hệ thống:

- Tiếp nhận câu hỏi.
- Chọn Chat Agent.
- Gọi LLM.
- Trả lời người dùng.
- Lưu lịch sử hội thoại.

Kết quả: Chatbot hội thoại nhiều lượt hoạt động.

### Demo 2: Tool Calling Agent

Người dùng yêu cầu tính toán hoặc tìm kiếm thông tin.

Hệ thống:

- Phân tích yêu cầu.
- Lựa chọn Tool phù hợp.
- Thực thi Tool.
- Nhận kết quả.
- Tổng hợp câu trả lời.

Kết quả: Agent có khả năng sử dụng nhiều Tools.

### Demo 3: RAG Agent

Người dùng upload PDF và hỏi nội dung trong tài liệu.

Hệ thống:

- Đọc tài liệu.
- Chia Chunk.
- Tạo Embedding.
- Lưu vào Vector Database.
- Truy xuất dữ liệu liên quan.
- Reranking.
- Sinh câu trả lời có nguồn dẫn chứng.

Kết quả: Chatbot hỏi đáp dựa trên tài liệu riêng.

### Demo 4: LangGraph Workflow

Người dùng yêu cầu thực hiện một quy trình nhiều bước.

Hệ thống:

- Khởi tạo State.
- Thực thi các Node.
- Chuyển Node thông qua Edge.
- Điều hướng theo điều kiện.
- Lưu Checkpoint.
- Tạm dừng và Resume khi cần phê duyệt.

Kết quả: Workflow có trạng thái và khả năng kiểm soát tiến trình.

### Demo 5: Deep Multi-Agent Research Assistant

Người dùng upload ba bài báo và yêu cầu:

"Phân tích ba tài liệu, so sánh các phương pháp, xác định Research Gap và viết báo cáo tổng hợp."

Hệ thống:

- Supervisor nhận nhiệm vụ.
- Deep Agent lập kế hoạch.
- Tạo các nhiệm vụ nhỏ.
- Giao từng nhiệm vụ cho Subagents.
- Các Subagents phân tích tài liệu.
- Comparison Agent so sánh kết quả.
- Reviewer kiểm tra nguồn và tính đầy đủ.
- Supervisor tổng hợp.
- Synthesis Agent tạo báo cáo.
- Lưu kết quả và trả về người dùng.

Kết quả: Hệ thống Multi-Agent hoàn thành được một nhiệm vụ nghiên cứu nhiều bước.

### Demo 6: Agent Template Creation

Người dùng lựa chọn một Template và cung cấp YAML Configuration.

Hệ thống:

- Đọc cấu hình.
- Validate dữ liệu.
- Tìm Template phù hợp.
- AgentFactory khởi tạo Agent.
- Đăng ký và thực thi Agent.

Kết quả: Có thể tạo nhiều Agent khác nhau mà không phải viết lại logic cốt lõi.

## 11. Sản phẩm bàn giao (Deliverables)

1. Source Code Reusable AI Agent Framework.
2. Sáu Agent Templates.
3. AgentFactory và TemplateRegistry.
4. YAML Agent Configurations.
5. Tool Registry và Shared Tools.
6. RAG Pipeline.
7. LangGraph Workflow.
8. Deep Multi-Agent System.
9. FastAPI Backend.
10. AI Research Assistant.
11. Docker Configuration và README.
12. Technical Report.
13. Bộ Postman API Collection.
14. Ảnh chụp và video ghi lại các kịch bản demo.

## 12. Tiêu chí nghiệm thu

- Tạo và chạy được sáu loại Agent Template.
- Tạo Agent thông qua YAML Configuration.
- Agent có thể sử dụng Tools được cấp quyền.
- RAG truy xuất và trả lời có nguồn.
- LangGraph thực hiện Workflow, Checkpoint và Resume.
- Human-in-the-loop hoạt động.
- Deep Agent lập kế hoạch và giao việc cho Subagents.
- Research Assistant phân tích được nhiều tài liệu và tạo báo cáo.
- Các API hoạt động theo đúng chức năng.
- Các kịch bản demo chạy thành công.
- Có thể triển khai hệ thống theo hướng dẫn trong README.

## 13. Kết quả kỳ vọng

Xây dựng thành công một Reusable AI Agent Framework sử dụng LangChain, LangGraph và Deep Agents, hỗ trợ khởi tạo, cấu hình, thực thi và điều phối nhiều loại AI Agent trên một nền tảng thống nhất.

AI Research Assistant là ứng dụng thực tế chứng minh khả năng kết hợp RAG, Workflow và Multi-Agent để giải quyết nhiệm vụ nghiên cứu nhiều bước.

Dự án được đánh giá thông qua khả năng hoạt động của các chức năng, luồng xử lý thực tế và các kịch bản demo.

**Build Once, Configure Many Agents, Orchestrate Complex Tasks.**

Có dùng được hết tính năng của ba framework không?
Đây là phần mình muốn bạn hiểu rõ trước khi triển khai.

Không thể nói dự án trên sử dụng 100% tính năng của cả ba framework. Hệ sinh thái của chúng rất rộng, có nhiều provider, integration, backend, API và tính năng chuyên biệt. Chúng ta chỉ nên chọn những tính năng phục vụ mục tiêu đã xác định.

Dựa trên tài liệu chính thức, có thể phân chia phạm vi như sau.
2.1. Ma trận tính năng đề xuất
LangChain – Xây dựng các Agent
Nên triển khai

- Chat Models và Prompt.
- Tool Calling và Agent Loop.
- Structured Output.
- Middleware.
- RAG và Retriever.
- Streaming.
- Model Integration.
  Đây là nhóm building blocks để xây Agent. Tài liệu chính thức: LangChain Overview.

LangGraph – Điều phối và kiểm soát
Nên triển khai

- StateGraph, Node, Edge.
- Conditional Routing.
- Reducers và Subgraphs.
- Persistence và Checkpoint.
- Interrupt và Resume.
- Human-in-the-loop.
- Streaming và Error Recovery.
  Đây là các cơ chế để triển khai workflow có trạng thái, có thể kiểm soát và khôi phục. Tham khảo LangGraph Overview và Official Learning Resources.

Deep Agents – Nhiệm vụ phức tạp
Nên triển khai

- Planning / Todo.
- Subagents / Delegation.
- Filesystem.
- Skills.
- Context Summarization.
- Long-term Memory.
- Permissions.
- Sandbox Execution.
- Interpreter.
- Custom Filesystem Backend.
- Model-specific Harness Profiles.
  Deep Agents cung cấp một agent harness xây dựng trên các building blocks của LangChain và cơ chế runtime của LangGraph. Xem Deep Agents Overview.

2.2. Những tính năng không cần cố đưa vào
Ví dụ:
Tính năng	Có nên đưa vào?	Lý do
Tích hợp hàng trăm model provider	Không	Chỉ cần một số provider đại diện
Tất cả vector database	Không	Chọn một database chính
Tất cả filesystem backend	Không	Chọn backend phù hợp
Shell execution	Chưa cần	Research Assistant không bắt buộc chạy lệnh hệ thống
Interpreter	Chưa cần	Chưa có use case rõ ràng
Mọi kiểu middleware	Không	Chỉ chọn middleware giải quyết vấn đề thực tế
Tất cả Multi-Agent patterns	Không	Chọn Supervisor/Subagent làm kiến trúc chính

Có một điểm đáng chú ý: LangChain Agent hiện sử dụng các thành phần runtime của LangGraph, còn Deep Agents được xây trên nền tảng LangChain và LangGraph. Vì vậy, bạn không nên cố tạo ba hệ thống độc lập rồi nối chúng một cách máy móc.
Docs by LangChain+2

3. Mình chốt phạm vi triển khai cho repository của bạn
   Mình đề xuất chọn mức độ sau:
   Phạm vi hoàn thiện
   6
   Agent Templates

Chat, Tool, RAG, Memory, Workflow, Deep Agent

4
LangGraph Workflows

Router, Document, Research, Notification

1
Main Application

AI Research Assistant

100
Initial Test Cases

Năm nhóm tình huống đánh giá

Để tránh hiểu nhầm: bốn Graph là bốn workflow/module đề xuất, không phải bốn hệ thống LangGraph độc lập bắt buộc phải chạy đồng thời.
4. Một điểm mình muốn bạn bổ sung vào tư duy thiết kế
Đừng xây một hệ thống như thế này:
LangChain System
       |
       v
LangGraph System
       |
       v
Deep Agent System

Hãy xây theo cách:
            APPLICATION
                 |
                 v
          LANGGRAPH ROUTER
                 |
        +--------+--------+
        |                 |
        v                 v
   LANGCHAIN AGENTS   DEEP AGENTS
        |                 |
        v                 v
   TOOLS / RAG       PLANNING
                          |
                          v
                      SUBAGENTS
                          |
                          v
                    FILESYSTEM / SKILLS
        |                 |
        +--------+--------+
                 |
                 v
          RESULT VERIFICATION
                 |
                 v
           FINAL RESPONSE

Đây là kiến trúc có phân chia trách nhiệm rõ ràng, tránh triển khai trùng chức năng.
