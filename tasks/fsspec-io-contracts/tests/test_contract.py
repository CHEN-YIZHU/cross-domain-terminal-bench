"""Independently written end-to-end cases for the public task contracts."""

import io
from pathlib import Path, PurePosixPath
import stat
import tarfile
import zipfile

import pytest

from fsspec.implementations.asyn_wrapper import AsyncFileSystemWrapper
from fsspec.implementations.dirfs import DirFileSystem
from fsspec.implementations.local import LocalFileSystem
from fsspec.implementations.memory import MemoryFileSystem
from fsspec.implementations.tar import TarFileSystem
from fsspec.implementations.zip import ZipFileSystem


class Member:
    def __init__(self, name):
        self.name = name

    def __fspath__(self):
        return self.name


@pytest.fixture
def memory():
    return MemoryFileSystem(global_store=False, skip_instance_cache=True)


@pytest.mark.parametrize("destination_type", [Path, Member])
def test_download_file_pathlike(memory, tmp_path, destination_type):
    memory.pipe_file("/queue/health", b"payload")
    target = tmp_path / "payload.out"
    memory.get("/queue/health", destination_type(str(target)))
    assert target.read_bytes() == b"payload"


@pytest.mark.parametrize("existing_target", [False, True])
def test_download_directory_pathlike_matches_string(memory, tmp_path, existing_target):
    entries = {"report": b"top", "month/part": b"nested"}
    memory.pipe({f"/queue/{name}": data for name, data in entries.items()})
    reference, pathlike = tmp_path / "string", tmp_path / "pathlike"
    if existing_target:
        reference.mkdir()
        pathlike.mkdir()
    memory.get("/queue", str(reference), recursive=True)
    memory.get("/queue", pathlike, recursive=True)

    def tree(root):
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    assert tree(reference)
    assert tree(pathlike) == tree(reference)


@pytest.mark.parametrize("path_type", [PurePosixPath, Member])
@pytest.mark.parametrize("wrapped_backing", [False, True])
def test_directory_wrapper_accepts_pathlike(memory, path_type, wrapped_backing):
    backing = AsyncFileSystemWrapper(fs=memory, asynchronous=False) if wrapped_backing else memory
    root = DirFileSystem("/project", fs=backing, skip_instance_cache=True)
    root.pipe_file(path_type("parts/chunk"), b"hey")
    root.copy(path_type("parts/chunk"), path_type("parts/backup"))
    assert root.cat_file(path_type("parts/backup")) == b"hey"
    assert root.exists(path_type("parts/backup"))
    root.rm(path_type("parts/chunk"))
    assert not memory.exists("/project/parts/chunk")
    assert memory.cat_file("/project/parts/backup") == b"hey"


def test_directory_wrapper_pathlike_collection(memory):
    root = DirFileSystem("/project", fs=memory, skip_instance_cache=True)
    memory.pipe({"/project/day/one": b"1", "/project/day/two": b"2", "/day/two": b"outside"})
    assert root.cat([PurePosixPath("day/one"), Member("day/two")]) == {
        "day/one": b"1", "day/two": b"2",
    }
    root.rm([Member("day/one"), PurePosixPath("day/two")])
    assert memory.cat_file("/day/two") == b"outside"
    assert not memory.exists("/project/day/one")


@pytest.mark.parametrize("alias", ["/staged/same", "memory:///staged/same"])
@pytest.mark.parametrize("flip", [False, True])
def test_batch_move_keeps_noop_members(memory, alias, flip):
    memory.pipe({"/staged/same": b"hold", "/staged/move": b"release"})
    pairs = [("/staged/same", alias), ("/staged/move", "/staged/published")]
    if flip:
        pairs.reverse()
    sources, destinations = map(list, zip(*pairs))
    memory.mv(sources, destinations)
    assert memory.cat_file("/staged/same") == b"hold"
    assert memory.cat_file("/staged/published") == b"release"
    assert not memory.exists("/staged/move")


@pytest.mark.parametrize("explicit", [False, True])
def test_recursive_remove_preserves_uncopied_depth(memory, explicit):
    if explicit:
        memory.makedirs("/batch/month/week", exist_ok=True)
    memory.pipe({"/batch/top": b"old", "/batch/month/week/raw": b"keep"})
    memory.rm("/batch", recursive=True, maxdepth=2)
    assert not memory.exists("/batch/top")
    assert memory.isdir("/batch/month")
    assert memory.cat_file("/batch/month/week/raw") == b"keep"


@pytest.mark.parametrize("permissions", [0o600, 0o640])
def test_transaction_publish_keeps_mode(tmp_path, permissions):
    fs = LocalFileSystem(skip_instance_cache=True)
    target = tmp_path / "released.json"
    target.write_bytes(b"old")
    target.chmod(permissions)
    with fs.transaction:
        with fs.open(str(target), "wb") as output:
            output.write(b"new")
        assert target.read_bytes() == b"old"
    assert target.read_bytes() == b"new"
    assert stat.S_IMODE(target.stat().st_mode) == permissions


@pytest.mark.parametrize("mode", ["wb", "ab", "w"])
def test_wrapper_write_reaches_backing(memory, mode):
    wrapper = AsyncFileSystemWrapper(fs=memory, asynchronous=False, skip_instance_cache=True)
    memory.pipe_file("/row", b"old")
    with wrapper.open("/row", mode) as handle:
        handle.write("new" if mode == "w" else b"new")
    assert memory.cat_file("/row") == (b"oldnew" if mode == "ab" else b"new")


@pytest.mark.parametrize("commit", [False, True])
def test_wrapper_transaction_visibility(tmp_path, commit):
    disk = LocalFileSystem(skip_instance_cache=True)
    wrapper = AsyncFileSystemWrapper(fs=disk, asynchronous=False, skip_instance_cache=True)
    target = tmp_path / "pending"
    with disk.open(str(target), "wb") as stream:
        stream.write(b"previous")
    with wrapper.open(str(target), "wb", autocommit=False) as stream:
        stream.write(b"pending")
        assert target.read_bytes() == b"previous"
    if commit:
        stream.commit()
    else:
        stream.discard()
    assert target.read_bytes() == (b"pending" if commit else b"previous")


@pytest.mark.parametrize("method", ["pipe_file", "pipe"])
def test_zip_create_collision_and_valid_write(method):
    output = io.BytesIO()
    fs = ZipFileSystem(output, mode="w", skip_instance_cache=True)
    try:
        write = getattr(fs, method)
        write("scope/first", b"first", mode="create")
        with pytest.raises(FileExistsError):
            write("scope/first", b"unexpected", mode="create")
        write("scope/second", b"second", mode="create")
    finally:
        fs.close()
    with zipfile.ZipFile(output) as check:
        assert check.namelist() == ["scope/first", "scope/second"]
        assert check.read("scope/first") == b"first"


def test_zip_rejects_modes_before_effects():
    output = io.BytesIO()
    fs = ZipFileSystem(output, mode="w", skip_instance_cache=True)
    try:
        with pytest.raises(ValueError):
            fs.pipe_file("should-not-exist", b"broken", mode="invalid")
        fs.pipe_file("valid", b"payload", mode="overwrite")
    finally:
        fs.close()
    with zipfile.ZipFile(output) as check:
        assert check.namelist() == ["valid"]


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_tar_reports_missing_link_as_missing_file(tmp_path, kind):
    path = tmp_path / "staging.tar"
    with tarfile.open(path, mode="w") as archive:
        info = tarfile.TarInfo("target")
        info.size = len(b"report")
        archive.addfile(info, io.BytesIO(b"report"))
        for name, destination in [("valid", "target"), ("broken", "missing")]:
            link = tarfile.TarInfo(name)
            link.type = kind
            link.linkname = destination
            archive.addfile(link)
    fs = TarFileSystem(str(path), skip_instance_cache=True)
    try:
        with fs.open("valid", "rb") as handle:
            assert handle.read() == b"report"
        with pytest.raises(FileNotFoundError):
            fs.open("broken", "rb")
    finally:
        fs.close()


@pytest.mark.parametrize("archive_type", ["tar", "zip"])
def test_deep_directory_discovery(tmp_path, archive_type):
    leaf = "/".join(["x"] * 1100 + ["log.txt"])
    archive_path = tmp_path / f"staged.{archive_type}"
    if archive_type == "tar":
        with tarfile.open(archive_path, "w") as archive:
            member = tarfile.TarInfo(leaf)
            member.size = 3
            archive.addfile(member, io.BytesIO(b"log"))
        fs = TarFileSystem(str(archive_path), skip_instance_cache=True)
    else:
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(leaf, b"log")
        fs = ZipFileSystem(str(archive_path), skip_instance_cache=True)
    try:
        assert fs.info("x")["type"] == "directory"
        assert fs.cat_file(leaf) == b"log"
    finally:
        fs.close()
