"""Model tests, using payload shapes observed on the live Stremio API."""

from __future__ import annotations

import pytest

from stremio_api import LibraryItem, Meta, User


def _library_item(**overrides) -> LibraryItem:
    state = {
        "lastWatched": "2025-12-21T19:27:26.009Z",
        "timeOffset": 3420000,
        "duration": 7450000,
        "overallTimeWatched": 3420000,
        "timesWatched": 0,
        "video_id": "",
    }
    state.update(overrides.pop("state", {}))
    data = {
        "_id": "tt0458339",
        "name": "Captain America: The First Avenger",
        "type": "movie",
        "removed": False,
        "temp": False,
        "state": state,
    }
    data.update(overrides)
    return LibraryItem(**data)


class TestMetaNullCoercion:
    """Cinemeta sends explicit ``null`` for list/str fields it has no data for."""

    def test_null_lists_become_empty(self):
        meta = Meta(
            id="tt0903747",
            type="series",
            name="Breaking Bad",
            director=None,
            cast=None,
            writer=None,
            genre=None,
        )
        assert meta.director == []
        assert meta.cast == []
        assert meta.writer == []
        assert meta.genre == []

    def test_null_strings_become_empty(self):
        meta = Meta(id="tt1", type="movie", name="X", description=None, releaseInfo=None)
        assert meta.description == ""
        assert meta.release_info == ""

    def test_missing_images_stay_none(self):
        # Image URLs are Optional so callers can tell "no artwork" from "".
        meta = Meta(id="tt1", type="movie", name="X", background=None, poster=None)
        assert meta.background is None
        assert meta.poster is None

    def test_unknown_fields_are_ignored(self):
        meta = Meta(id="tt1", type="movie", name="X", someFutureField=[1, 2])
        assert meta.name == "X"


class TestMetaDerived:
    def test_rating_and_status(self):
        meta = Meta(
            id="tt0903747", type="series", name="Breaking Bad",
            imdbRating="9.5", status="Ended",
        )
        assert meta.rating == 9.5
        assert meta.is_ended is True

    def test_bad_rating_is_none(self):
        assert Meta(id="tt1", type="movie", name="X", imdbRating="N/A").rating is None

    def test_episode_lookup_and_next(self):
        meta = Meta(
            id="tt0903747", type="series", name="Breaking Bad",
            videos=[
                {"id": "tt0903747:1:1", "season": 1, "episode": 1, "name": "Pilot"},
                {"id": "tt0903747:1:2", "season": 1, "episode": 2, "name": "Cat's in the Bag"},
                {"id": "tt0903747:2:1", "season": 2, "episode": 1, "name": "Seven Thirty-Seven"},
            ],
        )
        assert meta.episode(1, 1).name == "Pilot"
        assert meta.episode(9, 9) is None
        assert meta.next_episode_after(1, 1).episode == 2
        # Rolls over into the next season.
        assert meta.next_episode_after(1, 2).season == 2
        assert meta.next_episode_after(2, 1) is None

    def test_trailer_youtube_id(self):
        meta = Meta(
            id="tt1", type="movie", name="X",
            trailers=[{"source": "VFLkMDEO-Xc", "type": "Trailer"}],
        )
        assert meta.trailer_youtube_id == "VFLkMDEO-Xc"


class TestLibraryItemContinueWatching:
    """Ported from stremio-core ``LibraryItem::is_in_continue_watching``."""

    def test_qualifies_with_progress(self):
        assert _library_item().is_in_continue_watching is True

    def test_zero_offset_does_not_qualify(self):
        assert _library_item(state={"timeOffset": 0}).is_in_continue_watching is False

    def test_removed_does_not_qualify(self):
        assert _library_item(removed=True).is_in_continue_watching is False

    def test_removed_but_temp_still_qualifies(self):
        item = _library_item(removed=True, temp=True)
        assert item.is_in_continue_watching is True

    def test_type_other_never_qualifies(self):
        assert _library_item(type="other").is_in_continue_watching is False


class TestLibraryItemDerived:
    def test_progress_percentage(self):
        assert _library_item().progress == pytest.approx(45.906, abs=0.01)

    def test_progress_is_zero_without_duration(self):
        assert _library_item(state={"duration": 0}).progress == 0.0

    def test_seconds_helpers(self):
        item = _library_item()
        assert item.position_seconds == 3420
        assert item.duration_seconds == 7450

    def test_watched_tracks_times_watched(self):
        assert _library_item().watched is False
        assert _library_item(state={"timesWatched": 2}).watched is True

    def test_season_episode_from_video_id(self):
        item = _library_item(
            type="series", state={"video_id": "tt0903747:4:12"}
        )
        assert (item.season, item.episode) == (4, 12)

    def test_season_episode_none_for_movies(self):
        item = _library_item()
        assert item.season is None and item.episode is None

    def test_imdb_id_strips_episode_suffix(self):
        item = _library_item(_id="tt0903747", state={"video_id": "tt0903747:4:12"})
        assert item.imdb_id == "tt0903747"

    def test_poster_url_falls_back_to_metahub(self):
        assert "metahub.space" in _library_item().poster_url


class TestUser:
    def test_premium_sentinel_is_not_premium(self):
        user = User(
            _id="1", email="a@b.c", premium_expire="0001-01-01T00:00:00.000Z",
        )
        assert user.is_premium is False

    def test_future_expiry_is_premium(self):
        user = User(_id="1", email="a@b.c", premium_expire="2099-01-01T00:00:00.000Z")
        assert user.is_premium is True

    def test_display_name_falls_back_to_email(self):
        assert User(_id="1", email="a@b.c").display_name == "a@b.c"

    def test_trakt_detection(self):
        assert User(_id="1", email="a@b.c").has_trakt is False
        assert User(_id="1", email="a@b.c", trakt={"access_token": "x"}).has_trakt is True
