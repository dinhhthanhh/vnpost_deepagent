"""Quản lý lưu trữ trạng thái hội thoại và bộ nhớ dài hạn trên PostgreSQL (`PostgresSaver` & `PostgresStore`)."""

from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.postgres import PostgresStore
from langgraph.types import StateSnapshot
from psycopg_pool import ConnectionPool

from app.core.exceptions import ConfigurationError

# Cho phép JsonPlusSerializer lưu/khôi phục các kiểu dữ liệu tùy chỉnh nằm trong state LangGraph
ALLOWED_CHECKPOINT_TYPES: list[tuple[str, str]] = [
    ("app.core.agent_config", "Principal"),
    ("app.graphs.router_graph", "AgentTask"),
    ("app.graphs.router_graph", "RoutingPlan"),
]


@dataclass
class PersistenceManager:
    """Giữ chung bộ lưu trạng thái phiên (Checkpointer), bộ nhớ dài hạn (Store) và pool PostgreSQL."""

    checkpointer: BaseCheckpointSaver
    store: BaseStore
    pool: ConnectionPool
    backend_name: str = "postgres"

    def close(self) -> None:
        """Đóng pool kết nối PostgreSQL an toàn khi dừng máy chủ."""
        if self.pool is not None:
            self.pool.close()


def build_checkpoint_serializer() -> JsonPlusSerializer:
    """Tạo bộ mã hóa/giải mã checkpoint chấp nhận rõ danh sách kiểu dữ liệu tùy chỉnh của hệ thống."""
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_CHECKPOINT_TYPES)


def snapshot_has_interrupt(snapshot: StateSnapshot) -> bool:
    """Kiểm tra bản chụp trạng thái (kể cả subgraph con) có đang dừng chờ con người duyệt hay không."""
    return bool(
        snapshot.interrupts or any(getattr(task, "interrupts", ()) for task in snapshot.tasks)
    )


def has_pending_interrupt(graph: CompiledStateGraph[Any, Any, Any, Any], thread_id: str) -> bool:
    """Kiểm tra phiên `thread_id` có đang tạm dừng ở điểm `interrupt()` hay không."""
    # Bắt buộc truyền subgraphs=True vì nút interrupt() có thể nằm bên trong subgraph như document_workflow
    snapshot = graph.get_state({"configurable": {"thread_id": thread_id}}, subgraphs=True)
    return snapshot_has_interrupt(snapshot)


def create_persistence(database_url: str) -> PersistenceManager:
    """Khởi tạo `PostgresSaver` (nhớ ngắn hạn theo phiên) và `PostgresStore` (nhớ dài hạn) trên PostgreSQL."""
    cleaned_url = database_url.strip()
    if not cleaned_url:
        raise ConfigurationError(
            "Thiếu DATABASE_URL. Hệ thống production yêu cầu kết nối PostgreSQL."
        )

    # LangGraph yêu cầu autocommit=True để setup() tạo bảng/index đồng thời và prepare_threshold=0 tránh xung đột statement
    pool = ConnectionPool(
        conninfo=cleaned_url,
        max_size=20,
        kwargs={"autocommit": True, "prepare_threshold": 0},
        open=True,
    )
    checkpointer = PostgresSaver(pool, serde=build_checkpoint_serializer())
    checkpointer.setup()

    store = PostgresStore(pool)
    store.setup()

    return PersistenceManager(
        checkpointer=checkpointer,
        store=store,
        pool=pool,
        backend_name="postgres",
    )
