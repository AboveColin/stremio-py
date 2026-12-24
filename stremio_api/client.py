"""Async client for the Stremio cloud API and the Cinemeta addon."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .exceptions import (
    StremioAPIError,
    StremioAuthError,
    StremioConnectionError,
    StremioResponseError,
)
from .models import Addon, LibraryItem, Meta, Notification, Stream, User

_LOGGER = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# Stremio error codes that mean "your session is gone, log in again".
_AUTH_ERROR_CODES = {1, 2, 3, 4}
_AUTH_ERROR_MARKERS = ("session does not exist", "user not found", "invalid auth")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
    ),
    "Referer": "https://web.stremio.com/",
}


class StremioAPIClient:
    """Async client for the Stremio API.

    An ``httpx.AsyncClient`` passed in by the caller (as Home Assistant does)
    stays owned by the caller: :meth:`close` leaves it alone.
    """

    BASE_URL = "https://api.strem.io"
    CINEMETA_URL = "https://v3-cinemeta.strem.io"
    METAHUB_URL = "https://images.metahub.space"

    def __init__(
        self,
        auth_key: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        timeout: float = 15.0,
    ) -> None:
        """Initialise the client, optionally reusing an existing HTTP client."""
        self.auth_key = auth_key
        self._client = client
        self._owns_client = client is None
        self._timeout = timeout

    # -- plumbing ---------------------------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                headers=DEFAULT_HEADERS, timeout=self._timeout
            )
            self._owns_client = True
        return self._client

    @staticmethod
    def _redact(payload: Dict[str, Any]) -> Dict[str, Any]:
        safe = dict(payload)
        if "password" in safe:
            safe["password"] = "***"
        if safe.get("authKey"):
            safe["authKey"] = f"{str(safe['authKey'])[:5]}..."
        return safe

    async def _post(self, method: str, payload: Dict[str, Any]) -> Any:
        """POST to an API method and return its ``result``.

        Raises:
            StremioAuthError: the session or credentials were rejected.
            StremioResponseError: Stremio returned an error payload.
            StremioConnectionError: the API was unreachable or unparseable.
        """
        url = f"{self.BASE_URL}/api/{method}"
        _LOGGER.debug("Stremio request %s %s", method, self._redact(payload))

        try:
            # Stremio's API only accepts text/plain bodies, not application/json.
            response = await self._http().post(
                url,
                content=json.dumps(payload),
                headers={"Content-Type": "text/plain;charset=UTF-8"},
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as err:
            raise StremioConnectionError(
                f"Stremio returned HTTP {err.response.status_code} for {method}"
            ) from err
        except httpx.HTTPError as err:
            raise StremioConnectionError(f"Cannot reach Stremio: {err}") from err
        except json.JSONDecodeError as err:
            raise StremioConnectionError(
                f"Stremio sent a non-JSON response for {method}"
            ) from err

        if isinstance(data, dict) and data.get("error"):
            error = data["error"]
            if isinstance(error, dict):
                message = error.get("message") or str(error)
                code = error.get("code")
            else:
                message = str(error)
                code = None
            if code in _AUTH_ERROR_CODES or any(
                marker in message.lower() for marker in _AUTH_ERROR_MARKERS
            ):
                raise StremioAuthError(message)
            raise StremioResponseError(f"{method}: {message}", code)

        return data.get("result") if isinstance(data, dict) else None

    def _require_auth(self) -> str:
        if not self.auth_key:
            raise StremioAuthError("No auth key set; call login() first")
        return self.auth_key

    # -- account ----------------------------------------------------------

    async def get_user(self) -> User:
        """Fetch the account belonging to the current auth key."""
        result = await self._post(
            "getUser", {"authKey": self._require_auth(), "type": "GetUser"}
        )
        if not result:
            raise StremioAuthError("Stremio returned no user for this auth key")
        return User(**result)

    async def login(self, email: str, password: str) -> str:
        """Log in with email/password and store the returned auth key."""
        result = await self._post(
            "login",
            {"email": email, "password": password, "type": "Login", "facebook": False},
        )
        auth_key = (result or {}).get("authKey")
        if not auth_key:
            raise StremioAuthError("Stremio did not return an auth key")
        self.auth_key = auth_key
        return auth_key

    async def logout(self) -> None:
        """Invalidate the current session server-side."""
        await self._post("logout", {"authKey": self._require_auth()})
        self.auth_key = None

    # -- library ----------------------------------------------------------

    async def get_library(
        self, all_items: bool = True, ids: Optional[List[str]] = None
    ) -> List[LibraryItem]:
        """Fetch library items, all of them or just the given ids."""
        payload: Dict[str, Any] = {
            "authKey": self._require_auth(),
            "collection": "libraryItem",
            "all": all_items,
        }
        if ids:
            payload["ids"] = ids
            payload["all"] = False

        result = await self._post("datastoreGet", payload)
        if not result:
            return []

        items = []
        for raw in result:
            try:
                items.append(LibraryItem(**raw))
            except Exception as err:  # noqa: BLE001 - one bad row must not kill the sync
                _LOGGER.warning(
                    "Skipping unparseable library item %s: %s", raw.get("_id"), err
                )
        return items

    async def get_library_meta(self) -> List[Tuple[str, int]]:
        """Fetch ``(id, modified_at_ms)`` pairs for every library item.

        Far cheaper than :meth:`get_library` and enough to tell whether
        anything changed, so callers can poll often and only fetch the full
        library when an mtime actually moves.
        """
        result = await self._post(
            "datastoreMeta",
            {"authKey": self._require_auth(), "collection": "libraryItem"},
        )
        pairs = []
        for row in result or []:
            if isinstance(row, list) and len(row) >= 2:
                pairs.append((str(row[0]), int(row[1])))
        return pairs

    async def get_library_fingerprint(self) -> str:
        """A short digest that changes whenever the library changes."""
        pairs = await self.get_library_meta()
        return str(hash(tuple(sorted(pairs))))

    async def get_continue_watching(self, limit: int = 20) -> List[LibraryItem]:
        """Items Stremio would show under Continue Watching, newest first.

        Uses the same predicate as stremio-core: an item qualifies when it has
        a non-zero resume position and has not been permanently removed.
        """
        library = await self.get_library(all_items=True)
        watching = [item for item in library if item.is_in_continue_watching]
        watching.sort(
            key=lambda item: item.state.last_watched or item.mtime or item.ctime or _EPOCH,
            reverse=True,
        )
        return watching[:limit]

    async def get_watch_stats(self) -> Dict[str, Any]:
        """Aggregate watch statistics across the whole library."""
        library = await self.get_library(all_items=True)
        by_type: Dict[str, int] = {}
        for item in library:
            by_type[item.type] = by_type.get(item.type, 0) + 1
        total_ms = sum(item.state.overall_time_watched for item in library)
        return {
            "total_items": len(library),
            "by_type": by_type,
            "in_library": sum(1 for item in library if not item.removed),
            "continue_watching": sum(
                1 for item in library if item.is_in_continue_watching
            ),
            "completed": sum(1 for item in library if item.watched),
            "total_watch_time_ms": total_ms,
            "total_watch_time_hours": round(total_ms / 3_600_000, 2),
        }

    # -- addons -----------------------------------------------------------

    async def get_addons(self) -> List[Addon]:
        """Fetch the user's installed addon collection."""
        result = await self._post(
            "addonCollectionGet",
            {
                "authKey": self._require_auth(),
                "type": "AddonCollectionGet",
                "update": True,
            },
        )
        addons = []
        for raw in (result or {}).get("addons", []):
            try:
                addons.append(Addon(**raw))
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Skipping unparseable addon: %s", err)
        return addons

    # -- notifications ----------------------------------------------------

    async def get_notifications(self, since: Optional[str] = None) -> List[Notification]:
        """Fetch new-episode notifications.

        ``since`` must be an ISO-8601 timestamp; Stremio rejects anything else,
        so a default is always sent.
        """
        payload = {
            "authKey": self._require_auth(),
            "date": since or _EPOCH.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        }
        result = await self._post("getNotifications", payload)
        notifications = []
        for raw in result or []:
            if isinstance(raw, dict):
                try:
                    notifications.append(Notification(**raw))
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("Skipping unparseable notification: %s", err)
        return notifications

    # -- metadata (Cinemeta, unauthenticated) -----------------------------

    async def get_meta(self, content_type: str, content_id: str) -> Optional[Meta]:
        """Fetch rich metadata from Cinemeta.

        Returns ``None`` when Cinemeta has nothing for the id. Connection
        problems raise, so callers can tell "no data" apart from "API down".
        """
        # Cinemeta keys episodes off the base IMDb id, not `tt123:1:5`.
        base_id = content_id.split(":")[0]
        # Cinemeta only indexes IMDb ids; addon-local ids (`ustv-…`, `tmdb:…`)
        # would just 404, so don't spend a request on them.
        if not base_id.startswith("tt"):
            return None
        url = f"{self.CINEMETA_URL}/meta/{content_type}/{base_id}.json"

        try:
            response = await self._http().get(url)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as err:
            raise StremioConnectionError(f"Cannot reach Cinemeta: {err}") from err
        except json.JSONDecodeError as err:
            raise StremioConnectionError("Cinemeta sent invalid JSON") from err

        meta_data = data.get("meta") if isinstance(data, dict) else None
        if not meta_data:
            return None
        try:
            return Meta(**meta_data)
        except Exception as err:  # noqa: BLE001
            raise StremioAPIError(
                f"Cannot parse Cinemeta meta for {base_id}: {err}"
            ) from err

    async def get_metas(
        self, items: List[Tuple[str, str]], concurrency: int = 5
    ) -> Dict[str, Optional[Meta]]:
        """Fetch metadata for several ``(type, id)`` pairs concurrently."""
        semaphore = asyncio.Semaphore(concurrency)

        async def fetch(content_type: str, content_id: str):
            async with semaphore:
                try:
                    return content_id, await self.get_meta(content_type, content_id)
                except StremioAPIError as err:
                    _LOGGER.debug("Meta lookup failed for %s: %s", content_id, err)
                    return content_id, None

        results = await asyncio.gather(*(fetch(t, i) for t, i in items))
        return dict(results)

    async def get_catalog(
        self, content_type: str, catalog_id: str, extra: str = ""
    ) -> List[Meta]:
        """Fetch a Cinemeta catalog (``top``, ``year``, ``imdbRating``, ...)."""
        path = f"/catalog/{content_type}/{catalog_id}"
        if extra:
            path += f"/{extra}"
        try:
            response = await self._http().get(f"{self.CINEMETA_URL}{path}.json")
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as err:
            raise StremioConnectionError(f"Cannot reach Cinemeta: {err}") from err
        except json.JSONDecodeError as err:
            raise StremioConnectionError("Cinemeta sent invalid JSON") from err

        metas = []
        for raw in (data.get("metas", []) if isinstance(data, dict) else []):
            try:
                metas.append(Meta(**raw))
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Skipping unparseable catalog entry: %s", err)
        return metas

    # -- streams ----------------------------------------------------------

    async def get_streams(
        self, content_type: str, content_id: str, addons: Optional[List[Addon]] = None
    ) -> List[Stream]:
        """Query every stream-capable addon for a title, concurrently."""
        if addons is None:
            addons = await self.get_addons()

        targets = [a for a in addons if a.manifest.supports("stream", content_type)]

        async def fetch(addon: Addon) -> List[Stream]:
            url = f"{addon.base_url}/stream/{content_type}/{content_id}.json"
            try:
                response = await self._http().get(url, timeout=10.0)
                if response.status_code != 200:
                    return []
                payload = response.json()
                # Not every addon honours the spec; some reply with a bare list.
                raw_streams = (
                    payload.get("streams", [])
                    if isinstance(payload, dict)
                    else payload if isinstance(payload, list)
                    else []
                )
            except (httpx.HTTPError, json.JSONDecodeError) as err:
                _LOGGER.debug(
                    "Addon %s stream lookup failed: %s", addon.manifest.name, err
                )
                return []

            streams = []
            for raw in raw_streams:
                try:
                    stream = Stream(**raw)
                    stream.addon_name = addon.manifest.name
                    streams.append(stream)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("Skipping unparseable stream: %s", err)
            return streams

        results = await asyncio.gather(*(fetch(a) for a in targets))
        return [stream for group in results for stream in group]

    # -- images -----------------------------------------------------------

    def poster_url(self, imdb_id: str, size: str = "medium") -> str:
        """MetaHub poster URL for an IMDb id."""
        return f"{self.METAHUB_URL}/poster/{size}/{imdb_id}/img"

    def background_url(self, imdb_id: str) -> str:
        """MetaHub background URL for an IMDb id."""
        return f"{self.METAHUB_URL}/background/medium/{imdb_id}/img"

    def logo_url(self, imdb_id: str) -> str:
        """MetaHub logo URL for an IMDb id."""
        return f"{self.METAHUB_URL}/logo/medium/{imdb_id}/img"

    @staticmethod
    def episode_thumbnail_url(imdb_id: str, season: int, episode: int) -> str:
        """Episode still URL for a given season/episode."""
        return f"https://episodes.metahub.space/{imdb_id}/{season}/{episode}/w780.jpg"

    # -- lifecycle --------------------------------------------------------

    async def close(self) -> None:
        """Close the HTTP client, but only if this client created it."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "StremioAPIClient":
        """Enter the async context manager."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Close the client on context exit."""
        await self.close()
