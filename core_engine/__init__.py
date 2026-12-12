"""Core Engine package for Module 15 (Universal Integration Framework)."""

from core_engine.adapters import AdapterRegistry, FallbackVisualAdapter
from core_engine.audit import AuditLogger, ObservabilityStore
from core_engine.auth import RBACManager, VALID_ROLES
from core_engine.server import create_app

__all__ = [
    "AdapterRegistry",
    "FallbackVisualAdapter",
    "AuditLogger",
    "ObservabilityStore",
    "RBACManager",
    "VALID_ROLES",
    "create_app",
]
