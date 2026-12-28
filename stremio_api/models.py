"""Pydantic models for the Stremio API and the Cinemeta addon protocol."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _none_to_empty_list(value: Any) -> Any:
    """Coerce an explicit JSON ``null`` into an empty list.

    Cinemeta sends ``"director": null`` for a large share of series (Breaking
    Bad, The Walking Dead, ...). Pydantic rejects ``null`` for a non-optional
    ``list`` field even with ``extra="ignore"``, so without this the whole
    ``Meta`` object fails to validate and every metadata field goes missing.
    """
    return [] if value is None else value


def _none_to_empty_str(value: Any) -> Any:
    """Coerce an explicit JSON ``null`` into an empty string."""
    return "" if value is None else value


NullableList = Annotated[list[Any], BeforeValidator(_none_to_empty_list)]
NullableStrList = Annotated[list[str], BeforeValidator(_none_to_empty_list)]
NullableStr = Annotated[str, BeforeValidator(_none_to_empty_str)]

# Stremio stores the "never had premium" sentinel as year 1.
_NO_PREMIUM = datetime(1, 1, 1, tzinfo=UTC)


class StremioModel(BaseModel):
    """Base model: accept aliases, tolerate unknown fields from the API."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")


class GDPRConsent(StremioModel):
    """The GDPR consent block attached to a Stremio user."""

    marketing: bool = False
    privacy: bool = False
    tos: bool = False
    origin: str = Field("", alias="from")


class User(StremioModel):
    """A Stremio cloud account."""

    id: str = Field(alias="_id")
    email: str
    fullname: NullableStr = ""
    avatar: NullableStr = ""
    anonymous: bool = False
    gdpr_consent: GDPRConsent = Field(default_factory=GDPRConsent)
    lang: NullableStr = ""
    date_registered: datetime | None = Field(None, alias="dateRegistered")
    last_modified: datetime | None = Field(None, alias="lastModified")

    # Fields the API has always returned but that were previously discarded.
    fb_id: NullableStr = Field("", alias="fbId")
    premium_expire: datetime | None = None
    stremio_addons: NullableStr = ""
    # `taste` is genuinely `null` for most accounts, so it must stay optional.
    taste: Any | None = None
    trakt: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_premium(self) -> bool:
        """Whether this account holds an active Stremio premium plan."""
        if self.premium_expire is None:
            return False
        expiry = self.premium_expire
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        if expiry <= _NO_PREMIUM:
            return False
        return expiry > datetime.now(UTC)

    @property
    def has_trakt(self) -> bool:
        """Whether a Trakt account is linked."""
        return bool(self.trakt)

    @property
    def display_name(self) -> str:
        """Best available human-readable name for the account."""
        return self.fullname or self.email


class LibraryState(StremioModel):
    """Playback state Stremio keeps per library item."""

    last_watched: datetime | None = Field(None, alias="lastWatched")
    time_watched: int = Field(0, alias="timeWatched")
    time_offset: int = Field(0, alias="timeOffset")
    overall_time_watched: int = Field(0, alias="overallTimeWatched")
    times_watched: int = Field(0, alias="timesWatched")
    flagged_watched: int = Field(0, alias="flaggedWatched")
    duration: int = 0
    video_id: NullableStr = ""
    watched: NullableStr = ""
    no_notif: bool = Field(False, alias="noNotif")
    # NOTE: the API always reports 0/0 here regardless of real playback
    # position. Use `LibraryItem.season` / `.episode`, which parse `video_id`.
    season: int = 0
    episode: int = 0


class LibraryItem(StremioModel):
    """An entry in the user's Stremio library."""

    id: str = Field(alias="_id")
    removed: bool = False
    temp: bool = False
    ctime: datetime | None = Field(None, alias="_ctime")
    mtime: datetime | None = Field(None, alias="_mtime")
    state: LibraryState = Field(default_factory=LibraryState)
    name: NullableStr = ""
    type: NullableStr = ""
    poster: NullableStr = ""
    poster_shape: NullableStr = Field("poster", alias="posterShape")
    background: NullableStr = ""
    logo: NullableStr = ""
    year: NullableStr = ""

    # -- Derived values, ported from stremio-core's LibraryItem ------------
    # https://github.com/Stremio/stremio-core  src/types/library/library_item.rs

    @property
    def progress(self) -> float:
        """Watch progress as a percentage (0-100).

        Mirrors ``LibraryItem::progress`` in stremio-core: it is driven by
        ``time_offset`` (the resume position), *not* ``time_watched`` (a
        cumulative counter that regularly exceeds the runtime).
        """
        if self.state.time_offset > 0 and self.state.duration > 0:
            return (self.state.time_offset / self.state.duration) * 100.0
        return 0.0

    @property
    def is_in_continue_watching(self) -> bool:
        """Whether Stremio itself would show this in Continue Watching.

        Mirrors ``LibraryItem::is_in_continue_watching`` in stremio-core.
        ``temp`` items are included on purpose: playing something without
        adding it to the library sets ``removed=True, temp=True``, and those
        are exactly the rows Continue Watching is built from.
        """
        return (
            self.type != "other"
            and (not self.removed or self.temp)
            and self.state.time_offset > 0
        )

    @property
    def watched(self) -> bool:
        """Whether the item has been watched at least once."""
        return self.state.times_watched > 0

    @property
    def imdb_id(self) -> str:
        """The IMDb id of the title, without any season/episode suffix."""
        return (self.state.video_id or self.id).split(":")[0]

    @property
    def season(self) -> int | None:
        """Season number parsed from ``state.video_id`` (``tt123:1:5``)."""
        return self._video_id_part(1)

    @property
    def episode(self) -> int | None:
        """Episode number parsed from ``state.video_id`` (``tt123:1:5``)."""
        return self._video_id_part(2)

    def _video_id_part(self, index: int) -> int | None:
        parts = (self.state.video_id or "").split(":")
        if len(parts) != 3:
            return None
        try:
            return int(parts[index])
        except ValueError:
            return None

    @property
    def position_seconds(self) -> int:
        """Resume position in whole seconds."""
        return self.state.time_offset // 1000

    @property
    def duration_seconds(self) -> int:
        """Runtime in whole seconds (0 when Stremio has not recorded one)."""
        return self.state.duration // 1000

    @property
    def poster_url(self) -> str:
        """Poster URL, falling back to MetaHub when the item carries none."""
        if self.poster:
            return self.poster
        if self.imdb_id.startswith("tt"):
            return f"https://images.metahub.space/poster/small/{self.imdb_id}/img"
        return ""


class AddonManifest(StremioModel):
    """The manifest an addon publishes."""

    id: str
    version: NullableStr = ""
    name: NullableStr = ""
    description: NullableStr = ""
    logo: str | None = None
    background: str | None = None
    types: NullableStrList = []
    resources: NullableList = []
    id_prefixes: list[str] | None = Field(None, alias="idPrefixes")
    catalogs: list[dict[str, Any]] = []

    @property
    def resource_names(self) -> list[str]:
        """Resource names, normalising the string / object union in the spec."""
        names: list[str] = []
        for res in self.resources:
            if isinstance(res, str):
                names.append(res)
            elif isinstance(res, dict) and res.get("name"):
                names.append(res["name"])
        return names

    def supports(self, resource: str, content_type: str | None = None) -> bool:
        """Whether the addon serves ``resource`` (optionally for a type)."""
        if resource not in self.resource_names:
            return False
        return content_type is None or content_type in self.types


class Addon(StremioModel):
    """An installed addon plus its manifest."""

    transport_url: str = Field(alias="transportUrl")
    transport_name: NullableStr = Field("", alias="transportName")
    manifest: AddonManifest
    flags: dict[str, bool] = {}

    @property
    def base_url(self) -> str:
        """The addon's base URL, with ``/manifest.json`` stripped."""
        return self.transport_url.rsplit("/manifest.json", 1)[0]

    @property
    def is_protected(self) -> bool:
        """Whether Stremio marks the addon as non-removable."""
        return bool(self.flags.get("protected"))


class Stream(StremioModel):
    """A playable stream returned by an addon."""

    name: str | None = None
    type: str | None = None
    title: str | None = None
    description: str | None = None
    info_hash: str | None = Field(None, alias="infoHash")
    file_index: int | None = Field(None, alias="fileIdx")
    url: str | None = None
    external_url: str | None = Field(None, alias="externalUrl")
    yt_id: str | None = Field(None, alias="ytId")
    addon_name: str | None = None
    behavior_hints: dict[str, Any] = Field({}, alias="behaviorHints")

    @property
    def is_torrent(self) -> bool:
        """Whether the stream is a torrent rather than a direct URL."""
        return self.info_hash is not None


class MetaVideo(StremioModel):
    """A single episode / video belonging to a meta object."""

    id: NullableStr = ""
    name: NullableStr = ""
    title: NullableStr = ""
    season: int | None = None
    episode: int | None = None
    number: int | None = None
    released: datetime | None = None
    first_aired: datetime | None = Field(None, alias="firstAired")
    overview: NullableStr = ""
    description: NullableStr = ""
    thumbnail: NullableStr = ""
    tvdb_id: int | None = None

    @property
    def display_title(self) -> str:
        """Episode title, preferring ``name`` over ``title``."""
        return self.name or self.title

    @property
    def air_date(self) -> datetime | None:
        """Best available air date."""
        return self.released or self.first_aired


class Meta(StremioModel):
    """Rich metadata for a title, as served by Cinemeta."""

    id: str
    type: NullableStr = ""
    name: NullableStr = ""
    poster: str | None = None
    background: str | None = None
    logo: str | None = None
    description: NullableStr = ""
    release_info: NullableStr = Field("", alias="releaseInfo")
    runtime: NullableStr = ""
    cast: NullableStrList = []
    director: NullableStrList = []
    writer: NullableStrList = []
    genres: NullableStrList = []
    country: NullableStr = ""
    imdb_rating: NullableStr = Field("", alias="imdbRating")
    awards: NullableStr = ""
    year: NullableStr = ""

    # Fields Cinemeta already returns that the model previously dropped.
    status: NullableStr = ""
    released: datetime | None = None
    imdb_id: NullableStr = ""
    moviedb_id: int | None = None
    slug: NullableStr = ""
    genre: NullableStrList = []
    popularity: float | None = None
    popularities: dict[str, Any] = Field(default_factory=dict)
    links: NullableList = []
    videos: list[MetaVideo] = []
    trailers: NullableList = []
    trailer_streams: NullableList = Field([], alias="trailerStreams")
    behavior_hints: dict[str, Any] = Field({}, alias="behaviorHints")

    @property
    def rating(self) -> float | None:
        """IMDb rating as a float, or ``None`` when unrated."""
        try:
            return float(self.imdb_rating)
        except (TypeError, ValueError):
            return None

    @property
    def genre_list(self) -> list[str]:
        """Genres, tolerating Cinemeta's ``genre`` / ``genres`` split."""
        return self.genres or self.genre

    @property
    def is_ended(self) -> bool:
        """Whether a series has finished airing."""
        return self.status.lower() in {"ended", "canceled", "cancelled"}

    @property
    def trailer_youtube_id(self) -> str | None:
        """YouTube id of the first available trailer."""
        for entry in self.trailer_streams:
            if isinstance(entry, dict) and entry.get("ytId"):
                return entry["ytId"]
        for entry in self.trailers:
            if isinstance(entry, dict):
                source = entry.get("source") or entry.get("ytId")
                if source:
                    return source
        return None

    def episode(self, season: int, episode: int) -> MetaVideo | None:
        """Look up one episode by season/episode number."""
        for video in self.videos:
            if video.season == season and video.episode == episode:
                return video
        return None

    def next_episode_after(self, season: int, episode: int) -> MetaVideo | None:
        """The episode that follows the given season/episode, if any."""
        ordered = sorted(
            (v for v in self.videos if v.season is not None and v.episode is not None),
            key=lambda v: (v.season, v.episode),
        )
        for video in ordered:
            if (video.season, video.episode) > (season, episode):
                return video
        return None

    def upcoming_episodes(self, now: datetime | None = None) -> list[MetaVideo]:
        """Episodes whose air date is still in the future."""
        moment = now or datetime.now(UTC)
        upcoming = []
        for video in self.videos:
            air = video.air_date
            if air is None:
                continue
            if air.tzinfo is None:
                air = air.replace(tzinfo=UTC)
            if air > moment:
                upcoming.append((air, video))
        return [video for _, video in sorted(upcoming, key=lambda pair: pair[0])]


class Notification(StremioModel):
    """A new-episode notification from ``getNotifications``."""

    id: NullableStr = Field("", alias="_id")
    meta_id: NullableStr = ""
    video_id: NullableStr = ""
    title: NullableStr = ""
    released: datetime | None = None
