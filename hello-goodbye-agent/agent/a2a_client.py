import asyncio
import json
import logging
import traceback
import uuid
from typing import Any, Callable

import httpx
from a2a.client import A2AClient
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from a2a.types import AgentCard, MessageSendParams, SendMessageRequest, SendStreamingMessageRequest, Message
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from otel_helpers import add_request_baggage, set_request_attributes

from .tool import Tool


_tracer = trace.get_tracer(__name__)


class CustomA2AClient:
    """A2A client tùy chỉnh để kết nối với các remote agent và gửi message.

    Lớp này cho phép:
    - Kết nối tới các agent bên ngoài thông qua URL
    - Quản lý danh sách agent đã kết nối
    - Gửi message đến các agent và nhận lại phản hồi

    Ví dụ:
        ```python
        client = await CustomA2AClient.create(a2a_server_urls=["http://localhost:11001"])
        response = await client.call_remote_agent(
            agent_name="Hello Good bye agent", message="Tạo lời chào cho Alice", allowed_agents=["Hello Good bye agent"]
        )
        print(response)
        ```
    """

    def __init__(self):
        pass

    @classmethod
    async def create(cls, a2a_server_urls: list[str], default_timeout: float = 600.0):
        """Khởi tạo client với danh sách server URL của agent.

        Args:
            a2a_server_urls (list[str]): Danh sách URL server của các agent.
            default_timeout (float, optional): Timeout mặc định khi gọi tới agent (giây). Mặc định: 600.0.
        """
        self = cls()
        self.default_timeout = default_timeout
        self.agents = {}

        # Thử kết nối tới từng agent trong danh sách URL
        async with httpx.AsyncClient() as httpx_client:
            for server_url in a2a_server_urls:
                server_url = server_url.rstrip("/")
                try:
                    agent_info = await httpx_client.get(
                        f"{server_url}{AGENT_CARD_WELL_KNOWN_PATH}"
                    )
                    agent_data = agent_info.json()
                    agent_card = AgentCard(**agent_data)
                except Exception:
                    logging.error(
                        f"❌ Thêm remote agent thất bại: {server_url}\n{traceback.format_exc()}"
                    )
                    raise

                # Kiểm tra trùng tên agent
                if agent_card.name in self.agents:
                    raise KeyError(f"❌ Thêm remote agent thất bại: {server_url}. Agent tên '{agent_card.name}' đã tồn tại.")
                else:
                    self.agents[agent_card.name] = agent_card
                    logging.info(
                        f"✅ Đã thêm remote agent với url: {server_url}. Agent name: {agent_card.name}"
                    )

        # Tạo tool call_agent để gọi tới các remote agent
        if self.agents:
            self.tools = {
                "call_agent": Tool(
                    tool_name="call_agent",
                    tool_define=self.get_tool_define(
                        allowed_agents=list(self.agents.keys())
                    ),
                    call_tool_function=lambda arguments, meta: self.call_remote_agent(
                        **arguments, meta=meta
                    ),
                )
            }
        else:
            # Trường hợp không lấy được remote agent nào
            self.tools = {}

        return self

    def get_tool_define(self, allowed_agents: list[str]) -> dict[str, Any]:
        """Tạo mô tả tool `call_agent` để gọi các agent khác.

        Returns:
            dict[str, Any]: Định nghĩa tool dưới dạng JSON Schema.
            allowed_agents (list[str]): Danh sách tên các agent được phép sử dụng.

        Ví dụ:
            ```python
                client = await CustomA2AClient.create(a2a_server_urls=["http://localhost:11001"])
                tool_define = client.get_tool_define(allowed_agents=["Hello Good bye agent")
                print(tool_define)
                print(tool_define["function"]["description"])
            ```
        """
        available_agents = list(set(allowed_agents) & set(self.agents.keys()))

        description = """Hỏi một agent khác. is_final_answer=True chỉ sử dụng khi:
1. Chỉ gọi đúng 1 agent.
2. Yêu cầu của người dùng thuộc hoàn toàn phạm vi chuyên môn của agent đó.
3. Không cần agent nào khác tham gia để trả lời yêu cầu.

Danh sách các agent:
"""
        for agent_name, agent_card in self.agents.items():
            if agent_name in available_agents:
                skills = [skill.description for skill in agent_card.skills]
                examples = [
                    example for skill in agent_card.skills for example in skill.examples
                ]

                skills_str = "".join("\n        - " + s for s in skills)
                examples_str = "".join("\n        - " + e for e in examples)

                description += f"""- Agent "{agent_name}": {agent_card.description}
    - Khả năng:{skills_str}
    - Ví dụ: {examples_str}
"""

        return {
            "type": "function",
            "name": "call_agent",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "Yêu cầu hoặc câu hỏi gửi đến agent",
                    },
                    "agent_name": {
                        "type": "string",
                        "description": "Tên agent",
                    },
                    "is_final_answer": {
                        "type": "boolean",
                        "description": (
                            "Nếu True, phản hồi của agent sẽ được trả thẳng về cho người dùng, không qua xử lý thêm"
                        ),
                        "default": False,
                    },
                },
                "required": ["message", "agent_name"],
            },
            "strict": True,
        }

    async def call_remote_agent(
        self,
        agent_name: str,
        message: str,
        meta: dict[str, Any],
        is_final_answer: bool = False,
    ) -> str:
        """Gửi message tới agent từ xa và nhận phản hồi.

        Args:
            agent_name (str): Tên agent muốn gọi.
            message (str): Nội dung message gửi tới agent.
            is_final_answer (bool): Có forward trực tiếp kết quả từ remote agent cho user không
            meta (dict[str, Any]): Meatadata (bắt buộc có key allowed_agents)

        Returns:
            str: Phản hồi text từ agent, hoặc JSON string nếu không parse được.

        Ví dụ:
            ```python
                client = await CustomA2AClient.create(a2a_server_urls=["http://localhost:11001"])
                response = await client.call_remote_agent(
                    agent_name="Hello Good bye agent", message="Tạo lời chào cho Alice", meta={"allowed_agents": ["Hello Good bye agent"]}
                )
                print(response)
            ```
        """
        try:
            # Validate against effective_allowed_agents (original + caller's defaults).
            # Falls back to allowed_agents if _effective_allowed_agents is absent.
            effective = meta.get("_effective_allowed_agents") or meta.get("allowed_agents") or []
            if not (isinstance(effective, list) and all(isinstance(a, str) for a in effective)):
                raise ValueError
        except Exception:
            effective = []

        available_agents = list(set(effective) & set(self.agents.keys()))

        if agent_name not in available_agents:
            return f"Agent không tồn tại: {agent_name}. Danh sách agent có thể truy cập: {available_agents}"

        # Cấu hình timeout cho httpx client
        timeout_config = httpx.Timeout(
            timeout=self.default_timeout,
            connect=10.0,
            read=self.default_timeout,
            write=10.0,
            pool=5.0,
        )

        # Strip internal keys (prefixed with _) before forwarding to remote agent
        # so that e.g. _effective_allowed_agents (this agent's merged defaults)
        # does not leak into the remote agent's context.
        forwarded_meta = {k: v for k, v in meta.items() if not k.startswith("_")}

        # Determine the parent OTel context. This tool runs outside the LLM span block,
        # so in a remote agent task the current context may be empty (a2a routes are not
        # auto-instrumented). Prefer meta["otel_context"] (injected by the a2a caller) so
        # this span attaches to the caller's trace instead of starting a new root trace.
        _parent_ctx = propagate.extract(forwarded_meta.get("otel_context") or {})
        if not trace.get_current_span(_parent_ctx).get_span_context().is_valid:
            _parent_ctx = None

        # Span gốc của request (HTTP span FastAPI). Langfuse render input/output
        # và metadata ở mức trace từ root span, nên chunks cần được gắn lên cả
        # root span — giống cách MCP tool RAG gom chunks trong agent.py.
        _outer_root_span = trace.get_current_span()

        with _tracer.start_as_current_span(
            f"Call agent '{agent_name}'", context=_parent_ctx
        ) as _span:
            _span.set_attribute("gen_ai.operation.name", "invoke_agent")
            _span.set_attribute("agent.name", agent_name)
            _span.set_attribute("agent.url", str(self.agents[agent_name].url))
            _span.set_attribute("input.message", message)
            _span.set_attribute("gen_ai.input.messages", json.dumps(
                [{"role": "user", "content": message}], ensure_ascii=False
            ))
            _span.set_attribute("is_final_answer", is_final_answer)
            _span.set_attribute("meta", json.dumps(forwarded_meta, ensure_ascii=False))
            set_request_attributes(_span, forwarded_meta)

            # Inject trace context + baggage (session.id/user.id) vào meta gửi
            # đi để spans của remote agent ghép đúng trace và có session/user.
            carrier: dict[str, str] = {}
            propagate.inject(
                carrier,
                context=add_request_baggage(otel_context.get_current(), forwarded_meta),
            )
            forwarded_meta["otel_context"] = carrier
            on_chunk = meta.get("_on_chunk") if isinstance(meta, dict) else None

            async with httpx.AsyncClient(timeout=timeout_config) as httpx_client:
                agent_card = self.agents[agent_name]

                # Tạo A2A client với agent card
                client = A2AClient(httpx_client=httpx_client, agent_card=agent_card)

                # Chuẩn bị payload message theo chuẩn A2A
                send_message_payload = {
                    "message": {
                        "role": "user",
                        "parts": [{"kind": "text", "text": message}],
                        "messageId": uuid.uuid4().hex,
                    },
                    "metadata": forwarded_meta,
                }

                # Tạo request gửi đi dưới dạng streaming (SSE)
                request = SendStreamingMessageRequest(
                    id=str(uuid.uuid4()), params=MessageSendParams(**send_message_payload)
                )

                full_text_parts = []
                final_wrapped_text = None

                try:
                    async for event_response in client.send_message_streaming(request):
                        event = event_response.root.result
                        msg_obj = event if isinstance(event, Message) else (getattr(getattr(event, "status", None), "message", None) or getattr(event, "message", None))
                        if msg_obj and hasattr(msg_obj, "parts") and msg_obj.parts:
                            for part in msg_obj.parts:
                                part_obj = getattr(part, "root", part)
                                if hasattr(part_obj, "text") and part_obj.text:
                                    text_chunk = part_obj.text
                                    
                                    # Kiểm tra xem text_chunk có phải JSON bọc cuối cùng không.
                                    # Shape có thể là {"result", "additional_data"} (agent cũ)
                                    # hoặc có thêm "retrieval_results" (chunks RAG từ remote).
                                    is_wrapped_json = False
                                    try:
                                        parsed_check = json.loads(text_chunk)
                                        if isinstance(parsed_check, dict) and set(parsed_check.keys()) in (
                                            {"result", "additional_data"},
                                            {"result", "additional_data", "retrieval_results"},
                                        ):
                                            is_wrapped_json = True
                                            final_wrapped_text = text_chunk
                                    except Exception:
                                        pass

                                    if not is_wrapped_json:
                                        if not (isinstance(event, Message) and full_text_parts):
                                            full_text_parts.append(text_chunk)
                                            if on_chunk and callable(on_chunk):
                                                try:
                                                    if asyncio.iscoroutinefunction(on_chunk):
                                                        await on_chunk(text_chunk)
                                                    else:
                                                        on_chunk(text_chunk)
                                                except Exception as chunk_err:
                                                    logging.error(f"Lỗi khi gọi on_chunk: {chunk_err}")

                    raw_text = final_wrapped_text if final_wrapped_text is not None else "".join(full_text_parts)
                    processed = self._process_remote_response(raw_text)
                    _span.set_attribute("output.message", processed)
                    self._set_rag_chunk_attrs(_span, raw_text, outer_span=_outer_root_span)
                    return processed

                except Exception as stream_err:
                    logging.warning(f"Streaming không khả dụng từ agent '{agent_name}' ({stream_err}), đang thử fallback sang non-stream...")
                    try:
                        non_stream_req = SendMessageRequest(
                            id=str(uuid.uuid4()), params=MessageSendParams(**send_message_payload)
                        )
                        response = await client.send_message(non_stream_req)
                        response_dict = response.model_dump(mode="json", exclude_none=True)
                        if "result" in response_dict and "parts" in response_dict["result"]:
                            for part in response_dict["result"]["parts"]:
                                if "text" in part:
                                    processed = self._process_remote_response(part["text"])
                                    _span.set_attribute("output.message", processed)
                                    self._set_rag_chunk_attrs(_span, part["text"], outer_span=_outer_root_span)
                                    return processed
                        result = json.dumps(response_dict, indent=2)
                        _span.set_attribute("output.message", result)
                        return result
                    except Exception as e:
                        logging.error(f"Lỗi khi gọi remote agent '{agent_name}': {e}\n{traceback.format_exc()}")
                        result = str(e)
                        _span.set_attribute("output.message", result)
                        return result

    @staticmethod
    def build_announcement_prefix(additional_data: list | None) -> str:
        """Tạo phần announcement (mỗi announcement một dòng, dạng "(...)") để đặt lên đầu nội dung.

        Args:
            additional_data (list | None): Danh sách additional_data, mỗi phần tử có thể có key "announcement".

        Returns:
            str: Chuỗi announcement kết thúc bằng "\\n", hoặc chuỗi rỗng nếu không có announcement nào.
        """
        announcements = [
            f"({item['announcement']})"
            for item in (additional_data or [])
            if isinstance(item, dict) and item.get("announcement")
        ]
        return "\n".join(announcements) + "\n" if announcements else ""

    @staticmethod
    def _process_remote_response(text: str) -> str:
        """Xử lý phản hồi text từ remote agent để hỗ trợ additional_data.

        Nếu remote agent trả về JSON dạng {"result": ..., "additional_data": [...]}:
        - Lấy "announcement" của từng phần tử additional_data, đặt lên đầu nội dung
          (để host agent biết phần nào đã được hiển thị cho người dùng).
        - Trả về JSON dạng {"result": <nội dung kèm announcement>, "additional_data": [...]}.
          Định dạng này khớp với định dạng tool của MCP server, nên hàm invoke sẽ tự động:
            + đưa phần "result" (đã có announcement) vào nội dung tool mà LLM nhìn thấy
            + đính kèm "additional_data" vào new_messages để UI / agent phía trên tiếp tục dùng.

        Remote agent trả về JSON có thêm "retrieval_results" (chunks RAG): chấp nhận
        shape 3 keys nhưng JSON trả ra vẫn giữ shape 2 keys như cũ — chunks KHÔNG
        vào nội dung tool (LLM không thấy); chúng được gắn lên span "Call agent"
        bằng `_set_rag_chunk_attrs` (Langfuse metadata của host agent).

        Lưu ý: announcement luôn được thêm vào nội dung tool (để host LLM biết phần nào đã
        hiển thị cho người dùng, kể cả ở các lượt chat sau). Việc loại bỏ announcement khi
        forward thẳng câu trả lời cho người dùng (is_final_answer=True) do hàm invoke xử lý.

        Nếu không đúng định dạng trên, trả về nguyên text (tương thích ngược).

        Args:
            text (str): Nội dung text trả về từ remote agent.

        Returns:
            str: Nội dung đã xử lý (JSON string hoặc text gốc).
        """
        try:
            parsed = json.loads(text)
            wrapped_shapes = (
                {"result", "additional_data"},
                {"result", "additional_data", "retrieval_results"},
            )
            if not (isinstance(parsed, dict) and set(parsed.keys()) in wrapped_shapes):
                return text

            content = parsed["result"] or ""
            additional_data = parsed["additional_data"] or []

            content = (
                CustomA2AClient.build_announcement_prefix(additional_data) + content
            )

            return json.dumps(
                {"result": content, "additional_data": additional_data},
                ensure_ascii=False,
            )
        except Exception:
            return text

    @staticmethod
    def _set_rag_chunk_attrs(span, wrapped_text: str, outer_span=None) -> None:
        """Gắn chunks RAG lên span "Call agent" và root span của request.

        Đọc "retrieval_results" trong phản hồi bọc của remote agent, dedup theo
        chunk_id (thiếu chunk_id thì dùng file_path + chunk_idx) rồi set:
          - rag.retrieved_chunks: JSON string các chunks duy nhất
          - rag.chunks_count: số chunks
          - rag.top_score: score của chunk đứng đầu (nếu có)

        Root span (outer_span) là HTTP span của request — backend render metadata
        mức trace từ root span, nên chunks được gộp vào đó (nếu request gọi remote
        nhiều lần thì merge với chunks của các lần trước, vẫn dedup).

        Không có chunks hoặc span không recording -> không set gì. Lỗi parse bị nuốt
        (thuần quan sát, không được làm hỏng kết quả chat).
        """

        def _cid(c):
            return c.get("chunk_id") if c.get("chunk_id") is not None else (
                c.get("file_path", "") + str(c.get("chunk_idx", ""))
            )

        try:
            parsed = json.loads(wrapped_text)
            if not (
                isinstance(parsed, dict)
                and isinstance(parsed.get("retrieval_results"), list)
            ):
                return
            seen_chunk_ids = set()
            unique_chunks = []
            for c in parsed["retrieval_results"]:
                if not isinstance(c, dict):
                    continue
                if _cid(c) not in seen_chunk_ids:
                    seen_chunk_ids.add(_cid(c))
                    unique_chunks.append(c)

            if not unique_chunks:
                return

            # Root span: merge với chunks các lần gọi remote trước (nếu có).
            if outer_span is not None and outer_span is not span and outer_span.is_recording():
                merged_chunks = list(unique_chunks)
                existing = outer_span.attributes.get("rag.retrieved_chunks")
                if existing:
                    try:
                        prev_chunks = json.loads(existing)
                        prev_ids = {_cid(c) for c in prev_chunks if isinstance(c, dict)}
                        merged_chunks = [
                            c for c in prev_chunks if isinstance(c, dict)
                        ] + [c for c in unique_chunks if _cid(c) not in prev_ids]
                    except Exception:
                        merged_chunks = unique_chunks
                chunks_json = json.dumps(merged_chunks, ensure_ascii=False)
                outer_span.set_attribute("rag.retrieved_chunks", chunks_json)
                outer_span.set_attribute("rag.chunks_count", len(merged_chunks))
                if "score" in merged_chunks[0]:
                    outer_span.set_attribute("rag.top_score", float(merged_chunks[0]["score"]))

            if span.is_recording():
                chunks_json = json.dumps(unique_chunks, ensure_ascii=False)
                span.set_attribute("rag.retrieved_chunks", chunks_json)
                span.set_attribute("rag.chunks_count", len(unique_chunks))
                if "score" in unique_chunks[0]:
                    span.set_attribute("rag.top_score", float(unique_chunks[0]["score"]))
        except Exception:
            pass

    def get_filtered_tools(self, effective_allowed_agents: list[str]) -> dict[str, Tool]:
        """Tạo danh sách tool chỉ bao gồm các agent được phép.

        Args:
            effective_allowed_agents (list[str]): Danh sách tên các agent được phép sử dụng (đã merge với default_allowed_agents).

        Returns:
            dict[str, Tool]: dict tool chỉ chứa các agent hợp lệ.
        """
        available_agents = list(set(effective_allowed_agents) & set(self.agents.keys()))
        if not available_agents:
            return {}

        return {
            "call_agent": Tool(
                tool_name="call_agent",
                tool_define=self.get_tool_define(effective_allowed_agents),
                call_tool_function=lambda arguments, meta: self.call_remote_agent(
                    **arguments, meta=meta
                ),
            )
        }
