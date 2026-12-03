"""Tích hợp Embedding BGE-M3 (`https://ai.vnpost.vn/vllm-bge-m3/v1/embeddings`) chuẩn LangChain."""

from typing import Any

import httpx
from langchain_core.embeddings import Embeddings

from app.core.config import Settings, get_settings
from app.core.exceptions import ExternalServiceError


class VNPostBgeM3Embeddings(Embeddings):
    """Adapter gọi trực tiếp `/v1/embeddings` trên cụm vLLM BGE-M3 của VNPost."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "no-key",
        model: str = "",
        timeout: float = 15.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model.strip()
        self._discovered_model: str | None = None
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key and self._api_key != "no-key":
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _discover_model_id(self, client: httpx.Client) -> str | None:
        if self._discovered_model:
            return self._discovered_model
        try:
            resp = client.get(f"{self._base_url}/models", headers=self._headers())
            if resp.status_code == 200:
                items = resp.json().get("data") or []
                if items and items[0].get("id"):
                    self._discovered_model = str(items[0]["id"])
                    return self._discovered_model
        except httpx.HTTPError:
            return None
        return None

    def _request_vectors(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        url = (
            self._base_url
            if self._base_url.endswith("/embeddings")
            else f"{self._base_url}/embeddings"
        )
        payload: dict[str, Any] = {"input": texts if len(texts) > 1 else texts[0]}
        if self._model:
            payload["model"] = self._model

        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, headers=self._headers(), json=payload)
                if resp.status_code in {400, 404, 422} and "model" not in payload:
                    discovered = self._discover_model_id(client)
                    if discovered:
                        payload["model"] = discovered
                        resp = client.post(url, headers=self._headers(), json=payload)
                resp.raise_for_status()
                body = resp.json()
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Lỗi kết nối vLLM BGE-M3 Embeddings: {exc}") from exc

        data = sorted(body.get("data") or [], key=lambda item: item.get("index", 0))
        if not data:
            raise ExternalServiceError("API BGE-M3 trả về danh sách vector rỗng.")
        return [list(item["embedding"]) for item in data]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Nhúng danh sách đoạn tài liệu qua vLLM BGE-M3."""
        return self._request_vectors(texts)

    def embed_query(self, text: str) -> list[float]:
        """Nhúng câu hỏi truy xuất qua vLLM BGE-M3."""
        vectors = self._request_vectors([text])
        return vectors[0]


def create_embeddings(settings: Settings | None = None) -> Embeddings:
    """Khởi tạo bộ nhúng BGE-M3 kết nối tới cụm vLLM nội bộ của VNPost."""
    cfg = settings or get_settings()
    return VNPostBgeM3Embeddings(
        base_url=cfg.embedding_base_url,
        api_key=cfg.embedding_api_key.get_secret_value(),
        model=cfg.embedding_model,
        timeout=cfg.embedding_timeout,
    )
