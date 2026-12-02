"""API routers aggregation."""

from fastapi import APIRouter

from app.api.routes.agents import agents_router
from app.api.routes.chat import chat_router
from app.api.routes.documents import documents_router

api_router = APIRouter()
api_router.include_router(chat_router)
api_router.include_router(documents_router)
api_router.include_router(agents_router)

__all__ = ["api_router"]
