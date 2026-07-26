"""Exceptions raised by the Stremio API client."""


class StremioAPIError(Exception):
    """Base error for Stremio API."""


class StremioConnectionError(StremioAPIError):
    """The Stremio API could not be reached."""


class StremioAuthError(StremioAPIError):
    """The auth key or credentials were rejected by Stremio."""


class StremioResponseError(StremioAPIError):
    """Stremio returned a well-formed error response."""

    def __init__(self, message: str, code: int | None = None) -> None:
        """Store the Stremio error code alongside the message."""
        super().__init__(message)
        self.code = code
