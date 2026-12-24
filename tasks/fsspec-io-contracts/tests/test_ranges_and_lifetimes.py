"""Range, directory and ownership cases exercised with small offline fixtures."""

from concurrent.futures import Future
import gzip
import io
import tarfile

import pytest

import fsspec
from fsspec import caching
from fsspec.caching import BackgroundBlockCache, BlockCache
from fsspec.core import OpenFile, OpenFiles
from fsspec.implementations.cache_metadata import CacheMetadata
from fsspec.implementations.dirfs import DirFileSystem
from fsspec.implementations.local import LocalFileSystem
from fsspec.implementations.memory import MemoryFileSystem
from fsspec.implementations.tar import TarFileSystem
from fsspec.spec import AbstractBufferedFile
from fsspec.utils import read_block


class RunImmediately:
    """Make background requests observable without a scheduling race."""

    def __init__(self, *args, **kwargs):
        pass

    def submit(self, fn, *args, **kwargs):
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as error:
            future.set_exception(error)
        return future

    def shutdown(self, *args, **kwargs):
        pass


@pytest.mark.parametrize("cache_type", [BlockCache, BackgroundBlockCache])
@pytest.mark.parametrize("payload_size", [12, 14])
def test_block_fetches_respect_the_end(monkeypatch, cache_type, payload_size):
    monkeypatch.setattr(caching, "ThreadPoolExecutor", RunImmediately)
    payload = bytes(range(payload_size))
    observed = []

    def fetch(start, end):
        observed.append((start, end))
        return payload[start:end]

    cache = cache_type(4, fetch, payload_size)
    try:
        assert cache._fetch(payload_size - 3, payload_size) == payload[-3:]
        assert cache._fetch(0, 3) == payload[:3]
        assert observed
        assert all(0 <= start < end <= payload_size for start, end in observed)
    finally:
        if hasattr(cache, "close"):
            cache.close()


@pytest.mark.parametrize("storage", ["memory", "file"])
def test_read_with_delimiter_past_end(storage, tmp_path):
    fs = fsspec.filesystem(storage, skip_instance_cache=True)
    name = str(tmp_path / "groups")
    fs.pipe_file(name, b"red||blue")
    try:
        assert fs.read_block(name, 40, 3, delimiter=b"||") == b""
    finally:
        fs.rm(name)


def test_delimiter_split_at_first_complete_record():
    payload = b"prefix||middle||end"
    assert read_block(io.BytesIO(payload), 2, None, b"||", split_before=True) == b"||middle||end"
    assert read_block(io.BytesIO(payload), 2, None, b"||") == b"middle||end"


def cache_entry(name):
    return {"fn": name, "blocks": {0}, "time": 1, "uid": name}


@pytest.mark.parametrize("interleaved_writer", [False, True])
def test_eviction_survives_reload(tmp_path, interleaved_writer):
    root = [str(tmp_path)]
    for name in ("cold", "hot"):
        (tmp_path / name).write_bytes(name.encode())
    old = CacheMetadata(root)
    old.update_file("cold", cache_entry("cold"))
    if interleaved_writer:
        old.save()
        other = CacheMetadata(root)
        other.load()
        other.update_file("hot", cache_entry("hot"))
        other.save()
    else:
        old.update_file("hot", cache_entry("hot"))
    assert old.pop_file("cold") == str(tmp_path / "cold")
    saved = CacheMetadata(root)
    saved.load()
    assert set(saved.cached_files[-1]) == {"hot"}


def test_file_close_releases_mapped_range(tmp_path):
    fs = MemoryFileSystem(global_store=False, skip_instance_cache=True)
    fs.pipe_file("/range", b"archive bytes")
    backing = tmp_path / "persistent.map"
    stream = AbstractBufferedFile(
        fs, "/range", block_size=3, cache_type="mmap", cache_options={"location": str(backing)},
    )
    mapping = stream.cache.cache
    try:
        with pytest.raises(LookupError, match="stop"):
            with stream:
                assert stream.read() == b"archive bytes"
                raise LookupError("stop")
        assert mapping.closed
        assert backing.read_bytes() == b"archive bytes"
    finally:
        stream.close()
        if not mapping.closed:
            mapping.close()


@pytest.mark.parametrize("detail", [True, False])
def test_wrapped_walk_respects_caller_pruning(detail):
    fs = MemoryFileSystem(global_store=False, skip_instance_cache=True)
    fs.pipe({"/root/work/skip/a": b"a", "/root/work/keep/b": b"b"})
    wrapped = DirFileSystem("/root", fs=fs, skip_instance_cache=True)
    gen = wrapped.walk("work", topdown=True, detail=detail)
    root, directories, _ = next(gen)
    assert root == "work"
    if detail:
        assert directories["keep"]["name"] == "work/keep"
        del directories["skip"]
    else:
        directories.remove("skip")
    assert [path for path, _, _ in gen] == ["work/keep"]


class FailingClose(io.BytesIO):
    def close(self):
        if not self.closed:
            super().close()
            raise RuntimeError("stream close failed")


class FixtureFS:
    def __init__(self, handles):
        self.handles = handles

    def open(self, name, *args, **kwargs):
        if name not in self.handles:
            raise FileNotFoundError(name)
        return self.handles[name]


def test_batch_entry_closes_handles_after_missing_second_file():
    handle = io.BytesIO(b"data")
    fs = FixtureFS({"source": handle})
    suite = OpenFiles([OpenFile(fs, "source"), OpenFile(fs, "missing")], fs=fs, mode="rb")
    with pytest.raises(FileNotFoundError, match="missing"):
        with suite:
            pytest.fail("A batch with a missing input was opened")
    assert handle.closed


def test_batch_exit_closes_peer_after_close_error():
    bad, peer = FailingClose(b"a"), io.BytesIO(b"b")
    fs = FixtureFS({"bad": bad, "peer": peer})
    bundle = OpenFiles([OpenFile(fs, "bad"), OpenFile(fs, "peer")], fs=fs, mode="rb")
    with pytest.raises(RuntimeError, match="stream close failed"):
        with bundle as inputs:
            assert [stream.read() for stream in inputs] == [b"a", b"b"]
    assert bad.closed and peer.closed


@pytest.mark.parametrize("failure", [None, "compression"])
def test_tar_closes_owned_stream_on_success_and_error(tmp_path, monkeypatch, failure):
    path = tmp_path / "bundle.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        entry = tarfile.TarInfo("manifest")
        entry.size = 4
        archive.addfile(entry, io.BytesIO(b"done"))

    opened = []
    open_local = LocalFileSystem._open

    def track(self, filename, *args, **kwargs):
        stream = open_local(self, filename, *args, **kwargs)
        if str(filename) == str(path):
            opened.append(stream)
        return stream

    monkeypatch.setattr(LocalFileSystem, "_open", track)
    armed = False
    if failure:
        old_close = gzip.GzipFile.close

        def fail_close(stream):
            was_active = armed and not stream.closed and stream.mode == gzip.READ
            old_close(stream)
            if was_active:
                raise RuntimeError("injected compression error")

        # Install the fault before resources register their close callbacks.
        monkeypatch.setattr(gzip.GzipFile, "close", fail_close)
    fs = TarFileSystem(str(path), skip_instance_cache=True)
    assert opened and fs.cat_file("manifest") == b"done"
    if failure:
        armed = True
        with pytest.raises(RuntimeError, match="injected compression error"):
            fs.close()
    else:
        fs.close()
    assert all(stream.closed for stream in opened)


def test_tar_keeps_borrowed_stream_open():
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        entry = tarfile.TarInfo("manifest")
        entry.size = 4
        archive.addfile(entry, io.BytesIO(b"done"))
    raw.seek(0)
    fs = TarFileSystem(fo=raw, skip_instance_cache=True)
    fs.close()
    assert not raw.closed
    raw.close()
