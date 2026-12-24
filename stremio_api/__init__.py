"""Async Python client for the Stremio API."""

from .client import StremioAPIClient
from .exceptions import (
    StremioAPIError,
    StremioAuthError,
    StremioConnectionError,
    StremioResponseError,
)
from .models import (
    Addon,
    AddonManifest,
    LibraryItem,
    LibraryState,
    Meta,
    MetaVideo,
    Notification,
    Stream,
    User,
)

__version__ = "0.2.0"

__all__ = [
    "StremioAPIClient",
    "StremioAPIError",
    "StremioAuthError",
    "StremioConnectionError",
    "StremioResponseError",
    "Addon",
    "AddonManifest",
    "LibraryItem",
    "LibraryState",
    "Meta",
    "MetaVideo",
    "Notification",
    "Stream",
    "User",
    "__version__",
]
