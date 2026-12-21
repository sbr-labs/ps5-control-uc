"""Artwork selection tests. No console, account, or network access."""

from __future__ import annotations

import asyncio
import os
import sys
import time
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

os.environ["PS5_HOST"] = "ps5.invalid"

# The daemon imports pyremoteplay at module load. Tests stub it so the
# suite runs without the native Remote Play dependency.
if "pyremoteplay" not in sys.modules:
    rp = types.ModuleType("pyremoteplay")

    class RPDevice:
        def __init__(self, host):
            self.host = host
            self.status = {}
            self.is_on = True
            self.connected = False
            self.media_info = None
            self.controller = types.SimpleNamespace(running=False)

        def get_status(self):
            return self.status

        async def async_get_ps_store_data(self, app, title, region="en/gb"):
            self.media_info = types.SimpleNamespace(
                cover_art="https://image.api.playstation.com/store-cover.png"
            )

    rp.RPDevice = RPDevice
    sys.modules["pyremoteplay"] = rp
    prof = types.ModuleType("pyremoteplay.profile")

    class Profiles(dict):
        pass

    prof.Profiles = Profiles
    sys.modules["pyremoteplay.profile"] = prof

sys.path.insert(0, str(Path(__file__).resolve().parent))

import daemon  # noqa: E402
from psn_presence import PsnPresence, _parse_presence  # noqa: E402


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x00\x03\x00\x01\x00\x05\xfe\xd4\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _controller() -> daemon.PS5Controller:
    return daemon.PS5Controller("ps5.invalid", "player", {})


def test_parse_uses_title_icon_when_concept_art_missing():
    parsed = _parse_presence(
        {
            "basicPresences": [{
                "accountId": "1",
                "primaryPlatformInfo": {"platform": "PS5"},
                "gameTitleInfoList": [{
                    "npTitleId": "TEST00002_00",
                    "titleName": "Current Game",
                    "format": "PS5",
                    "conceptIconUrl": "",
                    "npTitleIconUrl": "https://image.api.playstation.com/icon-now.png",
                }],
            }]
        },
        "1",
    )
    assert parsed["app_id"] == "TEST00002_00"
    assert parsed["image_url"] == "https://image.api.playstation.com/icon-now.png"


def test_parse_prefers_title_for_current_platform():
    parsed = _parse_presence(
        {
            "basicPresence": {
                "accountId": "1",
                "primaryPlatformInfo": {"platform": "PS5"},
                "gameTitleInfoList": [
                    {
                        "npTitleId": "TEST00001_00",
                        "titleName": "Previous Game",
                        "format": "PS4",
                        "conceptIconUrl": "https://image.api.playstation.com/old.png",
                    },
                    {
                        "npTitleId": "TEST00002_00",
                        "titleName": "Current Game",
                        "format": "PS5",
                        "conceptIconUrl": "https://image.api.playstation.com/now.png",
                    },
                ],
            }
        },
        "1",
    )
    assert parsed["app_name"] == "Current Game"
    assert parsed["app_id"] == "TEST00002_00"
    assert parsed["image_url"].endswith("/now.png")


def test_app_image_does_not_reuse_previous_game_cover():
    ctrl = _controller()
    ctrl.device.media_info = types.SimpleNamespace(
        cover_art="https://image.api.playstation.com/old-game.png"
    )
    ctrl._media_cover_title = "TEST00001_00"
    ctrl._media_cover = "https://image.api.playstation.com/old-game.png"
    ctrl._psn_presence = {
        "app_name": "Current Game",
        "app_id": "TEST00002_00",
        "image_url": "",
    }
    assert ctrl.app_id == "TEST00002_00"
    assert ctrl.app_image is None


def test_app_image_uses_cover_only_for_matching_title():
    ctrl = _controller()
    ctrl._psn_presence = {"app_name": "Current Game", "app_id": "TEST00002_00", "image_url": ""}
    ctrl._media_cover_title = "TEST00002_00"
    ctrl._media_cover = "https://image.api.playstation.com/now.png"
    assert ctrl.app_image == "https://image.api.playstation.com/now.png"


def test_cover_url_allowlist():
    assert daemon.cover_url_allowed("https://image.api.playstation.com/cover.png")
    assert not daemon.cover_url_allowed("https://example.invalid/cover.png")
    assert not daemon.cover_url_allowed("file:///etc/passwd")


@pytest.mark.asyncio
async def test_refresh_media_info_without_session_updates_current_title():
    ctrl = _controller()
    ctrl.device.connected = False
    ctrl.device.status = {
        "running-app-name": "Current Game",
        "running-app-titleid": "TEST00002_00",
    }
    ctrl._media_cover_title = "TEST00001_00"
    ctrl._media_cover = "https://image.api.playstation.com/old-game.png"
    await ctrl.refresh_media_info()
    assert ctrl._media_cover_title == "TEST00002_00"
    assert ctrl.app_image == "https://image.api.playstation.com/store-cover.png"


@pytest.mark.asyncio
async def test_state_image_url_changes_with_title(monkeypatch):
    ctrl = _controller()
    ctrl.device.is_on = True

    async def fake_download(url: str):
        return PNG, "image/png"

    monkeypatch.setattr(daemon, "download_cover", fake_download)

    app = daemon.make_app(ctrl)
    async with TestClient(TestServer(app)) as client:
        ctrl._psn_presence = {
            "app_name": "First Game",
            "app_id": "TEST00001_00",
            "image_url": "https://image.api.playstation.com/first.png",
        }
        first = await (await client.get("/state")).json()
        cover = await client.get("/cover", params={"title": "TEST00001_00"})
        assert cover.status == 200
        assert await cover.read() == PNG

        ctrl._psn_presence = {
            "app_name": "Second Game",
            "app_id": "TEST00002_00",
            "image_url": "https://image.api.playstation.com/second.png",
        }
        second = await (await client.get("/state")).json()

    assert first["app_id"] == "TEST00001_00"
    assert second["app_id"] == "TEST00002_00"
    assert first["image_url"] != second["image_url"]
    assert "title=TEST00001_00" in first["image_url"]
    assert "title=TEST00002_00" in second["image_url"]
    assert first["image_url"].startswith("http://")
    assert "/cover?" in first["image_url"]


@pytest.mark.asyncio
async def test_state_falls_back_to_home_image_when_cover_missing():
    ctrl = _controller()
    ctrl.device.is_on = True
    ctrl.device.media_info = types.SimpleNamespace(
        cover_art="https://image.api.playstation.com/old-game.png"
    )
    ctrl._psn_presence = {
        "app_name": "Current Game",
        "app_id": "TEST00002_00",
        "image_url": "",
    }
    app = daemon.make_app(ctrl)
    async with TestClient(TestServer(app)) as client:
        state = await (await client.get("/state")).json()
    assert state["app_id"] == "TEST00002_00"
    assert "/home_image" in state["image_url"]
    assert "old-game" not in state["image_url"]


@pytest.mark.asyncio
async def test_stale_presence_cache_expires(tmp_path):
    psn = PsnPresence(token_path=str(tmp_path / "tokens.json"), account_id="1")
    psn._cached_presence = {
        "app_name": "Previous Game",
        "app_id": "TEST00001_00",
        "image_url": "https://image.api.playstation.com/old.png",
    }
    psn._cached_presence_at = time.time() - 120
    psn._last_presence_at = time.time()
    result = await psn.fetch_presence()
    assert result == {}


@pytest.mark.asyncio
async def test_successful_empty_presence_clears_previous_title(tmp_path, monkeypatch):
    psn = PsnPresence(token_path=str(tmp_path / "tokens.json"), account_id="1")
    psn._tokens = {
        "access_token": "token",
        "refresh_token": "refresh",
        "access_expires_at": time.time() + 3600,
    }
    psn._cached_presence = {
        "app_name": "Previous Game",
        "app_id": "TEST00001_00",
        "image_url": "https://image.api.playstation.com/old.png",
    }
    psn._cached_presence_at = time.time()

    class FakeResp:
        status = 200

        async def json(self):
            return {"basicPresences": [{"accountId": "1", "gameTitleInfoList": []}]}

        async def text(self):
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    class FakeSession:
        def get(self, *args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(psn, "_http", lambda: _SessionCM(FakeSession()))
    result = await psn.fetch_presence()
    assert result == {}
    assert psn._cached_presence == {}


class _SessionCM:
    def __init__(self, sess):
        self._sess = sess

    async def __aenter__(self):
        return self._sess

    async def __aexit__(self, *exc):
        return None


def test_keepalive_source_does_not_require_session():
    source = Path(daemon.__file__).read_text()
    start = source.index("async def keepalive_loop")
    body = source[start:source.index("async def amain")]
    assert "refresh_media_info" in body
    assert "if controller.has_session:" not in body.split("refresh_media_info")[0][-200:]
