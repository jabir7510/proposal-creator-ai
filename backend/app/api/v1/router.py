from fastapi import APIRouter

from app.api.v1 import admin_users, audit, auth, chat, health, prospects

api_router = APIRouter(prefix="/api/v1")
for module in (health, auth, prospects, chat, admin_users, audit):
    api_router.include_router(module.router)
