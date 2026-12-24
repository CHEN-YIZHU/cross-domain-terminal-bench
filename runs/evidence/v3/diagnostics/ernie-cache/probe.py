import errno
import json
from pathlib import Path
import tempfile
import fsspec
from fsspec.implementations.cached import WholeFileCacheFileSystem
from fsspec.implementations.local import LocalFileSystem

class FaultyLocal(LocalFileSystem):
    failed = None

    def ukey(self, path):
        if self._strip_protocol(path) == self.failed:
            raise OSError(errno.EIO, "metadata unavailable")
        return super().ukey(path)

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    left, right = root / 'left', root / 'right'
    for f in (left,right): f.write_bytes(b'old')
    backend = FaultyLocal(skip_instance_cache=True)
    fs = WholeFileCacheFileSystem(fs=backend, check_files=True, cache_storage=str(root/'cache'))
    assert list(fs.cat([str(left),str(right)]).values()) == [b'old',b'old']
    for f in (left,right): f.write_bytes(b'new-longer-content')
    backend.failed = str(right)
    propagated = False
    try:
        fs.cat([str(left),str(right)])
    except OSError as e:
        propagated = e.errno==errno.EIO
    backend.failed = None
    observed = fs.cat_file(str(left))
    fresh = observed == b'new-longer-content'
    result = {'metadata_failure_propagated':propagated,'after_retry':observed.decode(),'fresh':fresh}
    backend.pipe_file(str(root/'region'),b'0123456789')
    result['negative_end'] = fs.cat_file(str(root/'region'), end=-1).decode()
    print(json.dumps(result))
