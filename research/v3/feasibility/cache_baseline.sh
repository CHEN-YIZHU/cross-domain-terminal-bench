python3 - <<'PY'
from pathlib import Path
import urllib.request,tarfile,hashlib,json,subprocess,os
root=Path('/tmp/takehome-v3-cache');root.mkdir(exist_ok=True)
sha='bf64bdf40ca7047f86ae146ac36e5765bf581bf1'
url='https://codeload.github.com/fsspec/filesystem_spec/tar.gz/'+sha
with urllib.request.urlopen(url,timeout=30) as r:b=r.read(5000000)
(root/'source.tgz').write_bytes(b)
with tarfile.open(root/'source.tgz') as t:t.extractall(root/'broken',filter='data')
with tarfile.open('/tmp/fsspec-cache-authoring.tgz') as t:t.extractall(root/'authoring',filter='data')
checkout=next((root/'broken').iterdir())
print(json.dumps({'base':sha,'url':url,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest(),'checkout':str(checkout)}),flush=True)
env={**os.environ,'PYTHONPATH':str(checkout),'PYTHONDONTWRITEBYTECODE':'1','PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1'}
paths=['fsspec/implementations/tests/test_cached.py','fsspec/tests/test_core.py','fsspec/tests/test_api.py']
cmd=['python3','-m','pytest','-q','--disable-warnings','-p','pytest_mock','-p','pytest_asyncio.plugin',*paths]
with (root/'broken-native.log').open('w') as out:
 r=subprocess.run(cmd,cwd=checkout,env=env,stdout=out,stderr=subprocess.STDOUT,timeout=360)
print('broken_native_exit',r.returncode,flush=True)
print((root/'broken-native.log').read_text()[-8000:],flush=True)
import shutil
healthy=root/'healthy';shutil.copytree(checkout,healthy)
subprocess.run(['git','init','-q',str(healthy)],check=True)
for n in [2482,2476,2547]:
 patch=root/'authoring'/('gold-'+str(n)+'.diff')
 r=subprocess.run(['git','apply',str(patch)],cwd=healthy,text=True,capture_output=True)
 print(json.dumps({'apply_gold':n,'return_code':r.returncode,'stderr':r.stderr[:1500]}),flush=True)
 if r.returncode:raise RuntimeError('production patch did not apply cleanly')
env['PYTHONPATH']=str(healthy)
with (root/'healthy-native.log').open('w') as out:
 r=subprocess.run(cmd,cwd=healthy,env=env,stdout=out,stderr=subprocess.STDOUT,timeout=360)
print('healthy_native_exit',r.returncode,flush=True)
print((root/'healthy-native.log').read_text()[-8000:],flush=True)
with tarfile.open('/tmp/takehome-v3-cache-preflight.tgz','w:gz') as t:
 for p in root.iterdir():
  if p.is_file() or p.name=='authoring':t.add(p,arcname=p.name)
PY
