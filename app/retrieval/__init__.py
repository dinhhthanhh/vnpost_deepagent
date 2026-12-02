"""Retrieval-Augmented Generation (RAG) module: BGE-M3 Embeddings, Qwen3-Reranker, Loaders & Store."""

from app.retrieval.embeddings import (
    DeterministicHashEmbeddings,
    VNPostBgeM3Embeddings,
    create_embeddings,
)
from app.retrieval.loaders import load_raw_documents_from_bytes, split_documents_into_chunks
from app.retrieval.reranker import VNPostQwenReranker, create_reranker
from app.retrieval.vector_store import KnowledgeBaseManager

__all__ = [
    "DeterministicHashEmbeddings",
    "KnowledgeBaseManager",
    "VNPostBgeM3Embeddings",
    "VNPostQwenReranker",
    "create_embeddings",
    "create_reranker",
    "load_raw_documents_from_bytes",
    "split_documents_into_chunks",
]
