# -*- coding: utf-8 -*-
"""首页聚合接口：一次请求返回看板所需的全部数据，带短 TTL 内存缓存。"""
from __future__ import annotations

import time
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..deps import current_user, db_session
from ..models import User
from . import runs as runs_router
from . import system as system_router

router = APIRouter(prefix="/api/dashboard", tags=["看板聚合"])

CACHE_TTL_SECONDS = 5
_cache: dict = {"at": 0.0, "data": None}


@router.get("/all")
def all_data(_: User = Depends(current_user), db: Session = Depends(db_session)):
    now = time.time()
    cached = _cache.get("data")
    if cached and now - float(_cache.get("at") or 0) < CACHE_TTL_SECONDS:
        return cached

    data = {
        "overview": runs_router.overview(_, db),
        "system": system_router.info(_, db),
        "server_time": datetime.now().isoformat(timespec="seconds"),
        "cached": False,
    }
    _cache.update({"at": now, "data": data})
    return data


@router.post("/refresh")
def refresh(_: User = Depends(current_user), db: Session = Depends(db_session)):
    _cache.update({"at": 0.0, "data": None})
    return all_data(_, db)
