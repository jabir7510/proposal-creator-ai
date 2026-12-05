"""Includes every module in app/api/v1 that defines `router` (no shared list to edit)."""

import importlib
import pkgutil

from fastapi import APIRouter

import app.api.v1 as package

api_router = APIRouter(prefix="/api/v1")
for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
    if info.name == "router":
        continue
    module = importlib.import_module(f"{package.__name__}.{info.name}")
    if hasattr(module, "router"):
        api_router.include_router(module.router)
