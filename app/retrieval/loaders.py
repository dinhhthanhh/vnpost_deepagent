"""Bộ nạp tài liệu đa định dạng (PDF, DOCX, TXT, MD) và phân mảnh ngữ cảnh cho RAG."""

import io
from pathlib import Path

from docx import Document as DocxDocument
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from app.core.exceptions import DocumentProcessingError

SUPPORTED_TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".csv", ".json"}
SUPPORTED_DOC_EXTENSIONS = {".pdf", ".docx", *SUPPORTED_TEXT_EXTENSIONS}


def load_raw_documents_from_bytes(
    *,
    filename: str,
    raw_bytes: bytes,
    doc_id: str,
    extra_metadata: dict[str, str | int] | None = None,
) -> list[Document]:
    """Đọc nội dung thô từ byte tệp tải lên (PDF theo trang, DOCX theo đoạn, TXT/MD)."""
    if not raw_bytes:
        raise DocumentProcessingError(f"Tệp '{filename}' rỗng, không có dữ liệu để xử lý.")

    suffix = Path(filename).suffix.lower()
    base_meta: dict[str, str | int] = {
        "doc_id": doc_id,
        "source": filename,
        "file_type": suffix.lstrip(".") or "txt",
        **(extra_metadata or {}),
    }

    if suffix == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            pages: list[Document] = []
            for page_idx, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                if text:
                    pages.append(
                        Document(
                            page_content=text,
                            metadata={**base_meta, "page": page_idx},
                        )
                    )
            if not pages:
                raise DocumentProcessingError(
                    f"Không trích xuất được văn bản từ tệp PDF '{filename}'."
                )
            return pages
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Lỗi đọc tệp PDF '{filename}': {exc}") from exc

    if suffix == ".docx":
        try:
            docx_obj = DocxDocument(io.BytesIO(raw_bytes))
            paragraphs = [p.text.strip() for p in docx_obj.paragraphs if p.text.strip()]
            for table in docx_obj.tables:
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        paragraphs.append(" | ".join(cells))
            joined = "\n\n".join(paragraphs).strip()
            if not joined:
                raise DocumentProcessingError(f"Tệp DOCX '{filename}' không chứa văn bản.")
            return [Document(page_content=joined, metadata={**base_meta, "page": 1})]
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Lỗi đọc tệp DOCX '{filename}': {exc}") from exc

    if suffix in SUPPORTED_TEXT_EXTENSIONS or not suffix:
        try:
            decoded = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            decoded = raw_bytes.decode("utf-8", errors="replace")
        cleaned = decoded.strip()
        if not cleaned:
            raise DocumentProcessingError(f"Tệp văn bản '{filename}' không có nội dung.")
        return [Document(page_content=cleaned, metadata={**base_meta, "page": 1})]

    raise DocumentProcessingError(
        f"Định dạng '{suffix}' chưa được hỗ trợ. Hỗ trợ: PDF, DOCX, TXT, MD."
    )


def split_documents_into_chunks(
    documents: list[Document],
    *,
    chunk_size: int = 900,
    chunk_overlap: int = 150,
) -> list[Document]:
    """Chia nhỏ tài liệu thành các đoạn có chồng lấp và gắn chỉ mục `chunk_index` phục vụ trích dẫn."""
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n## ", "\n### ", "\n\n", "\n", ". ", " "],
    )
    chunks = splitter.split_documents(documents)
    for idx, chunk in enumerate(chunks, start=1):
        source = chunk.metadata.get("source", "unknown")
        page = chunk.metadata.get("page", 1)
        chunk.metadata["chunk_index"] = idx
        chunk.metadata["citation"] = f"[Nguồn: {source}, trang {page}, chunk {idx}]"
    return chunks
