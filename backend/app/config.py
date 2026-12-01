"""兼容门面：配置实现已迁移到 app/core/config.py。

保留此模块，使既有 `from ..config import settings` 的引用无需改动；
新代码请直接 `from .core.config import settings`。
"""
from .core.config import (  # noqa: F401
    BACKEND_DIR,
    CONFIG_DIR,
    PROJECT_ROOT,
    Settings,
    settings,
)

__all__ = ["BACKEND_DIR", "CONFIG_DIR", "PROJECT_ROOT", "Settings", "settings"]
