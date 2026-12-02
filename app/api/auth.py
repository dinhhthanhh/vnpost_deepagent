"""Xác thực định danh `Principal` từ HTTP Headers tại tầng cổng giao tiếp FastAPI."""

from typing import Annotated, cast

from fastapi import Header, HTTPException, Request

from app.core.agent_config import ROLE_ALLOWED_AGENTS, Principal, RoleType
from app.core.config import Settings, get_settings


def resolve_principal(
    request: Request,
    x_user_id: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header()] = None,
    x_user_role: Annotated[str | None, Header()] = None,
) -> Principal:
    """Trích xuất người dùng, đơn vị và vai trò từ tiêu đề HTTP; từ chối vai trò sai định dạng."""
    cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
    user_id = (x_user_id or cfg.default_user_id).strip()
    tenant_id = (x_tenant_id or cfg.default_tenant_id).strip()
    raw_role = (x_user_role or cfg.default_role).strip().lower()

    if raw_role not in ROLE_ALLOWED_AGENTS:
        raise HTTPException(
            status_code=400,
            detail="Vai trò không hợp lệ; chỉ chấp nhận customer, operator hoặc manager.",
        )
    if not user_id or not tenant_id:
        raise HTTPException(status_code=400, detail="Thiếu định danh người dùng hoặc đơn vị.")

    return Principal(
        user_id=user_id,
        tenant_id=tenant_id,
        role=cast(RoleType, raw_role),
    )
