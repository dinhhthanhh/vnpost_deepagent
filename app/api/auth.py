"""Xác thực định danh người dùng `Principal` từ HTTP Header `X-User-Id` tại tầng FastAPI."""

from typing import Annotated

from fastapi import Header, HTTPException, Request

from app.core.agent_config import Principal
from app.core.config import Settings, get_settings


def resolve_principal(
    request: Request,
    x_user_id: Annotated[str | None, Header()] = None,
) -> Principal:
    """Trích xuất mã người dùng từ header `X-User-Id` (dùng mặc định từ Settings nếu bỏ trống)."""
    cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
    user_id = (x_user_id or cfg.default_user_id).strip()
    if not user_id:
        raise HTTPException(status_code=400, detail="Thiếu định danh người dùng (`X-User-Id`).")
    return Principal(user_id=user_id)
