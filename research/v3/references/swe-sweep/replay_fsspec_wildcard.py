"""Independently probe the reported wildcard contract on a supplied checkout."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import fsspec
from fsspec.implementations.memory import MemoryFileSystem


class WildcardContract(unittest.TestCase):
    def setUp(self):
        self.fs = MemoryFileSystem(skip_instance_cache=True)
        self.fs.store.clear()
        self.fs.pseudo_dirs = [""]
        self.fs.pipe_file("/delivery/red.csv", b"red")
        self.fs.pipe_file("/delivery/blue.txt", b"blue")

    def test_relative_pattern(self):
        files = fsspec.open_files("delivery/*.csv", protocol="memory")
        self.assertEqual([f.path for f in files], ["/delivery/red.csv"])

    def test_backend_receives_relative_pattern(self):
        patterns = []
        glob = MemoryFileSystem.glob

        def record(fs, pattern, *args, **kwargs):
            patterns.append(pattern)
            return glob(fs, pattern, *args, **kwargs)

        with patch.object(MemoryFileSystem, "glob", record):
            fsspec.open_files("delivery/*.csv", protocol="memory")
        self.assertEqual([pattern.lstrip("/") for pattern in patterns], ["delivery/*.csv"])

    def test_explicit_url(self):
        files = fsspec.open_files("memory:///delivery/*.csv")
        self.assertEqual([f.path for f in files], ["/delivery/red.csv"])

    def test_concrete_relative_path(self):
        files = fsspec.open_files("delivery/red.csv", protocol="memory")
        self.assertEqual([f.path for f in files], ["/delivery/red.csv"])


if __name__ == "__main__":
    tree = Path(sys.argv[1]).resolve()
    assert Path(fsspec.__file__).resolve().is_relative_to(tree)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WildcardContract)
    checks = [test.id().rsplit(".", 1)[-1] for test in suite]
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    assert not result.errors
    failed = {test.id().rsplit(".", 1)[-1] for test, _ in result.failures}
    print(json.dumps({name: name not in failed for name in checks}))
