"""Tích hợp Embedding BGE-M3 (`https://ai.vnpost.vn/vllm-bge-m3/v1/embeddings`) chuẩn LangChain."""

import hashlib
import math
import re
from typing import Any

import httpx
from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings

from app.core.config import Settings, get_settings
from app.core.exceptions import ExternalServiceError

TOKEN_RE = re.compile(r"\w+", flags=re.UNICODE)


class DeterministicHashEmbeddings(Embeddings):
    """Bộ nhúng cục bộ tất định dựa trên từ vựng & ký tự n-gram (dùng cho offline/test/fallback)."""

    def __init__(self, dim: int = 256) -> None:
        self._dim = dim

    def _encode(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        lowered = text.casefold()
        words = TOKEN_RE.findall(lowered)
        features: list[tuple[str, float]] = [(w, 2.0) for w in words]
        for idx in range(len(words) - 1):
            features.append((f"{words[idx]}_{words[idx + 1]}", 2.5))
        compact = re.sub(r"\s+", " ", lowered).strip()
        for idx in range(max(0, len(compact) - 3)):
            features.append((compact[idx : idx + 4], 0.5))

        if not features:
            vec[0] = 1.0
            return vec

        for token, weight in features:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Nhúng danh sách văn bản thành vector đơn vị."""
        return [self._encode(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        """Nhúng câu truy vấn thành vector đơn vị."""
        return self._encode(text)


class VNPostBgeM3Embeddings(Embeddings):
    """Adapter gọi trực tiếp `/v1/embeddings` trên cụm vLLM BGE-M3 của VNPost."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "no-key",
        model: str = "",
        timeout: float = 15.0,
        fallback_local: bool = True,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model.strip()
        self._discovered_model: str | None = None
        self._timeout = timeout
        self._fallback = DeterministicHashEmbeddings() if fallback_local else None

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
            if self._fallback is not None:
                return self._fallback.embed_documents(texts)
            raise ExternalServiceError(f"Lỗi kết nối vLLM BGE-M3 Embeddings: {exc}") from exc

        data = sorted(body.get("data") or [], key=lambda item: item.get("index", 0))
        if not data:
            if self._fallback is not None:
                return self._fallback.embed_documents(texts)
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
    """Khởi tạo mô hình Embedding theo cấu hình (`vnpost_bge_m3`, `openai` hoặc `local_hash`)."""
    cfg = settings or get_settings()
    if cfg.embedding_provider == "local_hash":
        return DeterministicHashEmbeddings()
    if cfg.embedding_provider == "openai":
        return OpenAIEmbeddings(
            model=cfg.embedding_model or "text-embedding-3-small",
            base_url=cfg.embedding_base_url,
            api_key=cfg.embedding_api_key.get_secret_value(),
            check_embedding_ctx_length=False,
        )
    return VNPostBgeM3Embeddings(
        base_url=cfg.embedding_base_url,
        api_key=cfg.embedding_api_key.get_secret_value(),
        model=cfg.embedding_model,
        timeout=cfg.embedding_timeout,
        fallback_local=cfg.embedding_fallback_local,
    )
