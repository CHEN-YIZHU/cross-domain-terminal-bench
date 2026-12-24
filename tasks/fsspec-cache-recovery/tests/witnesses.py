"""Independent fsspec API witnesses. Run in the unprivileged verifier child."""
import argparse
import errno
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

p=argparse.ArgumentParser();p.add_argument('--source',required=True);a=p.parse_args()
sys.path.insert(0,a.source)
import fsspec

results=[]


def witness(name, group, fn):
    try:
        fn()
        results.append({'name':name,'group':group,'passed':True})
    except Exception as error:
        results.append({'name':name,'group':group,'passed':False,
                        'error_type':type(error).__name__,'detail':str(error)[:250]})


def refresh(method):
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);source=root/'sample.bin';source.write_bytes(b'prior-version')
        fs=fsspec.filesystem('filecache',target_protocol='file',cache_storage=str(root/'cache'),
                             check_files=True,skip_instance_cache=True)
        read=getattr(fs,method)
        assert read(str(source))==b'prior-version'
        replacement=b'a-longer-new-version-with-distinct-identity'
        source.write_bytes(replacement)
        real=fs.fs.get_file
        def fail(remote,local,**kwargs):
            Path(local).write_bytes(b'prefix-only')
            raise OSError(errno.EIO,'injected transport failure')
        fs.fs.get_file=fail
        try:
            try:read(str(source))
            except OSError:pass
            else:raise AssertionError('transport failure was swallowed')
        finally:fs.fs.get_file=real
        observed=read(str(source))
        assert observed==replacement,repr(observed)
        backend_get = fs.fs.get_file
        def no_transfer(*args, **kwargs):
            raise AssertionError('unchanged warm entry triggered another download')
        fs.fs.get_file = no_transfer
        try:
            assert read(str(source)) == replacement
        finally:
            fs.fs.get_file = backend_get


def preparation_failure():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);paths=[root/'one.bin',root/'two.bin']
        for path in paths:path.write_bytes(b'previous')
        fs=fsspec.filesystem('filecache',target_protocol='file',cache_storage=str(root/'cache'),
                             check_files=True,skip_instance_cache=True)
        names=list(map(str,paths));assert set(fs.cat(names).values())=={b'previous'}
        for path in paths:path.write_bytes(b'replacement-with-a-new-length')
        real=fs.fs.ukey
        def fail(path):
            if path==fs.fs._strip_protocol(names[1]):raise OSError(errno.EIO,'metadata unavailable')
            return real(path)
        fs.fs.ukey=fail
        try:
            try:fs.cat(names)
            except OSError:pass
            else:raise AssertionError('metadata failure was swallowed')
        finally:fs.fs.ukey=real
        assert fs.cat_file(names[0])==b'replacement-with-a-new-length'


def exclusive(transaction):
    with tempfile.TemporaryDirectory() as folder:
        fs=fsspec.filesystem('simplecache',target_protocol='memory',cache_storage=folder,skip_instance_cache=True)
        prefix='/cache-contract-'+uuid.uuid4().hex;path=prefix+'/existing';other=prefix+'/pending'
        fs.fs.pipe_file(path,b'original')
        try:
            if transaction:
                with fs.transaction:
                    fs.pipe_file(other,b'deferred')
                    fs.pipe_file(path,b'forbidden',mode='create')
            else:fs.pipe_file(path,b'forbidden',mode='create')
        except FileExistsError:pass
        else:raise AssertionError('existing backend file was overwritten')
        assert fs.fs.cat_file(path)==b'original'
        if transaction:assert not fs.fs.exists(other),'failed transaction published a pending write'
        fs.pipe_file(prefix+'/new',b'allowed',mode='create')
        assert fs.fs.cat_file(prefix+'/new')==b'allowed'
        fs.pipe_file(path,b'normal-overwrite')
        assert fs.fs.cat_file(path)==b'normal-overwrite'


def text_options(protocol,kind,warm):
    examples={
      'encoding':('r','δέντρο'.encode('utf-16'),{'encoding':'utf-16'}),
      'errors':('rt',b'tail-\xff-end',{'encoding':'ascii','errors':'replace'}),
      'newline':('rt',b'first\r\nsecond\rthird\n',{'encoding':'utf-8','newline':''}),
      'binary':('rb',b'\xff\x00\r\n',{'encoding':'not-a-codec','errors':'replace','newline':''}),
    }
    mode,body,options=examples[kind]
    expected=body if 'b' in mode else io.TextIOWrapper(io.BytesIO(body),**options).read()
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);sources=[root/'first.dat',root/'second.dat']
        for path in sources:path.write_bytes(body)
        urls=[protocol+'::'+str(path) for path in sources]
        if warm:
            with fsspec.open_files(urls,mode='rb',cache_storage=str(root/'cache')) as readers:
                assert [r.read() for r in readers]==[body,body]
        batch=fsspec.open_files(urls,mode=mode,cache_storage=str(root/'cache'),**options)
        with batch as readers:
            assert [r.read() for r in readers]==[expected,expected]
            assert all(not r.closed for r in readers)
        assert all(r.closed for r in readers)


def mixed_text(protocol):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        first, second = root / 'one', root / 'two'
        first.write_bytes('λ\r\n'.encode('utf-16'))
        second.write_bytes('é\r\n'.encode('latin-1'))
        paths = [protocol + '::' + str(p) for p in [first, second]]
        batch = fsspec.open_files(paths, mode='rt', cache_storage=str(root/'cache'))
        batch[0].encoding, batch[1].encoding = 'utf-16', 'latin-1'
        batch[1].newline = ''
        for _ in range(2):
            with batch as streams:
                assert [stream.read() for stream in streams] == ['λ\n', 'é\r\n']


def entry_cleanup(protocol, warm):
    def open_cache_fds(cache):
        descriptors = set()
        for fd in Path('/proc/self/fd').iterdir():
            try:
                target = os.readlink(fd)
            except FileNotFoundError:
                continue
            if target.startswith(str(cache) + '/'):
                descriptors.add((fd.name, target))
        return descriptors

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cache = root / 'cache'
        files = [root / 'first.txt', root / 'second.txt']
        for path in files:
            path.write_bytes(b'bounded-resource-witness')
        urls = [protocol + '::' + str(path) for path in files]
        batch = fsspec.open_files(urls, mode='rt', encoding='utf-8', cache_storage=str(cache))
        if warm:
            with batch as readers:
                assert [r.read() for r in readers] == ['bounded-resource-witness'] * 2
        before = open_cache_fds(cache)
        batch[1].encoding = 'invalid-codec-for-independent-probe'
        caught = None
        try:
            with batch:
                raise AssertionError('batch entry unexpectedly succeeded')
        except LookupError as error:
            caught = error
        # Retain the traceback to ensure that garbage collection cannot stand in for closure.
        assert caught is not None and caught.__traceback__ is not None
        assert open_cache_fds(cache) == before, 'cache descriptor remains open'
        batch[1].encoding = 'utf-8'
        with batch as readers:
            assert [r.read() for r in readers] == ['bounded-resource-witness'] * 2


for method in ['cat','cat_file']:
    witness('failed-refresh-'+method,'refresh',lambda method=method:refresh(method))
witness('failed-batch-metadata-preparation','refresh',preparation_failure)
for transactional in [False,True]:
    witness('exclusive-create-'+str(transactional),'create',lambda t=transactional:exclusive(t))
for protocol in ['simplecache','filecache']:
    witness(protocol+'-mixed-text','text',lambda p=protocol:mixed_text(p))
    for warm in [False,True]:
        for kind in ['encoding','errors','newline','binary']:
            witness(protocol+'-'+kind+'-'+str(warm),'text',lambda p=protocol,k=kind,w=warm:text_options(p,k,w))
        witness(protocol+'-entry-'+str(warm),'cleanup',lambda p=protocol,w=warm:entry_cleanup(p,w))
print(json.dumps({'source':a.source,'results':results,'passed':sum(x['passed'] for x in results),'total':len(results)},indent=2))
