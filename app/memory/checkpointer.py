"""Quản lý Persistence của LangGraph 1.2: Checkpointer (ngắn hạn) & BaseStore (bộ nhớ dài hạn)."""

from dataclasses import dataclass

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres import PostgresStore
from psycopg_pool import ConnectionPool

ALLOWED_CHECKPOINT_TYPES: list[tuple[str, str]] = [
    ("app.core.agent_config", "Principal"),
    ("app.graphs.router_graph", "AgentTask"),
    ("app.graphs.router_graph", "RoutingPlan"),
    ("app.graphs.document_graph", "VerificationResult"),
]


@dataclass
class PersistenceManager:
    """Nắm giữ Checkpointer (lưu trạng thái đồ thị theo thread) và BaseStore (lưu ký ức liên phiên)."""

    checkpointer: BaseCheckpointSaver
    store: BaseStore
    pool: ConnectionPool | None = None
    backend_name: str = "memory"

    def close(self) -> None:
        """Đóng nhóm kết nối PostgreSQL an toàn khi tắt máy chủ ứng dụng."""
        if self.pool is not None:
            self.pool.close()


def build_checkpoint_serializer() -> JsonPlusSerializer:
    """Khởi tạo bộ tuần tự hóa msgpack có danh sách kiểu cho phép tường minh."""
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_CHECKPOINT_TYPES)


def create_memory_checkpointer() -> BaseCheckpointSaver:
    """Tạo bộ lưu ảnh chụp trạng thái trên RAM phục vụ kiểm thử và chạy cục bộ."""
    return InMemorySaver(serde=build_checkpoint_serializer())


def create_memory_store() -> BaseStore:
    """Tạo kho lưu trữ khóa-giá trị liên phiên trên RAM cho MemoryAgent và Deep Agents."""
    return InMemoryStore()


def create_persistence(database_url: str | None = None) -> PersistenceManager:
    """Khởi tạo đồng thời PostgresSaver + PostgresStore hoặc lùi về bộ nhớ trong khi để trống."""
    cleaned_url = (database_url or "").strip()
    if not cleaned_url:
        return PersistenceManager(
            checkpointer=create_memory_checkpointer(),
            store=create_memory_store(),
            pool=None,
            backend_name="memory",
        )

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
