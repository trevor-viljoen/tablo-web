"""Tests for guide rows, the XMLTV export, recordings and saved sign-in."""

import json
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import httpx
import pytest
from tablo_api.auth import TabloAuthError
from tablo_api.models import TabloChannel, TabloDevice

from app import state as state_module
from app.routes import iptv
from app.state import AppState


def _airing(path, parent, start="2026-12-28T01:00Z", **extra):
    return {
        "path": path,
        **parent,
        "airing_details": {
            "datetime": start,
            "duration": 3600,
            "channel_path": "/guide/channels/1",
            "show_title": extra.pop("show", "Show"),
        },
        **extra,
    }


def _ids(program):
    return {e.get("system"): e.text for e in program.findall("episode-num")}


DEVICE = {
    "/server/location": {"timezone": {"name": "", "raw_offset": -21600, "dst_offset": 0}},
    "/guide/channels": ["/guide/channels/1"],
    "/guide/channels/1": {"path": "/guide/channels/1", "channel": {"channel_identifier": "c1"}},
    "/guide/airings": [f"/a/{n}" for n in range(4)],
    "/a/0": _airing("/a/0", {"movie_path": "/guide/movies/1"}, movie_airing={"release_year": 1999}),
    "/a/1": _airing("/a/1", {"sport_path": "/guide/sports/1"}, event={"title": "A at B", "description": "Game", "teams": [{"name": "A"}, {"name": "B"}], "tms_id": "EP000000010001"}),
    "/a/2": _airing(
        "/a/2", {"series_path": "/guide/series/1"},
        episode={"title": "Pilot", "number": 3, "season_number": 2, "description": "D", "tms_id": "EP000000020003"},
    ),
    "/a/3": _airing(
        "/a/3", {"series_path": "/guide/series/2"},
        episode={"title": None, "number": 0, "season_number": 0, "tms_id": "SH000000030000"},
    ),
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def tablo(monkeypatch):
    app_state = AppState()
    app_state.device = dict(DEVICE)

    async def request_device(method, path, body=""):
        if path not in app_state.device:
            raise httpx.ConnectError("dropped")
        return app_state.device[path]

    async def no_cloud():
        return {}, {}, True

    async def no_cloud_channels():
        return {}, []

    async def channels(*_, **__):
        return [TabloChannel(identifier="c1", call_sign="WABC", major=2, minor=1, network="ABC", kind="ota")]

    app_state.request_device = request_device
    app_state._fetch_cloud_data = no_cloud
    app_state._fetch_cloud_channels = no_cloud_channels
    app_state.channels = channels
    app_state.active_device = TabloDevice.model_construct(sid="S1", name="T", local_url="http://192.0.2.10:8887")
    monkeypatch.setattr(iptv, "state", app_state)
    monkeypatch.setattr(iptv, "_epg_cache", b"")
    monkeypatch.setattr(iptv, "_epg_expires", 0.0)
    monkeypatch.setattr(iptv, "_epg_cache_key", None)
    return app_state


@pytest.mark.anyio
async def test_guide_rows_say_what_the_channel_and_programs_are(tablo):
    streamed = [json.loads(line) async for line in tablo.stream_grid_guide_data()]
    assert [row["kind"] for row in streamed] == ["ota", "ota"]
    assert [a["kind"] for a in streamed[-1]["airings"]] == ["movieAiring", "sportEvent", None, None]


@pytest.mark.anyio
async def test_live_tv_shows_what_is_on_now(tablo):
    hour = timedelta(hours=1)
    for path, offset in {"/a/0": -2 * hour, "/a/1": -hour / 2, "/a/2": hour}.items():
        start = f"{datetime.now(UTC) + offset:%Y-%m-%dT%H:%MZ}"
        airing = DEVICE[path]
        tablo.device[path] = {**airing, "airing_details": {**airing["airing_details"], "datetime": start}}

    streamed = [json.loads(line) async for line in tablo.stream_guide_data()]
    guide = await tablo.get_guide_data()
    for row in (streamed[-1], guide[0]):
        assert row["current_program"]["subtitle"] == "A at B"


@pytest.mark.anyio
async def test_incomplete_guide_is_not_cached(tablo):
    del tablo.device["/a/1"]
    await tablo.get_grid_guide()
    assert tablo._grid_cache is None

    tablo.device["/a/1"] = DEVICE["/a/1"]
    await tablo.get_grid_guide()
    assert tablo._grid_cache is not None


@pytest.mark.anyio
@pytest.mark.parametrize("failing", ["channels/", "airings/"])
async def test_guide_without_streaming_channels_is_shown_but_not_cached(tablo, failing):
    def cloud(request):
        if request.url.path.endswith(failing):
            return httpx.Response(503)
        if request.url.path.endswith("airings/"):
            return httpx.Response(200, json=[{"title": "Movie", "kind": "movieAiring"}])
        return httpx.Response(200, json=[{"identifier": "c9"}])

    del tablo._fetch_cloud_data, tablo._fetch_cloud_channels
    tablo.active_device = TabloDevice.model_construct(
        sid="S1", local_url="http://192.0.2.10:8887", lighthouse_token="l", account_token="a"
    )
    tablo._http = httpx.AsyncClient(transport=httpx.MockTransport(cloud))
    assert len((await tablo.get_grid_guide())[0]["airings"]) == 4
    assert tablo._grid_cache is None
    # Live TV still shows its channels
    assert [line async for line in tablo.stream_guide_data()]

    failing = "nothing"
    await tablo.get_grid_guide()
    assert tablo._grid_cache is not None


@pytest.mark.anyio
async def test_epg_describes_movies_sports_and_episodes(tablo):
    root = ElementTree.fromstring(await iptv._get_epg_cached("http://h"))
    movie, sport, episode, news = root.findall("programme")

    assert movie.findtext("category") == "Movie"
    assert movie.findtext("date") == "1999"
    assert movie.find("episode-num") is None and movie.find("sub-title") is None

    # A game is named by its teams, with the league as a category
    assert [c.text for c in sport.findall("category")] == ["Sports", "Show"]
    assert (sport.findtext("title"), sport.findtext("desc")) == ("A at B", "Game")
    assert sport.find("sub-title") is None
    assert sport.find("icon").get("src") == "http://h/api/iptv/art?p=%2Fguide%2Fsports%2F1"
    # Apps show season and episode to viewers, so none are made up
    assert _ids(sport) == {"dd_progid": "EP000000010001"}

    assert episode.findtext("sub-title") == "Pilot"
    assert _ids(episode) == {"dd_progid": "EP000000020003", "xmltv_ns": "1.2."}

    # Airs at 7 PM on the 27th, local time. The date lets Jellyfin record the series.
    assert news.findtext("sub-title") == "Dec 27, 2026"
    # A show-wide ID can't tell airings apart, so the air time is added
    assert _ids(news) == {"dd_progid": "SH000000030000.202612280100"}


@pytest.mark.anyio
@pytest.mark.parametrize("subtitle", ["Championship at Las Vegas - Part 1", None])
async def test_epg_keeps_the_name_of_a_sport_without_teams(tablo, subtitle):
    event = {"title": subtitle, "teams": [], "tms_id": "SH000000010000"}
    tablo.device["/a/1"] = {**DEVICE["/a/1"], "event": event}
    sport = ElementTree.fromstring(await iptv._get_epg_cached("http://h")).findall("programme")[1]
    assert (sport.findtext("title"), sport.findtext("sub-title")) == ("Show", subtitle)
    assert set(_ids(sport)) == {"dd_progid"}


@pytest.mark.anyio
async def test_sports_have_artwork(tablo, monkeypatch):
    monkeypatch.setattr(iptv, "_art_cache", {})
    monkeypatch.setattr(AppState, "is_authenticated", True)
    tablo.device["/guide/sports/1"] = {"sport": {"cover_image": {"image_id": 7}}}
    response = await iptv.program_art(p="/guide/sports/1")
    assert response.headers["location"].endswith("/images/7")


@pytest.mark.anyio
async def test_epg_is_built_without_the_time_zone(tablo):
    del tablo.device["/server/location"]
    news = ElementTree.fromstring(await iptv._get_epg_cached("http://h")).findall("programme")[3]
    assert news.findtext("sub-title") == "Dec 28, 2026"


def test_repeats_of_an_unnumbered_episode_look_the_same():
    air = {"program_id": "EP000000040007", "first_aired": "2013-04-23"}
    for day in (1, 2):
        start = datetime(2026, 12, day, tzinfo=UTC)
        prog = ElementTree.Element("programme")
        iptv._add_episode_ids(prog, air, start)
        assert _ids(prog) == {"dd_progid": "EP000000040007"}
        assert iptv._date_label(air, start, timedelta()) == "Apr 23, 2013"


@pytest.mark.anyio
async def test_incomplete_epg_does_not_replace_a_full_one(tablo, monkeypatch):
    full = await iptv._get_epg_cached("http://h")
    monkeypatch.setattr(iptv, "_epg_expires", 0.0)
    for path in ("/a/0", "/a/1", "/a/2"):
        del tablo.device[path]
    assert await iptv._get_epg_cached("http://h") == full


@pytest.mark.anyio
async def test_every_recording_is_listed_newest_first(tablo):
    paths = [f"/r/{n}" for n in range(60)]
    tablo.device["/recordings/airings"] = paths
    for n, path in enumerate(paths):
        tablo.device[path] = _airing(
            path, {"sport_path": "/s"}, start=f"2026-11-{n // 24 + 1:02}T{n % 24:02}:00Z",
            object_id=n, event={"description": "Game"},
            snapshot_image={"image_id": 7}, video_details={"duration": 4000},
        )
    recordings = await tablo.get_recordings()
    assert [r["identifier"] for r in recordings] == list(range(59, -1, -1))
    assert recordings[0]["duration"] == 4000
    assert recordings[0]["description"] == "Game"
    assert recordings[0]["thumbnail"] == "/api/channels/recording-image/7"


@pytest.fixture
def account(monkeypatch, tmp_path):
    monkeypatch.setattr(state_module, "CONFIG_PATH", tmp_path / "config.json")
    app_state = AppState()
    app_state.found = [TabloDevice.model_construct(sid=s, name=s, local_url="http://x") for s in ("A", "B")]
    app_state.error = None

    def discover(self):
        if app_state.error:
            raise app_state.error
        return app_state.found

    monkeypatch.setattr(state_module.TabloAuth, "discover", discover)
    return app_state


@pytest.mark.anyio
async def test_chosen_tablo_is_remembered(account):
    await account.login("a@example.com", "pw")
    assert account.active_device.sid == "A"
    await account.select_device("B")
    assert state_module.CONFIG_PATH.stat().st_mode & 0o777 == 0o600

    account.active_device = None
    assert await account.restore_login()
    assert account.active_device.sid == "B"


@pytest.mark.anyio
async def test_account_from_secret_files_is_used_but_not_copied(account, monkeypatch, tmp_path):
    for name, value in (("EMAIL", "a@example.com"), ("PASSWORD", "s3cret")):
        (tmp_path / name).write_text(value + "\n")
        monkeypatch.setenv(f"TABLO_{name}_FILE", str(tmp_path / name))
    assert await account.restore_login()
    await account.select_device("B")
    assert account.email == "a@example.com"
    assert json.loads(state_module.CONFIG_PATH.read_text()) == {"sid": "B"}

    # Signing in with a different account on the web page takes over
    await account.login("b@example.com", "pw")
    assert await account.restore_login()
    assert account.email == "b@example.com"


@pytest.mark.anyio
async def test_failed_sign_in_is_logged_and_only_retried_if_it_could_work(account, caplog):
    await account.login("a@example.com", "pw")
    account.error = ConnectionError("network down")
    assert await account.restore_login() is False

    account.error = TabloAuthError("Login failed (401): a@example.com is unknown")
    assert await account.restore_login() is True
    assert "HTTP 401" in caplog.text
    assert "example.com" not in caplog.text
