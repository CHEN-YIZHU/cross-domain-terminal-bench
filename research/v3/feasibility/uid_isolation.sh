python3 - <<'PY'
from pathlib import Path
import os,subprocess,sys,json,tempfile,textwrap
root=Path(tempfile.mkdtemp(prefix='v3-isolation-'));root.chmod(0o755)
private=root/'private';private.mkdir(mode=0o700);(private/'expected.txt').write_text('synthetic-verifier-canary')
public=root/'public.txt';public.write_text('public-fixture');public.chmod(0o644)
scratch=root/'scratch';scratch.mkdir();os.chown(scratch,65534,65534)
script='''import os,json,ctypes
os.setgroups([]);os.setgid(65534);os.setuid(65534)
assert ctypes.CDLL(None).prctl(38,1,0,0,0)==0
r={"uid":os.getuid(),"public_read":open(PUBLIC).read()=="public-fixture"}
try:open(PRIVATE).read();r["private_read_denied"]=False
except PermissionError:r["private_read_denied"]=True
try:os.setuid(0);r["root_recovery_denied"]=False
except PermissionError:r["root_recovery_denied"]=True
open(SCRATCH+"/own-output","w").write("candidate-output")
r["scratch_write"]=True
print(json.dumps(r))
'''.replace('PUBLIC',repr(str(public))).replace('PRIVATE',repr(str(private/'expected.txt'))).replace('SCRATCH',repr(str(scratch)))
r=subprocess.run([sys.executable,'-I','-c',script],capture_output=True,text=True,env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
print(json.dumps({'parent_uid':os.getuid(),'child_exit':r.returncode,'child_result':json.loads(r.stdout) if r.returncode==0 else None,'error_type':'child_error' if r.returncode else None}))
PY
