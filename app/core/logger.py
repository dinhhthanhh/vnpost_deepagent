"""Nhật ký hệ thống (Structured Logging) và bộ thu thập Trace/Token/Latency cho thực nghiệm."""

import json
import logging
import os
import threading
import time
from typing import Any
from uuid import UUID

from langchain.messages import ToolMessage
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

TRACED_GRAPH_NODES = frozenset(
    {
        "router",
        "clarify",
        "synthesize",
        "classify",
        "plan",
        "retrieve",
        "analyze",
        "compare",
        "verify",
    }
)


def get_logger(name: str = "agent_framework") -> logging.Logger:
    """Khởi tạo logger chuẩn hóa cho toàn bộ nền tảng."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def configure_langsmith_env(*, enabled: bool, project: str) -> None:
    """Kích hoạt biến môi trường LangSmith Tracing khi được bật trong Settings."""
    if enabled:
        os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
        os.environ.setdefault("LANGCHAIN_PROJECT", project)


def _parse_json_safe(value: Any) -> Any:
    if isinstance(value, str) and value.strip().startswith(("{", "[")):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


class TraceCallback(BaseCallbackHandler):
    """Thu thập nhật ký từng bước (Node, Middleware, LLM, Tool, Token usage, Latency)."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._t0 = time.perf_counter()
        self._starts: dict[UUID, float] = {}
        self._by_run: dict[UUID, dict[str, Any]] = {}
        self._watched_nodes: dict[UUID, str] = {}
        self.steps: list[dict[str, Any]] = []
        self.input_tokens: int = 0
        self.output_tokens: int = 0
        self.llm_calls: int = 0
        self.tool_calls_count: int = 0
        self.tool_errors_count: int = 0

    @property
    def total_tokens(self) -> int:
        """Tổng số token tiêu thụ trong toàn bộ lượt thực thi."""
        return self.input_tokens + self.output_tokens

    def _append(self, item: dict[str, Any]) -> dict[str, Any]:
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
        if not node or kwargs.get("name") != node:
            return
        if node in TRACED_GRAPH_NODES or "Middleware" in node or node == "tools":
            with self._lock:
                self._starts[run_id] = time.perf_counter()
                self._watched_nodes[run_id] = str(node)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            node = self._watched_nodes.pop(run_id, None)
            if not node:
                return
            duration = round((time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2)

            if node in TRACED_GRAPH_NODES and isinstance(outputs, dict):
                info: dict[str, Any] = {
                    "type": "node",
                    "name": node,
                    "duration_ms": duration,
                    "status": "success",
                }
                if node == "router" and outputs.get("plan") is not None:
                    plan = outputs["plan"]
                    info["output"] = plan.model_dump() if hasattr(plan, "model_dump") else str(plan)
                elif node == "synthesize" and "final_answer" in outputs:
                    used_llm = any(s.get("node") == "synthesize" for s in self.steps)
                    info["mode"] = "llm_merge" if used_llm else "pass_through"
                elif node == "verify" and "verification" in outputs:
                    info["output"] = outputs["verification"]
                self._append(info)
                return

            if not isinstance(outputs, dict) or not outputs:
                return

            msgs = outputs.get("messages") or []
            if node.startswith(("PIIMiddleware", "SummarizationMiddleware", "TodoListMiddleware")) and msgs or node.startswith(("ToolCallLimitMiddleware", "ModelCallLimitMiddleware")) and msgs:
                self._append(
                    {
                        "type": "middleware",
                        "name": node.split(".")[0].split("[")[0],
                        "duration_ms": duration,
                        "status": "triggered",
                        "output": msgs[-1].text if hasattr(msgs[-1], "text") else str(msgs[-1]),
                    }
                )
            elif node == "tools":
                for msg in msgs:
                    if isinstance(msg, ToolMessage) and msg.status == "error":
                        self.tool_errors_count += 1
                        self._append(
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
        node = (metadata or {}).get("langgraph_node") or ""
        prompt_chars = sum(len(str(getattr(m, "content", ""))) for batch in (messages or []) for m in batch)
        with self._lock:
            self.llm_calls += 1
            self._starts[run_id] = time.perf_counter()
            entry: dict[str, Any] = {"type": "llm", "name": name, "_prompt_chars": prompt_chars}
            if node:
                entry["node"] = node
            self._by_run[run_id] = self._append(entry)

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        msg = (
            response.generations[0][0].message
            if response.generations and response.generations[0]
            else None
        )
        calls = getattr(msg, "tool_calls", None) or []
        usage = getattr(msg, "usage_metadata", None) or {}
        with self._lock:
            step = self._by_run.get(run_id)
            if not step:
                return
            prompt_chars = int(step.pop("_prompt_chars", 0))
            in_tok = int(usage.get("input_tokens") or max(1, prompt_chars // 4))
            out_text = msg.text if (msg and hasattr(msg, "text")) else ""
            out_tok = int(usage.get("output_tokens") or max(1, (len(out_text) + len(str(calls))) // 4))
            self.input_tokens += in_tok
            self.output_tokens += out_tok

            step["duration_ms"] = round(
                (time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2
            )
            step["status"] = "success"
            step["tokens"] = {"input": in_tok, "output": out_tok}
            if calls:
                step["tool_calls"] = [{"name": c["name"], "args": c.get("args", {})} for c in calls]
            elif out_text:
                step["output"] = out_text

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
            else _parse_json_safe(input_str)
        )
        with self._lock:
            self.tool_calls_count += 1
            self._starts[run_id] = time.perf_counter()
            self._by_run[run_id] = self._append(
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
                step["output"] = _parse_json_safe(raw)

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            self.tool_errors_count += 1
            step = self._by_run.get(run_id)
            if step:
                step["duration_ms"] = round(
                    (time.perf_counter() - self._starts.pop(run_id, self._t0)) * 1000, 2
                )
                step["status"] = "error"
                step["error"] = f"{type(error).__name__}: {error}"

    def total_ms(self) -> float:
        """Tổng độ trễ thực thi từ đầu lượt gọi (ms)."""
        return round((time.perf_counter() - self._t0) * 1000, 2)
