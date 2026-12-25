"""Standalone authentication / module permission service."""
from .service import *  # noqa: F401,F403
from .service import __all__ as _service_all

__all__ = list(_service_all)
