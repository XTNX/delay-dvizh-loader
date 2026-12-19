from __future__ import annotations

import asyncio
import hashlib
import io
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit

from cloud_downloader.app.config import Settings
from cloud_downloader.core.download_manager import DownloadManager
from cloud_downloader.core.models import (
    ArchiveOption,
    DirectLink,
    JobStatus,
    LinkKind,
    RemoteFile,
    ResolvedLink,
)
from cloud_downloader.devtools.local_server import Scenario, random_bytes
from cloud_downloader.providers.base import Provider
from cloud_downloader.providers.registry import register
from cloud_downloader.storage.database import Database

MB = 1024 * 1024
FOLDER: dict = {}


@register
class FakeFolderProvider(Provider):
    """Тестовый адаптер: «папка» из файлов локального сервера."""

    id = "fake"
    title = "Тестовая папка"
    priority = 0

    @classmethod
    def can_handle(cls, url: str) -> bool:
        return urlsplit(url).scheme == "fake"

    async def get_metadata(self, url: str) -> ResolvedLink:
        spec = FOLDER[url]
        res = self._resolved(url, LinkKind.FOLDER, spec["title"], total_size=spec.get("total"),
                             file_count=len(spec["files"]))
        if spec.get("archive"):
            res.archive = ArchiveOption(RemoteFile(name="a.zip", rel_path="a.zip", link=DirectLink(spec["archive"]),
                                                   extra={"url": spec["archive"]}))
            res.archive_only = spec.get("archive_only", False)
        return res

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        for rel, u, sha in FOLDER[url]["files"]:
            yield RemoteFile(name=rel.rsplit("/", 1)[-1], rel_path=rel, link=DirectLink(u), extra={"url": u},
                             checksums={"sha256": sha} if sha else {})

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        return DirectLink(file.extra["url"])


async def wait_done(m: DownloadManager, job_id: str, timeout: float = 30) -> None:
    for _ in range(int(timeout * 20)):
        st = m.jobs[job_id].status
        if st in (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timeout, status={m.jobs[job_id].status}")


async def make_manager(tmp_path: Path, settings: Settings | None = None) -> DownloadManager:
    m = DownloadManager(settings or Settings(), Database(tmp_path / "db.sqlite"))
    await m.start()
    return m


async def test_single_file_job(server, tmp_path):
    data = random_bytes(6 * MB, seed=11)
    url = server.add_bytes("movie.mkv", data)
    out = tmp_path / "out"
    out.mkdir()
    m = await make_manager(tmp_path)
    try:
        jid = m.add(url, out)
        await wait_done(m, jid)
        assert m.jobs[jid].status == JobStatus.DONE, m.jobs[jid].message
        assert (out / "movie.mkv").read_bytes() == data
        assert not (out / "movie.mkv.part").exists()
        # Повтор той же ссылки: файл с таким именем есть → «(2)».
        jid2 = m.add(url, out)
        await wait_done(m, jid2)
        assert (out / "movie.mkv").exists()
    finally:
        await m.close()


async def test_folder_job_preserves_structure_and_checks_sha(server, tmp_path):
    files = []
    for i in range(12):
        d = random_bytes(200_000 + i * 1000, seed=100 + i)
        u = server.add_bytes(f"f{i}.bin", d)
        files.append((f"sub{i % 3}/../../evil{i}.bin" if i == 0 else f"sub{i % 3}/f{i}.bin", u,
                      hashlib.sha256(d).hexdigest()))
    FOLDER["fake://folder1"] = {"title": "Папка: тест", "files": files}
    out = tmp_path / "out"
    out.mkdir()
    m = await make_manager(tmp_path)
    try:
        jid = m.add("fake://folder1", out)
        await wait_done(m, jid)
        rt = m.jobs[jid]
        assert rt.status == JobStatus.DONE, rt.message
        root = out / "Папка_ тест"
        assert (root / "sub1" / "f1.bin").exists()
        assert (root / "sub0" / "evil0.bin").exists()  # «..» вычищены, за папку не вышли
        assert rt.files_done == 12
        assert rt.verified == "content"
    finally:
        await m.close()


async def test_folder_wrong_checksum_fails_file(server, tmp_path):
    u = server.add_bytes("bad.bin", random_bytes(300_000, seed=5))
    FOLDER["fake://folder2"] = {"title": "bad", "files": [("bad.bin", u, "0" * 64)]}
    out = tmp_path / "out"
    out.mkdir()
    m = await make_manager(tmp_path)
    try:
        jid = m.add("fake://folder2", out)
        await wait_done(m, jid, timeout=60)
        assert m.jobs[jid].status == JobStatus.FAILED
        assert not (out / "bad" / "bad.bin").exists()  # повреждённый файл не получает статус скачанного
    finally:
        await m.close()


async def test_archive_strategy_extracts_and_removes_zip(server, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(5):
            zf.writestr(f"docs/{i}.txt", f"file {i}" * 100)
        zf.writestr("../escape.txt", "nope")
    u = server.add_bytes("folder.zip", buf.getvalue())
    FOLDER["fake://folder3"] = {"title": "Архивная", "files": [], "archive": u, "archive_only": True}
    out = tmp_path / "out"
    out.mkdir()
    m = await make_manager(tmp_path)
    try:
        jid = m.add("fake://folder3", out)
        await wait_done(m, jid)
        rt = m.jobs[jid]
        assert rt.status == JobStatus.DONE, rt.message
        assert (out / "Архивная" / "docs" / "3.txt").exists()
        assert (out / "Архивная" / "escape.txt").exists()
        assert not (out / "escape.txt").exists()
        assert not list(out.glob("*.zip"))
    finally:
        await m.close()


async def test_crash_recovery_resumes_from_db(server, tmp_path):
    data = random_bytes(16 * MB, seed=21)
    url = server.add_bytes("crash.bin", data, Scenario(rate=MB))
    out = tmp_path / "out"
    out.mkdir()
    s = Settings(mode="manual", connections=4)
    m = await make_manager(tmp_path, s)
    jid = m.add(url, out)
    await asyncio.sleep(2.5)
    # «Аварийное завершение»: задачи обрываются без паузы.
    m.jobs[jid].task.cancel()
    await asyncio.sleep(0.1)
    await m.session.close()
    m.db.close()
    assert (out / "crash.bin.part").exists()

    server.scenarios["crash.bin"].rate = 0
    sent_before = server.bytes_sent
    m2 = await make_manager(tmp_path, s)
    try:
        assert jid in m2.jobs
        await wait_done(m2, jid)
        assert m2.jobs[jid].status == JobStatus.DONE, m2.jobs[jid].message
        assert hashlib.sha256((out / "crash.bin").read_bytes()).digest() == hashlib.sha256(data).digest()
        assert server.bytes_sent - sent_before < len(data)  # докачка, а не загрузка с нуля
    finally:
        await m2.close()
