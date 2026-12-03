"""Dịch vụ tìm kiếm công trình học thuật qua OpenAlex API."""

from typing import Any

import httpx

from app.core.exceptions import ExternalServiceError


class ResearchSearchService:
    """Tìm kiếm tài liệu học thuật trực tiếp qua OpenAlex API."""

    def __init__(self, *, timeout: float = 8.0) -> None:
        self._timeout = timeout

    def search(self, query: str, *, max_results: int = 4) -> list[dict[str, Any]]:
        """Tìm kiếm công trình học thuật cho công cụ `web_search`."""
        cleaned = query.strip()
        if not cleaned:
            return []

        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.get(
                    "https://api.openalex.org/works",
                    params={"search": cleaned, "per-page": max_results},
                )
                resp.raise_for_status()
                works = (resp.json().get("results") or [])[:max_results]
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Lỗi kết nối OpenAlex API: {exc}") from exc

        results: list[dict[str, Any]] = []
        for work in works:
            title = work.get("display_name") or "Untitled Research Work"
            year = work.get("publication_year") or ""
            doi = work.get("doi") or work.get("id") or ""
            results.append(
                {
                    "title": f"{title} ({year})" if year else title,
                    "url": doi,
                    "snippet": f"Cited by {work.get('cited_by_count', 0)} works.",
                    "source": "openalex",
                }
            )
        return results
