from __future__ import annotations

import os
from pathlib import Path

import pytest

from cloud_downloader.app.config import Settings
from cloud_downloader.core.models import DirectLink, RemoteFile
from cloud_downloader.devtools.local_server import LocalServer
from cloud_downloader.engines.base import EngineContext, FileTarget, TransferControl, TransferStats
from cloud_downloader.network.client import make_session
from cloud_downloader.network.rate_limiter import ConnectionBudget, RateLimiter


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUD_DL_HOME", str(tmp_path / "home"))


@pytest.fixture
async def server():
    s = LocalServer()
    await s.start()
    yield s
    await s.stop()


@pytest.fixture
async def session():
    s = make_session(timeout_s=5)
    yield s
    await s.close()


class Harness:
    def __init__(self, session, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.control = TransferControl()
        self.logs: list[str] = []
        self.stats = TransferStats(log=self.logs.append)
        self.saved: list[dict] = []
        self.ctx = EngineContext(
            session=session, control=self.control, stats=self.stats, limiter=RateLimiter(0),
            budget=ConnectionBudget(64), settings=self.settings, provider="test",
            save_state=self.saved.append,
        )

    def target(self, url: str, part: Path, state: dict | None = None, refresh=None) -> FileTarget:
        remote = RemoteFile(name=part.name, rel_path=part.name, link=DirectLink(url))

        async def _refresh(_r: RemoteFile) -> DirectLink:
            if refresh:
                return DirectLink(refresh())
            return DirectLink(url)

        return FileTarget(file_id=1, remote=remote, part_path=part, refresh=_refresh, state=state or {})


@pytest.fixture
def harness(session):
    return Harness(session)


def pytest_configure(config):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
