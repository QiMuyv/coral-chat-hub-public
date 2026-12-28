"""Trigger adapters for Coral Chat Hub Phase 1."""
from .base import (
    AdapterError,
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    BaseAdapter,
    DispatchContext,
    DispatchResult,
)
from .headless import HeadlessCliAdapter
from .manual import ManualAdapter
from .mock import MockAdapter

__all__ = [
    "AdapterError",
    "AdapterProtocolError",
    "AdapterTimeout",
    "AdapterUnavailable",
    "BaseAdapter",
    "DispatchContext",
    "DispatchResult",
    "HeadlessCliAdapter",
    "ManualAdapter",
    "MockAdapter",
]
