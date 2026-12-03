"""Đọc tài liệu nhiều định dạng (PDF, DOCX, TXT, MD), làm sạch văn bản và chia nhỏ thành từng đoạn cho RAG."""

import io
import re
from pathlib import Path

from docx import Document as DocxDocument
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from app.core.exceptions import DocumentProcessingError

SUPPORTED_TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".csv", ".json"}
SUPPORTED_DOC_EXTENSIONS = {".pdf", ".docx", *SUPPORTED_TEXT_EXTENSIONS}

# Ký tự điều khiển vô nghĩa thường xuất hiện khi trích xuất PDF (giữ lại xuống dòng \n và tab \t)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_SPACES_RE = re.compile(r"[ \t]{2,}")
_MULTI_NEWLINES_RE = re.compile(r"\n{3,}")


def _clean_text(text: str) -> str:
    """Làm sạch văn bản trích xuất: chuẩn hóa xuống dòng, bỏ ký tự điều khiển và gộp khoảng trắng thừa."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    cleaned = _MULTI_SPACES_RE.sub(" ", cleaned)
    cleaned = "\n".join(line.strip() for line in cleaned.split("\n"))
    return _MULTI_NEWLINES_RE.sub("\n\n", cleaned).strip()


def _load_pdf(filename: str, raw_bytes: bytes, base_meta: dict[str, str | int]) -> list[Document]:
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [
            Document(page_content=text, metadata={**base_meta, "page": page_idx})
            for page_idx, page in enumerate(reader.pages, start=1)
            if (text := _clean_text(page.extract_text() or ""))
        ]
    except Exception as exc:
        raise DocumentProcessingError(f"Lỗi đọc tệp PDF '{filename}': {exc}") from exc
    if not pages:
        raise DocumentProcessingError(f"Không trích xuất được văn bản từ tệp PDF '{filename}'.")
    return pages


def _load_docx(filename: str, raw_bytes: bytes, base_meta: dict[str, str | int]) -> list[Document]:
    try:
        docx_obj = DocxDocument(io.BytesIO(raw_bytes))
        paragraphs = [_clean_text(p.text) for p in docx_obj.paragraphs if p.text.strip()]
        for table in docx_obj.tables:
            for row in table.rows:
                cells = [_clean_text(c.text) for c in row.cells if c.text.strip()]
                if cells:
                    paragraphs.append(" | ".join(cells))
        joined = _clean_text("\n\n".join(paragraphs))
    except Exception as exc:
        raise DocumentProcessingError(f"Lỗi đọc tệp DOCX '{filename}': {exc}") from exc
    if not joined:
        raise DocumentProcessingError(f"Tệp DOCX '{filename}' không chứa văn bản.")
    return [Document(page_content=joined, metadata={**base_meta, "page": 1})]


def _load_text(filename: str, raw_bytes: bytes, base_meta: dict[str, str | int]) -> list[Document]:
    cleaned = _clean_text(raw_bytes.decode("utf-8", errors="replace"))
    if not cleaned:
        raise DocumentProcessingError(f"Tệp văn bản '{filename}' không có nội dung.")
    return [Document(page_content=cleaned, metadata={**base_meta, "page": 1})]


def load_raw_documents_from_bytes(
    *,
    filename: str,
    raw_bytes: bytes,
    doc_id: str,
    extra_metadata: dict[str, str | int] | None = None,
) -> list[Document]:
    """Giải mã dữ liệu nhị phân của tệp tải lên (PDF theo từng trang, DOCX gồm cả bảng, TXT/MD)."""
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
        return _load_pdf(filename, raw_bytes, base_meta)
    if suffix == ".docx":
        return _load_docx(filename, raw_bytes, base_meta)
    if suffix in SUPPORTED_TEXT_EXTENSIONS or not suffix:
        return _load_text(filename, raw_bytes, base_meta)

    raise DocumentProcessingError(
        f"Định dạng '{suffix}' chưa được hỗ trợ. Hỗ trợ: PDF, DOCX, TXT, MD."
    )


def split_documents_into_chunks(
    documents: list[Document],
    *,
    chunk_size: int = 900,
    chunk_overlap: int = 150,
) -> list[Document]:
    """Chia tài liệu dài thành các đoạn nhỏ có phần gối đầu và gắn nhãn trích dẫn cho từng đoạn."""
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
