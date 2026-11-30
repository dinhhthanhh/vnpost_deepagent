"""Khởi chạy dịch vụ API hội thoại với trợ lý thời tiết và trả nhật ký thực thi từng bước."""

import json
import threading
import time
from typing import Any, Literal
from uuid import UUID, uuid4

import uvicorn
from fastapi import FastAPI, HTTPException
from langchain.messages import HumanMessage, ToolMessage
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.outputs import LLMResult
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from vnpost_agent_lab.agents.weather_agent import build_weather_agent
from vnpost_agent_lab.config.settings import get_settings
from vnpost_agent_lab.core.model_factory import get_chat_model
from vnpost_agent_lab.core.schemas import ApprovalRequest, ChatRequest, ChatResponse


def _parse_json(value: Any) -> Any:
    """Chuyển chuỗi văn bản định dạng JSON thành cấu trúc dữ liệu gốc để hiển thị trực quan."""
    if isinstance(value, str) and value.strip().startswith(("{", "[")):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


class TraceCallback(BaseCallbackHandler):
    """Ghi lại tuần tự các bước kiểm soát middleware, suy luận mô hình và thực thi công cụ."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._t0 = time.perf_counter()
        self._starts: dict[UUID, float] = {}
        self._by_run: dict[UUID, dict[str, Any]] = {}
        self._watched_nodes: dict[UUID, str] = {}
        self.steps: list[dict[str, Any]] = []

    def _append_step(self, item: dict[str, Any]) -> dict[str, Any]:
        step = {"step": len(self.steps) + 1, **item}
        self.steps.append(step)
        return step

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        node = (metadata or {}).get("langgraph_node")
        if node and kwargs.get("name") == node and ("Middleware" in node or node == "tools"):
            with self._lock:
                self._starts[run_id] = time.perf_counter()
                self._watched_nodes[run_id] = str(node)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            node = self._watched_nodes.pop(run_id, None)
            if not node:
                return
            duration = round((time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2)
            if not isinstance(outputs, dict) or not outputs:
                return

            msgs = outputs.get("messages") or []
            if node.startswith(("PIIMiddleware", "SummarizationMiddleware")) and msgs:
                self._append_step(
                    {
                        "type": "middleware",
                        "name": node.split(".")[0],
                        "duration_ms": duration,
                        "status": "triggered",
                        "output": msgs[-1].text,
                    }
                )
            elif node.startswith("ToolCallLimitMiddleware"):
                if msgs:
                    self._append_step(
                        {
                            "type": "middleware",
                            "name": "ToolCallLimitMiddleware",
                            "duration_ms": duration,
                            "status": "triggered",
                            "output": msgs[-1].text,
                        }
                    )
                elif "run_tool_call_count" in outputs:
                    count = outputs["run_tool_call_count"].get("__all__", 0)
                    self._append_step(
                        {
                            "type": "middleware",
                            "name": "ToolCallLimitMiddleware",
                            "duration_ms": duration,
                            "status": "checked",
                            "output": {"run_tool_calls": count, "run_limit": 4},
                        }
                    )
            elif node == "tools":
                for msg in msgs:
                    if isinstance(msg, ToolMessage) and msg.status == "error":
                        self._append_step(
                            {
                                "type": "middleware",
                                "name": "ToolErrorMiddleware",
                                "duration_ms": 0.0,
                                "status": "triggered",
                                "output": msg.text,
                            }
                        )

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: Any,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        name = (metadata or {}).get("ls_model_name") or "llm"
        with self._lock:
            self._starts[run_id] = time.perf_counter()
            self._by_run[run_id] = self._append_step({"type": "llm", "name": name})

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        msg = (
            response.generations[0][0].message
            if response.generations and response.generations[0]
            else None
        )
        calls = getattr(msg, "tool_calls", None) or []
        with self._lock:
            step = self._by_run.get(run_id)
            if not step:
                return
            step["duration_ms"] = round(
                (time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2
            )
            step["status"] = "success"
            if calls:
                step["tool_calls"] = [{"name": c["name"], "args": c.get("args", {})} for c in calls]
            elif msg and msg.text:
                step["output"] = msg.text

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        args = (
            {k: v for k, v in inputs.items() if k != "runtime"}
            if isinstance(inputs, dict)
            else _parse_json(input_str)
        )
        with self._lock:
            self._starts[run_id] = time.perf_counter()
            self._by_run[run_id] = self._append_step(
                {"type": "tool", "name": serialized.get("name", "tool"), "args": args}
            )

    def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        raw = output.content if isinstance(output, ToolMessage) else output
        is_err = isinstance(output, ToolMessage) and output.status == "error"
        with self._lock:
            step = self._by_run.get(run_id)
            if step:
                step["duration_ms"] = round(
                    (time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2
                )
                step["status"] = "error" if is_err else "success"
                step["output"] = _parse_json(raw)

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            step = self._by_run.get(run_id)
            if step:
                step["duration_ms"] = round(
                    (time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2
                )
                step["status"] = "error"
                step["error"] = f"{type(error).__name__}: {error}"

    def total_ms(self) -> float:
        return round((time.perf_counter() - self._t0) * 1000, 2)


def create_app(model: BaseChatModel | None = None) -> FastAPI:
    """Khởi tạo ứng dụng FastAPI cung cấp các điểm cuối hỏi đáp với trợ lý thời tiết."""
    cfg = get_settings()
    agent = build_weather_agent(model or get_chat_model(cfg))

    def _execute(payload: Any, thread_id: str, user_id: str) -> ChatResponse:
        tracer = TraceCallback()
        config: RunnableConfig = {
            "configurable": {"thread_id": thread_id},
            "metadata": {"user_id": user_id},
            "callbacks": [tracer],
        }
        try:
            result = agent.invoke(payload, config=config)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Lỗi thực thi Agent: {exc}") from exc

        interrupts = [
            req
            for item in result.get("__interrupt__", ())
            if isinstance(getattr(item, "value", None), dict)
            for req in item.value.get("action_requests", [])
        ] or None
        if interrupts:
            tracer.steps.append(
                {
                    "step": len(tracer.steps) + 1,
                    "type": "middleware",
                    "name": "HumanInTheLoopMiddleware",
                    "duration_ms": 0.0,
                    "status": "interrupted",
                    "output": interrupts,
                }
            )

        status: Literal["completed", "interrupted"] = "interrupted" if interrupts else "completed"
        messages = result.get("messages", [])
        answer = messages[-1].text if messages and not interrupts else ""
        return ChatResponse(
            thread_id=thread_id,
            user_id=user_id,
            status=status,
            answer=answer,
            total_duration_ms=tracer.total_ms(),
            interrupt_requests=interrupts,
            trace=tracer.steps,
        )

    fastapi_app = FastAPI(title="VNPost Weather Agent API", version="0.1.0")

    @fastapi_app.get("/health")
    def health_check() -> dict[str, str]:
        """Kiểm tra trạng thái sẵn sàng của dịch vụ."""
        return {"status": "ok", "model": cfg.llm_model}

    @fastapi_app.post("/chat", response_model=ChatResponse)
    def chat(req: ChatRequest) -> ChatResponse:
        """Gửi câu hỏi tới trợ lý thời tiết và nhận câu trả lời kèm nhật ký gọi công cụ."""
        thread_id = req.thread_id or f"session-{uuid4().hex[:8]}"
        user_id = req.user_id or cfg.default_user_id
        return _execute({"messages": [HumanMessage(content=req.message)]}, thread_id, user_id)

    @fastapi_app.post("/chat/approve", response_model=ChatResponse)
    def approve_action(req: ApprovalRequest) -> ChatResponse:
        """Xác nhận đồng ý hoặc từ chối thao tác lưu thành phố mặc định đang chờ duyệt."""
        user_id = req.user_id or cfg.default_user_id
        decision = (
            {"type": "approve"}
            if req.approved
            else {"type": "reject", "message": "Người dùng từ chối thực hiện."}
        )
        return _execute(Command(resume={"decisions": [decision]}), req.thread_id, user_id)

    return fastapi_app


app = create_app()


def main() -> None:
    """Khởi chạy máy chủ web API."""
    cfg = get_settings()
    uvicorn.run("vnpost_agent_lab.main:app", host=cfg.app_host, port=cfg.app_port)


if __name__ == "__main__":
    main()
