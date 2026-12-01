"""路由公共工具。"""
from __future__ import annotations

from fastapi import Request
from sqlalchemy.orm import Session

from ..models import AuditLog


def content_disposition(filename: str) -> str:
    """生成支持中文文件名的 Content-Disposition（RFC 5987）。"""
    from urllib.parse import quote

    ascii_name = filename.encode("ascii", "ignore").decode().strip() or "download"
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}'


def client_ip(request: Request | None) -> str:
    if request is None:
        return ""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def audit(db: Session, request: Request | None, username: str, action: str, target: str = "", detail: str = "") -> None:
    db.add(
        AuditLog(
            username=username,
            action=action,
            target=str(target)[:255],
            detail=str(detail)[:2000],
            ip=client_ip(request),
        )
    )
    db.commit()


def page_params(page: int | None, page_size: int | None) -> tuple[int, int]:
    page = max(1, int(page or 1))
    page_size = min(200, max(1, int(page_size or 20)))
    return page, page_size


def split_tags(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if not value:
        return []
    return [item.strip() for item in str(value).replace("，", ",").split(",") if item.strip()]
