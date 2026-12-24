"""Final Harbor image publication stage. Uses the pipeline's CCE slots and registry.

Build and score assets remain separate. A publication with an unknown outcome is
reconciled by its immutable tag or saved snapshot receipt, never blindly replayed.
"""
from __future__ import annotations

import base64
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import tarfile
import time
import tomllib
from urllib.parse import urljoin, urlparse

import httpx
import toml

from .common import ROOT, config, read, save
from .cce import Session, CCEUnknown, _environment

HOST = 'ccr-29e67cht-pub.cnc.bj.baidubce.com'
from .delivery_contract import PROFILE, check_task, check_rewards
BAD_ENV = re.compile(r'(KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE|_AK$|_SK$|^ENV_HOST_|^DATAENG_|^INFRA_|^AMU_|^RLE_)', re.I)
HARMLESS = {'GPG_KEY','GPG_KEYS','PYTHON_GPG_KEY','NODE_GPG_KEYS','RUBY_GPG_KEY'}
CACHE=Path('/root/paddlejob/pfsl3space/sunyuxuan03/delivery/prebuilt-image-delivery-20261117/cache')


def public_image_env(key, value):
    """Only typed public settings or public signing fingerprints may match BAD_ENV."""
    key = key.upper()
    if key in HARMLESS:
        fingerprints = value.split()
        return bool(fingerprints) and all(
            re.fullmatch(r"[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64}", item)
            for item in fingerprints
        )
    if key in ("TIKTOKEN_CACHE_DIR", "DEEPDOC_TIKTOKEN_CACHE_DIR"):
        if value in ("/root/.cache/tiktoken", "/ragflow/ragflow_deps", "/root/.cache/deepdoc/tiktoken_cache"):
            return True
        return bool(re.fullmatch(r"/(?:opt|tmp|root|var/cache)/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]*tiktoken[A-Za-z0-9_.-]*", value))
    if key in ("TOKENIZERS_PARALLELISM", "ASC_BYPASS_KEYCHAIN", "REDIS_PASSWORD_DISABLED_IN_TESTS"):
        return value.lower() in ("0", "1", "false", "true")
    if key == "APM_GIT_CREDENTIAL_TIMEOUT":
        return bool(re.fullmatch(r"[0-9]{1,5}", value))
    return False


# Frozen, offline fixtures inspected for these nine tasks. Do not accept
# arbitrary values in credential-named fields or apply one task's rule to another.
OFFLINE_FIXTURE_ENV = {
    "appsmithorg__appsmith": {"APPSMITH_ENCRYPTION_PASSWORD": "password"},
    "appwrite__appwrite": {"_APP_OPENSSL_KEY_V1": "your-secret-key"},
    "getmoto__moto": {"AWS_ACCESS_KEY_ID": "foobar_key", "AWS_SECRET_ACCESS_KEY": "foobar_secret"},
    "haohao-end__openagent": {"OPENAI_API_KEY": "sk-test"},
    "infiniflow__ragflow": {"ZHIPU_AI_API_KEY": "dummy", "SILICONFLOW_API_KEY": "dummy"},
    "kanishjebamathewm__truxify": {
        "SHARD_PASSWORD_NORTH": "test-shard-north",
        "SHARD_PASSWORD_SOUTH": "test-shard-south",
        "SHARD_PASSWORD_EAST": "test-shard-east",
        "SHARD_PASSWORD_WEST": "test-shard-west",
    },
    "ministackorg__ministack": {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"},
    "php__php-src": {"MYSQL_TEST_PASSWD": "root"},
    "we-promise__sure": {"POSTGRES_PASSWORD": "postgres", "PLAID_SECRET": "bar"},
    "ayunis-core__ayunis-core": {"POSTGRES_PASSWORD": "postgres"},
    "getlago__lago-api": {
        "RAILS_MASTER_KEY": "N+XcWoGDzKjuoxrU8BIPN5D0/GSuqx9s",
        "SECRET_KEY_BASE": "cvIAI6ycC0OnVDRAjT5hmbRxnjCxl4YB",
        "ENCRYPTION_PRIMARY_KEY": "5I9mjfzry2P787x4S5ZuDdJwXNgYEwqo",
        "ENCRYPTION_DETERMINISTIC_KEY": "SGiZzmh18EjBF9gSW8LCNk7pelauWVr4",
        "ENCRYPTION_KEY_DERIVATION_SALT": "q3pkMw34ZkRPFSf2LmtWe705yw532Pf7",
        "LAGO_CLICKHOUSE_PASSWORD": "",
    },
    "grafana__oncall": {"SLACK_CLIENT_OAUTH_SECRET": "1", "PAGERDUTY_API_TOKEN": "test", "ONCALL_API_TOKEN": "test"},
    "grafana-cold-storage__oncall": {"PAGERDUTY_API_TOKEN": "test", "ONCALL_API_TOKEN": "test"},
    "harperfast__harper": {"HDB_ADMIN_PASSWORD": "password"},
    "jaal-yantra-textiles__v2": {"DB_PASSWORD": ""},
    "martinezsalmeron__dentalpin": {"SECRET_KEY": "test-secret-key-for-ci-0123456789abcdef"},
    "mozilla-ai__any-llm": {"GEMINI_API_KEY": "test-key"},
    "nautobot__nautobot": {"NAUTOBOT_DB_PASSWORD": "decinablesprewad"},
    "opsmill__infrahub": {"INFRAHUB_DB_PASSWORD": "admin"},
    "reviactyl__panel": {"APP_KEY": "SomeRandomString3232RandomString"},
    "saleor__saleor": {"SECRET_KEY": "ci-test"},
    "tracecathq__tracecat": {
        "TRACECAT__SERVICE_KEY": "test-service-key",
        "TRACECAT__SIGNING_SECRET": "test-signing-secret",
        "USER_AUTH_SECRET": "test-user-auth-secret",
        "TRACECAT__DB_ENCRYPTION_KEY": "Ye0gIDmFd4zu9RtsU76IcwYjvr8i9Un3d1lWXLlsMXs=",
        "MINIO_ROOT_PASSWORD": "password",
        "AWS_ACCESS_KEY_ID": "minio",
        "AWS_SECRET_ACCESS_KEY": "password",
    },
    "ustaxcourt__ef-cms": {"AWS_ACCESS_KEY_ID": "S3RVER", "AWS_SECRET_ACCESS_KEY": "S3RVER"},
    "vectorize-io__hindsight": {"GITHUB_TOKEN": "dummy-for-offline-tests"},
    "wandb__weave": {
        "WANDB_API_KEY": "DUMMY_API_KEY",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "GOOGLE_API_KEY": "",
        "GEMINI_API_KEY": "",
        "MISTRAL_API_KEY": "",
        "GROQ_API_KEY": "",
        "HUGGINGFACE_API_KEY": "",
        "NOTDIAMOND_API_KEY": "",
        "NVIDIA_API_KEY": "",
    },
    "cap-go__capgo": {
        "SUPABASE_ANON_KEY": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InRpbmJhc2UiLCJyb2xlIjoiYW5vbiIsImlhdCI6MTc5NDg5ODk0OCwiZXhwIjoyMTEwMjU4OTQ4fQ.pHzKxhhDbnBwzhxZgRnpvB_zay0BJr2PP0qqBa5l6Yk",
        "SUPABASE_SERVICE_KEY": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InRpbmJhc2UiLCJyb2xlIjoic2VydmljZV9yb2xlIiwiaWF0IjoxNzk0ODk4OTQ4LCJleHAiOjIxMTAyNTg5NDh9.5OhuLa6PGBWWZmV2XlLnr2-OxsRjMlKdzKT4zWNf5hM",
        "SUPABASE_SERVICE_ROLE_KEY": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InRpbmJhc2UiLCJyb2xlIjoic2VydmljZV9yb2xlIiwiaWF0IjoxNzk0ODk4OTQ4LCJleHAiOjIxMTAyNTg5NDh9.5OhuLa6PGBWWZmV2XlLnr2-OxsRjMlKdzKT4zWNf5hM",
        "API_SECRET": "testsecret",
        "TINBASE_JWT_SECRET": "swesweep-test-secret",
    },
    "everruns__everruns": {"SECRETS_ENCRYPTION_KEY": "kek-v1:8B3uCQ4Znx45hl5nB+PKVriRrj/KtEVM+wBZ2VGa9vY="},
    "flagsmith__flagsmith": {"DJANGO_SECRET_KEY": "test-secret-key"},
    "mem0ai__mem0": {"JWT_SECRET": "offline-test-jwt-secret-0123456789abcdef0123456789abcdef"},
    "significant-gravitas__autogpt": {
        "ENCRYPTION_KEY": "mXt5ddlK0tB2mCMFKiW-tYnLxr3-A9fsXSGJbSOJnr8=",
        "UNSUBSCRIBE_SECRET_KEY": "4GhxpNAM5tBKKSfyMgoo-NdUaiwyyOyCxR7lR_KZQ8c=",
    },
    "simstudioai__sim": {"ENCRYPTION_KEY": "7cf672e460e430c1fba707575c2b0e2ad5a99dddf9b7b7e3b5646e630861db1c"},
    "supabase__supabase-py": {"SUPABASE_TEST_KEY": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6ImFub24iLCJleHAiOjE5ODM4MTI5OTZ9.CRXP1A7WOeoJeXxjNni43kdQwgnWNReilDMblYTn_I0"},
    "superplanehq__superplane": {
        "DB_PASSWORD": "the-cake-is-a-lie",
        "OIDC_KEYS_PATH": "/superplane/test/fixtures/oidc-keys",
        "ENCRYPTION_KEY": "1234567890abcdefghijklmnopqrstuv",
        "JWT_SECRET": "1234567890abcdefghijklmnopqrstuv",
        "SESSION_SECRET": "1234567890abcdefghijklmnopqrstuv",
        "ENABLE_PASSWORD_LOGIN": "yes",
    },
}


_HOST_CRED_PREFIX = re.compile(r"^(ENV_HOST_|DATAENG_|INFRA_|AMU_|RLE_)", re.I)
_REAL_SECRET_VAL = re.compile(r"^(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})")


def _record_eval_fixture(source_id, key, value):
    """True when `key=value` is a public offline test fixture declared in the target's DeepSWE eval.sh
    (not a host credential and not a real API token pattern)."""
    if _HOST_CRED_PREFIX.search(key) or _REAL_SECRET_VAL.match(value or ""):
        return False
    if key.upper().startswith("SKIP_") and value.lower() in ("0", "1", "true", "false", "yes", "no"):
        return True
    rec_eval = ROOT / "targets" / source_id / "record" / "eval.sh"
    if not rec_eval.is_file():
        return False
    if value == "":
        return key in rec_eval.read_text(errors="replace")
    return value in rec_eval.read_text(errors="replace")


def sealed_environment(base_cfg, built, source_id):
    env = dict(item.split("=", 1) for item in base_cfg.get("config", {}).get("Env", []))
    env.update(built["env"])
    sid = source_id.lower()
    fixtures = OFFLINE_FIXTURE_ENV.get(sid, {}) or OFFLINE_FIXTURE_ENV.get(source_id, {})
    ev_all = read(ROOT/'maintenance/prebuilt-recovery-20261119/public-env-fixtures.json', {})
    evidence = ev_all.get(sid, {}) or ev_all.get(source_id, {})
    published_fixtures = evidence.get("fields", {})
    bad = [
        key for key, value in env.items()
        if BAD_ENV.search(key)
        and not public_image_env(key, value)
        and not _record_eval_fixture(source_id, key, value)
        and fixtures.get(key) != value
        and published_fixtures.get(key, {}).get("sha256") != hashlib.sha256(value.encode()).hexdigest()
    ]
    if bad:
        raise ValueError("Source image has sensitive environment names: " + ",".join(bad))
    return env


def digest(data):
    return 'sha256:'+hashlib.sha256(data).hexdigest()


def tree(path):
    rows=[]
    for p in sorted(path.rglob('*')):
        if p.is_symlink():
            raise ValueError('Task contains a symbolic link: '+str(p))
        if p.is_file():
            rows.append([str(p.relative_to(path)),digest(p.read_bytes()),p.stat().st_mode & 0o777])
    return digest(json.dumps(rows,separators=(',',':')).encode())




class Registry:
    def __init__(self, repo, push=False):
        self.repo=repo
        self.push=push
        self.client=httpx.Client(trust_env=False,timeout=180)
        self.base=f'https://{HOST}/v2/{repo}'
        self.refresh()

    def refresh(self):
        auths=read(Path(config()['registry_auth_file']))['auths']
        encoded=(auths.get(HOST) or auths.get(HOST.replace('-pub.','-vpc.')))['auth']
        user,password=base64.b64decode(encoded).decode().split(':',1)
        for attempt in range(4):
            try:
                r=self.client.get(
                    'https://ccr-auth.bj.baidubce.com/service/token',
                    params={'service':'ccr-29e67cht','scope':f'repository:{self.repo}:pull'+(',push' if self.push else '')},
                    auth=(user,password),headers={'Cookie':''},
                )
            except httpx.TransportError:
                if attempt==3:
                    raise
            else:
                if attempt==3 or r.status_code not in (408,429,500,502,503,504):
                    break
            time.sleep(2**attempt)
        r.raise_for_status()
        value=r.json();token=value.get('token') or value['access_token']
        self.headers={'Authorization':'Bearer '+token,'Cookie':''}
        self.refreshed_at=time.monotonic()

    def request(self,method,url,**kwargs):
        # Transport-unknown writes are left for the receipt and tag check.
        if time.monotonic()-self.refreshed_at>240:
            self.refresh()
        extra=kwargs.pop('headers',{})
        refreshed=False
        retryable=method in ('GET','HEAD')
        for attempt in range(4 if retryable else 1):
            try:
                response=self.client.request(method,url,headers={**extra,**self.headers},**kwargs)
                if response.status_code==401 and not refreshed:
                    self.refresh()
                    refreshed=True
                    response=self.client.request(method,url,headers={**extra,**self.headers},**kwargs)
            except httpx.TransportError:
                if not retryable or attempt==3:
                    raise
            else:
                if not retryable or attempt==3 or response.status_code not in (408,429,500,502,503,504):
                    return response
            time.sleep(2**attempt)

    def get_manifest(self, ref, missing=False):
        r=self.request('GET',self.base+'/manifests/'+ref,headers={**self.headers,'Accept':'application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json'})
        if missing and r.status_code==404:
            return None
        r.raise_for_status()
        value=r.json()
        if 'manifests' in value:
            platform=next(x for x in value['manifests'] if x.get('platform',{}).get('os')=='linux' and x.get('platform',{}).get('architecture')=='amd64')
            return self.get_manifest(platform['digest'])
        got=digest(r.content)
        assert not r.headers.get('Docker-Content-Digest') or r.headers['Docker-Content-Digest']==got
        if ref.startswith('sha256:'):assert ref==got
        return value,got

    def blob(self, ident):
        r=self.request('GET',self.base+'/blobs/'+ident,headers=self.headers,follow_redirects=True)
        r.raise_for_status();assert digest(r.content)==ident
        return r.json()

    def upload_blob(self, data):
        ident=digest(data)
        exists=self.request('HEAD',self.base+'/blobs/'+ident,headers=self.headers)
        if exists.status_code==200:return ident
        assert exists.status_code==404,exists.status_code
        r=self.request('POST',self.base+'/blobs/uploads/',headers=self.headers)
        r.raise_for_status()
        url=urljoin(self.base+'/',r.headers['Location'])
        assert urlparse(url).hostname==HOST
        sep='&' if '?' in url else '?'
        r=self.request('PUT',url+sep+'digest='+ident,headers={**self.headers,'Content-Type':'application/octet-stream'},content=data)
        r.raise_for_status();return ident

    def seal(self, raw_tag, tag, base_cfg, built, source_id):
        manifest,_=self.get_manifest(raw_tag)
        cfg=self.blob(manifest['config']['digest'])
        env=sealed_environment(base_cfg,built,source_id)
        original=copy.deepcopy(base_cfg.get('config') or {})
        original.update(Env=[k+'='+v for k,v in sorted(env.items())],WorkingDir=built['workdir'],Entrypoint=[],Cmd=['sleep','infinity'])
        for key in ['Hostname','Domainname','AttachStdin','AttachStdout','AttachStderr','OpenStdin','StdinOnce','Tty']:
            original.pop(key,None)
        original['Labels']={'org.opencontainers.image.description':'Frozen Harbor task environment','harbor.delivery.profile':PROFILE}
        cfg['config']=original
        cfg.pop('container_config',None);cfg.pop('container',None)
        cfg['history']=[{'created_by':'Harbor frozen Dockerfile replay'} for _ in cfg['rootfs']['diff_ids']]
        raw=json.dumps(cfg,separators=(',',':'),sort_keys=True).encode()
        config_digest=self.upload_blob(raw)
        manifest['config']={**manifest['config'],'digest':config_digest,'size':len(raw)}
        manifest.pop('annotations',None)
        raw_manifest=json.dumps(manifest,separators=(',',':'),sort_keys=True).encode()
        wanted=digest(raw_manifest)
        r=self.request('PUT',self.base+'/manifests/'+tag,headers={**self.headers,'Content-Type':manifest.get('mediaType','application/vnd.oci.image.manifest.v1+json')},content=raw_manifest)
        r.raise_for_status()
        _,got=self.get_manifest(tag);assert wanted==got
        sealed_cfg=self.blob(config_digest)
        assert sealed_cfg['config']['Env']==original['Env']
        return {'image':f'{HOST}/{self.repo}@{got}','tag':tag,'manifest_digest':got,'config_digest':config_digest,'environment_names':sorted(env)}


def base_config(ref):
    ref=ref.replace('-vpc.','-pub.',1)
    host,_,rest=ref.partition('/')
    assert host==HOST,host
    if '@' in rest:
        repo,version=rest.split('@',1)
        if ':' in repo.rsplit('/',1)[-1]:repo=repo.rsplit(':',1)[0]
    else:repo,version=rest.rsplit(':',1)
    registry=Registry(repo)
    manifest,_=registry.get_manifest(version)
    return registry.blob(manifest['config']['digest'])


def helper_archive(name,stage):
    """Freeze public build inputs on D1, whose GitHub proxy is reachable there.

    Helper-stage tools are not copied into Docker's main stage. Transfer exactly
    their source tree / checksum-pinned Python distribution, then replay every
    main-stage operation in CCE as before.
    """
    CACHE.mkdir(parents=True,exist_ok=True)
    env={k:v for k,v in os.environ.items() if k.lower() not in ('http_proxy','https_proxy','all_proxy')}
    env['GIT_CONFIG_GLOBAL']='/dev/null'
    env['GIT_TERMINAL_PROMPT']='0'
    if name=='swesweep-python':
        from .stages.env import PBS_URL,PBS_SHA
        path=CACHE/('python-'+PBS_SHA+'.tgz')
        with open(str(path)+'.lock','a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if not path.exists():
                tmp=path.with_name(path.name+'.'+str(os.getpid())+'.tmp')
                r=subprocess.run(['curl','-fsSL','--connect-timeout','20','--max-time','900','--retry','2','--retry-delay','2','-o',str(tmp),PBS_URL],env=env,capture_output=True,timeout=1000)
                if r.returncode:raise RuntimeError('Pinned Python bootstrap download failed (curl code '+str(r.returncode)+')')
                if hashlib.sha256(tmp.read_bytes()).hexdigest()!=PBS_SHA:raise ValueError('Python bootstrap checksum mismatch')
                tmp.replace(path)
            assert hashlib.sha256(path.read_bytes()).hexdigest()==PBS_SHA
        return path,'/opt/swesweep'
    if name!='swesweep-src':return None
    commands='\n'.join(arg for op,arg in stage['steps'] if op=='RUN')
    repo_match=re.search(r'https://github.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\.git',commands)
    sha_match=re.search(r'git fetch --quiet --depth 1 origin ([0-9a-f]{40})',commands) or re.search(r'git(?: -C /src)? checkout --quiet ([0-9a-f]{40})',commands)
    if not repo_match or not sha_match:raise ValueError('Unrecognized pinned source helper')
    repo,commit=repo_match.group(1),sha_match.group(1)
    key=hashlib.sha256((repo+'@'+commit).encode()).hexdigest()[:24]
    path=CACHE/('source-'+key+'.tgz')
    with open(str(path)+'.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not path.exists():
            scratch=Path('/opt/podman/users/sunyuxuan03/prebuilt-source-cache')/(key+'-'+str(os.getpid()))
            scratch.mkdir(parents=True,exist_ok=True)
            def git(*args,check=True,timeout=900):
                r=subprocess.run(['git','-C',str(scratch),*args],env=env,capture_output=True,timeout=timeout)
                if check and r.returncode:raise RuntimeError('Frozen Git source operation failed for '+repo+' (code '+str(r.returncode)+')')
                return r
            try:
                git('init','-q');git('remote','add','origin','https://github.com/'+repo+'.git')
                git('fetch','--quiet','--depth','1','origin',commit)
                git('checkout','--quiet','--detach','FETCH_HEAD')
                assert git('rev-parse','HEAD').stdout.decode().strip()==commit
                sub=git('submodule','update','--init','--recursive','--depth','1','--quiet',check=False)
                if sub.returncode:
                    sub=git('submodule','update','--init','--recursive','--quiet',check=False)
                    if sub.returncode and '|| true' not in commands:raise RuntimeError('Required source submodule could not be fetched for '+repo)
                tmp=path.with_name(path.name+'.'+str(os.getpid())+'.tmp')
                with tarfile.open(tmp,'w:gz') as archive:
                    def public(member):
                        return None if '.git' in Path(member.name).parts else member
                    archive.add(scratch,arcname='.',filter=public)
                tmp.replace(path)
                save(path.with_suffix('.json'),{'repo':repo,'commit':commit,'sha256':digest(path.read_bytes()),'submodule_initial_rc':sub.returncode,'at':time.time()})
            finally:shutil.rmtree(scratch,ignore_errors=True)
    return path,'/src'


class BuildSession(Session):
    def materialize_helper(self,name,stage):
        result=helper_archive(name,stage)
        if result is None:return False
        path,target=result
        self.put(path,'/tmp/__prebuilt-helper.tgz')
        expected=hashlib.sha256(path.read_bytes()).hexdigest()
        self.check('echo '+shlex.quote(expected+'  /tmp/__prebuilt-helper.tgz')+' | sha256sum -c - >/dev/null && mkdir -p '+shlex.quote(target)+' && tar -xzf /tmp/__prebuilt-helper.tgz -C '+shlex.quote(target)+' && rm -f /tmp/__prebuilt-helper.tgz',900)
        if name == "swesweep-src":
            # The D1 cache is owner-only. Docker's public Git checkout is
            # readable and traversable by the unprivileged build/test users.
            self.check(
                "find /src -type d -exec chmod go+rx {} + && "
                "find /src -type f -exec chmod go+rX {} +",
                900,
            )
        return True

    def __enter__(self):
        self.slots.acquire()
        self.env,infra=_environment()
        assert infra['rle_tool_type']!='swe-eval'
        proxy=infra['rle_proxy']
        cenv={k:proxy for k in ('HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy')}
        cenv['NO_PROXY']=cenv['no_proxy']='localhost,127.0.0.1,.baidu-int.com,.baidubce.com'
        save(self.ledger,{'state':'creating','purpose':self.purpose,'image':self.image,'at':time.time()})
        started=time.time()
        result=None
        for _att in range(8):
            try:
                result=self.env.create_image_session(image_path=self.image,cpu_cores=self.cpu,memory=self.memory,container_env=cenv,session_timeout=self.minutes,timeout=900)
                break
            except Exception as error:
                if _att < 7 and any(k in str(error) for k in ('NameResolutionError', 'Temporary failure in name resolution', 'gaierror')):
                    time.sleep(min(30, 3 * (_att + 1)))
                    continue
                save(self.ledger,{'state':'create_unknown','purpose':self.purpose,'error_type':type(error).__name__,'at':time.time()})
                self.slots.release();raise CCEUnknown('Prebuilt session creation outcome unknown') from error
        self.sid=result['session_id'];self.created=started
        m=re.search(r'/pods/(pod-[a-z0-9-]+)',result.get('pod_view_url') or '')
        if not m:
            self.__exit__();raise RuntimeError('CCE response has no owned pod identity')
        self.pod=m.group(1)
        save(self.ledger,{'state':'active','session_id':self.sid,'pod':self.pod,'purpose':self.purpose,'image':self.image,'pid':os.getpid(),'host':socket.gethostname(),'at':time.time()})
        return self


def snapshot(s, registry, tag, state_path, state):
    infra=read(Path(config()['cce_infrastructure']))
    service=infra['snapshot_service'].rstrip('/')
    existing=registry.get_manifest(tag,missing=True)
    if existing:return
    state=read(state_path,{})
    if state.get('submitted_at') and not state.get('receipt'):
        raise CCEUnknown('Snapshot submission outcome unknown; reconcile saved immutable tag before resubmission')
    with httpx.Client(trust_env=False,timeout=90) as client:
        if not state.get('receipt'):
            payload={'pod_name':s.pod,'image_repo':registry.repo,'image_tag':tag}
            state.update(submitted_at=time.time(),request=payload)
            save(state_path,state)
            # A 4xx is a definite refusal (nothing submitted). Its usual cause is the service's own K8s API read of the
            # pod failing (MaxRetryError / SSL EOF), so resubmit for the same live pod before giving up, as paper-v1
            # r85: rebuilding the whole image for each refusal exhausted the two-rebuild budget (2026-11-24: 5 tasks).
            for post_try in range(6):
                r=client.post(service+'/snapshot',json=payload)
                if not 400<=r.status_code<500:break
                state.setdefault('rejections',[]).append({'at':time.time(),'status':r.status_code,'body':r.text[-600:]});save(state_path,state)
                if post_try==5:
                    state.update(phase='PostRejected',rejected={'status':r.status_code,'body':r.text[:600],'at':time.time()});save(state_path,state)
                    raise RuntimeError(f'Snapshot request rejected ({r.status_code}): {r.text[:300]}')
                time.sleep(20*(post_try+1))
            r.raise_for_status();state['receipt']=r.json();save(state_path,state)
        receipt=state['receipt']
        assert receipt['pod_name']==s.pod
        url=urljoin(service,receipt['links']['status'])
        assert urlparse(url).netloc==urlparse(service).netloc
        deadline=time.monotonic()+7200
        while time.monotonic()<deadline:
            try:r=client.get(url)
            except (httpx.TransportError,httpx.TimeoutException):
                time.sleep(5);continue
            if r.status_code in (408,429,500,502,503,504):time.sleep(5);continue
            if r.status_code==404 and not registry.get_manifest(tag,missing=True):
                state.update(phase='StatusLost',lost_at=time.time());save(state_path,state)
                raise RuntimeError('Snapshot status no longer known to the service and no image was pushed')
            r.raise_for_status();phase=(r.json().get('status') or {}).get('phase')
            if phase!=state.get('phase'):
                state['phase']=phase;save(state_path,state)
            if phase=='AgentCompleted':
                assert registry.get_manifest(tag);return
            if phase=='AgentFailed':raise RuntimeError('Snapshot returned explicit AgentFailed receipt')
            time.sleep(5)
        raise CCEUnknown('Snapshot publication did not reach a terminal receipt')


def reconcile_snapshot(state_path, state):
    """Refresh a known snapshot with its existing status URL."""
    prior = state.get('receipt')
    if not prior or state.get('phase') in ('AgentFailed','AgentCompleted'):
        return state
    service = read(Path(config()['cce_infrastructure']))['snapshot_service'].rstrip('/')
    url = urljoin(service, prior['links']['status'])
    if urlparse(url).netloc != urlparse(service).netloc:
        raise ValueError('Snapshot status URL has a different host')
    try:
        with httpx.Client(trust_env=False, timeout=25) as client:
            response = client.get(url)
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPError:
        return state
    if body.get('snapshot_name') not in (None, prior.get('snapshot_name')):
        raise ValueError('Snapshot status has a different identity')
    phase = (body.get('status') or {}).get('phase')
    if phase and phase != state.get('phase'):
        state = {**state, 'phase':phase, 'reconciled_at':time.time()}
        save(state_path,state)
    return state


def snapshot_rebuild_allowed(snapshot_record):
    # build_image used to set snapshot_started before the first registry read.
    # A 401 at that read never submitted any snapshot. Its missing submission
    # ledger is proof that rebuilding is safe; a POST outcome-unknown ledger is
    # deliberately retained and never replayed.
    return not snapshot_record.get('submitted_at') or snapshot_record.get('phase') in ('AgentFailed','PostRejected','StatusLost')


def build_image(kind, task_dir, phase, image, repository, fingerprint, state_dir):
    state_path=state_dir/(phase+'.json')
    state=read(state_path,{})
    if state.get('status')=='image_ready':return state
    registry=Registry(repository,push=True)
    source_config=base_config(image)
    tag=re.sub('[^a-z0-9_.-]','-',task_dir.name.lower())[:85]+'-'+phase+'-'+fingerprint
    sealed_tag=tag+'-sealed'
    raw_tag=tag+'-snapshot'
    prior=registry.get_manifest(sealed_tag,missing=True)
    if prior and state.get('built'):
        state.update(status='image_ready',image=f'{HOST}/{repository}@{prior[1]}',tag=sealed_tag)
        save(state_path,state);return state
    if state.get('snapshot_started'):
        # A completed remote tag can be sealed without rebuilding. Unknown submissions stay blocked.
        if registry.get_manifest(raw_tag,missing=True) and state.get('built'):
            result=registry.seal(raw_tag,sealed_tag,source_config,state['built'],state_dir.parent.name)
            state.update(result,status='image_ready');save(state_path,state);return state
        snapshot_path=state_dir/(phase+'-snapshot.json')
        receipt=reconcile_snapshot(snapshot_path,read(snapshot_path,{}))
        if not snapshot_rebuild_allowed(receipt):
            raise CCEUnknown('Earlier snapshot remains unresolved; see '+str(state_path))
        attempts=int(state.get('snapshot_rebuild_attempts',0))
        if attempts>=4:raise RuntimeError('Snapshot build retry budget exhausted')
        history=state_dir/'reconciled-attempts';history.mkdir(exist_ok=True)
        save(history/(phase+'-'+str(time.time_ns())+'.json'),{'state':state,'snapshot':receipt,'decision':'rebuild: no POST submitted' if not receipt.get('submitted_at') else 'rebuild: '+str(receipt.get('phase'))})
        snapshot_path.unlink(missing_ok=True)
        state={'snapshot_rebuild_attempts':attempts+1}
        save(state_path,state)
    if kind=='multilang':
        from mtnative.dockerfile import execute
    else:
        from .dockerfile_run import execute
    context=task_dir/('environment' if phase=='agent' else 'tests')
    dockerfile=context/'Dockerfile'
    cpu=int(config().get('task_cpu',4));memory=int(config().get('task_memory_gib',16))
    with BuildSession('prebuilt-'+phase,image,cpu,memory,minutes=600,slot_pool='prebuilt-validate') as s:
        if state_dir.parent.name=='rocm__hrx-system':
            recovery=ROOT/'maintenance/prebuilt-recovery-20261119'
            manifest=read(recovery/'rocm-locked-input.json')
            asset=recovery/'rocm-locked-linux-headers.tgz'
            checksum=manifest['asset_sha256']
            assert digest(asset.read_bytes())=='sha256:'+checksum
            remote='/tmp/prebuilt-rocm-locked-linux-headers.tgz'
            s.put(asset,remote)
            s.check('echo '+shlex.quote(checksum+'  '+remote)+' | sha256sum -c -',120)
            text=dockerfile.read_text()
            marker='CMAKE_BUILD_PARALLEL_LEVEL=4 cmake -S . -B build/cmake -GNinja'
            assert text.count(marker)==1, 'Unexpected frozen ROCm configure command'
            dockerfile=state_dir/(phase+'-locked-downloads.Dockerfile')
            dockerfile.write_text(text.replace(marker,'tar -xzf '+remote+' && '+marker))
            state['dependency_provenance']=manifest
        built=execute(s,dockerfile,context,step_timeout=14400)
        if state_dir.parent.name=='rocm__hrx-system':
            s.check('rm -f /tmp/prebuilt-rocm-locked-linux-headers.tgz',60)
        state.update(built={'env':built['env'],'workdir':built['workdir']},build_log=built['log'],base_image=image)
        wd=tomllib.loads((task_dir/'task.toml').read_text())['metadata']['container_repo']
        state['repository_tree']=s.check(f'cd {shlex.quote(wd)} && (if [ {shlex.quote(wd)} = /run ]; then rm -rf /run/secrets/kubernetes.io 2>/dev/null || true; fi) && git diff --quiet baseline && git ls-files -s | sha256sum',180).split()[0]
        if phase=='agent':
            s.check('test ! -e /tests/swesweep_eval.json && test ! -d /tests/oracle',60)
        s.check('rm -f /tmp/__df_step.log /tmp/__ctx.tgz /tmp/__tests.tgz /tmp/__grade.log /tmp/__pp_job_* /tmp/pbs.tgz /tmp/pbs-cached.tgz /tmp/__pbs.tgz /tmp/__prebuilt-helper.tgz /tmp/mt/pbs.tgz; rm -rf /tmp/swesweep-helper-home /logs/artifacts /logs/verifier /var/lib/apt/lists/* /var/cache/apt/archives/*.deb /root/.cache/pip /root/.cache/uv /root/.npm /root/.local/share/pnpm/store /root/.composer/cache',180)
        sealed_environment(source_config,state['built'],state_dir.parent.name)
        if not registry.get_manifest(raw_tag,missing=True):
            state['snapshot_started']=True;save(state_path,state)
            snapshot(s,registry,raw_tag,state_dir/(phase+'-snapshot.json'),{})
        else:
            state['snapshot_started']=True;save(state_path,state)
        result=registry.seal(raw_tag,sealed_tag,source_config,state['built'],state_dir.parent.name)
        state.update(result,status='image_ready',at=time.time());save(state_path,state)
    return state


# Exact public runtime settings from these frozen task recipes. CCE may
# supply NODE_OPTIONS itself, so grade with the same setting Harbor receives.
NODE_OPTIONS_BY_SOURCE = {
    'cloudscape-design__components': '--experimental-vm-modules',
    'danny-avila__librechat': '--max-old-space-size=6144',
    'ec0lint__ec0lint': '--require=/opt/ec0lint-compat/no-require-stack.js',
    'honojs__hono': '--require=/opt/swesweep-no-color.cjs',
    'jhasourav07__commitpulse': '--require /opt/commitpulse-offline-fetch.cjs',
    'lvce-editor__lvce-editor': '--experimental-vm-modules --unhandled-rejections=warn --max-old-space-size=4096',
    'metamask__core': '--experimental-vm-modules',
    'medplum__medplum': '--max-old-space-size=8192',
    'serverless__serverless': '--require=/opt/swesweep-js/preload-sinon.js --require=/opt/swesweep-js/preload-tty.js',
    'stenciljs__core': '--experimental-vm-modules',
    'yeachan-heo__oh-my-codex': '--require /usr/local/lib/omx-node-mkdir-proc-shim.cjs',
    'mui__material-ui': '--require /usr/local/lib/mui-node-compat.js',
    'nestjs__nest': '--require /opt/nest-test/hooks/chai-as-promised-init.cjs',
    'nikolai-vysotskyi__trace-mcp': '--import=/opt/trace-mcp-test/vitest-argv-patch.mjs --import=/opt/trace-mcp-test/dns-patch.mjs',
    'stylelint__stylelint': '--experimental-vm-modules --max-old-space-size=4096',
    'tanstack__ai': '--max-old-space-size=8192',
    'typescript-eslint__typescript-eslint': '--experimental-vm-modules',
    'webex__webex-js-sdk': '--unhandled-rejections=warn --require /usr/local/share/swesweep/jest-preload.js',
    'databricks__cli': '',
    'electron-userland__electron-builder': '',
    'ekkolearnai__hermes-studio': '',
    'firebase__firebase-tools': '--max-old-space-size=8192 --require=/opt/swesweep-test/offline-net.js',
    'gfargo__coco': '--experimental-vm-modules --require /root/nocolor.cjs',
    'jaal-yantra-textiles__v2': '--experimental-vm-modules --max-old-space-size=8192',
    'jestjs__jest': '--require /opt/jest-preload.js',
    'lucassantana-dev__lucky': '--max-old-space-size=4096',
    'mnfst__manifest': '--require=/opt/swesweep-manifest/node-test-env.cjs',
}


def required_verifier_env(source_id, verifier):
    if source_id in ('stacklok__toolhive', 'mindroom-ai__mindroom'):
        settings={key:verifier['built']['env'].get(key) for key in ('KUBERNETES_SERVICE_HOST','KUBERNETES_SERVICE_PORT')}
        if settings!={'KUBERNETES_SERVICE_HOST':'','KUBERNETES_SERVICE_PORT':''}:
            raise ValueError('Expected the frozen offline non-cluster settings')
        return settings
    if source_id=='jwbron__egg':
        if verifier['built']['env'].get('KUBERNETES_SERVICE_HOST')!='':
            raise ValueError('Expected the frozen offline KUBERNETES_SERVICE_HOST setting')
        return {'KUBERNETES_SERVICE_HOST':''}
    expected=NODE_OPTIONS_BY_SOURCE.get(source_id)
    if expected is None:
        built_env = (verifier.get('built') or {}).get('env', {})
        if not source_id.startswith('q-'):
            return {}
        # CCE injects its own NODE_OPTIONS and JVM option variables into every container, overriding the
        # image's frozen values (2026-11-22: Decathlon/ara lost its lombok --add-opens MAVEN_OPTS and failed
        # all 774 visible tests in the fresh check). Grade with the task's own values, as Harbor does.
        return {k: built_env[k] for k in ('NODE_OPTIONS', 'MAVEN_OPTS', '_JAVA_OPTIONS', 'JAVA_TOOL_OPTIONS', 'GRADLE_OPTS') if k in built_env}
    if verifier['built']['env'].get('NODE_OPTIONS')!=expected:
        raise ValueError('Frozen Node verifier option changed')
    return {'NODE_OPTIONS':expected}


FRESH_ORACLE_RERUNS = 2
FRESH_SENTINEL_MAX = 3


def sentinel_only_flake(reward):
    r = reward or {}
    if r.get('reward') == 1.0:
        return False
    n = r.get('n_subtasks') or 0
    return (n > 0 and r.get('n_resolved') == n and 0 < (r.get('n_regressions') or 0) <= FRESH_SENTINEL_MAX
            and r.get('agent_patch_applied') == 1.0 and r.get('agent_build_ok') == 1.0)


def fresh_check(task_dir, phase, published, kind, state_dir):
    out=state_dir/(phase+'-fresh-check.json')
    done=read(out,{})
    runtime_env=required_verifier_env(state_dir.parent.name,published) if phase=='verifier' else {}
    if done.get('status')=='verified' and done.get('image')==published['image'] and done.get('runtime_env',{})==runtime_env:return done
    meta=tomllib.loads((task_dir/'task.toml').read_text())
    wd=meta['metadata']['container_repo']
    image=published['image'].replace('-pub.','-vpc.',1)
    result={'image':published['image'],'phase':phase,'started_at':time.time(),'runtime_env':runtime_env}
    with Session('prebuilt-check-'+phase,image,int(config().get('task_cpu',4)),int(config().get('task_memory_gib',16)),minutes=600,slot_pool='prebuilt-validate') as s:
        # A registry round-trip changes index stat metadata. Refresh it before
        # the clean-tree check so mtime-only changes are not treated as edits.
        got=s.check(f'cd {shlex.quote(wd)} && (if [ {shlex.quote(wd)} = /run ]; then rm -rf /run/secrets/kubernetes.io 2>/dev/null || true; fi) && git update-index -q --refresh && git diff --quiet baseline && git ls-files -s | sha256sum',180).split()[0]
        assert got==published['repository_tree'],'Fresh image repository differs from build'
        result['repository_tree']=got
        if phase=='agent':
            s.check('test ! -e /tests/swesweep_eval.json && test ! -d /tests/oracle',60)
            result['private_tests_absent']=True
        else:
            s.check('mkdir -p /logs/artifacts /logs/verifier',60)
            s.put(task_dir/'solution/solve.sh','/tmp/prebuilt-solve.sh')
            collect=meta['verifier']['collect'][0]['command']
            s.check(f'cd {shlex.quote(wd)} && bash /tmp/prebuilt-solve.sh && git reset -q && git add -f .swesweep_oracle && git diff --cached --binary baseline > /logs/artifacts/model.patch',1800)
            timeout=int(meta['verifier'].get('timeout_sec',12000))+600
            for test in ('oracle','empty'):
                if test=='empty':s.check(': > /logs/artifacts/model.patch',60)
                offline='unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy; ' if kind=='swe-sweep' else ''
                exports=''.join(f'export {key}={shlex.quote(value)}; ' for key,value in runtime_env.items())
                # As paper-v1 r86: one flaky pristine-tree test made a validated task fail its fresh-image
                # check for good. Rerun the oracle grade (at most twice) when every subtask resolved and only
                # 1-3 sentinel tests failed.
                for attempt in range(FRESH_ORACLE_RERUNS+1 if test=='oracle' else 1):
                    s.check('rm -rf /logs/verifier && mkdir -p /logs/verifier',60)
                    r=s.run(f'cd / && {offline}{exports}bash /tests/test.sh > /tmp/prebuilt-grade.log 2>&1; rc=$?; tail -c 2000 /tmp/prebuilt-grade.log; exit $rc',timeout)
                    reward=s.get_json('/logs/verifier/reward.json')
                    result[test]={'rc':r['rc'],'reward':reward,'seconds':r.get('seconds'),'log_tail':(r['stdout']+r['stderr'])[-2000:],'attempt':attempt+1}
                    save(out,result)
                    if test!='oracle' or not sentinel_only_flake(reward):break
            assert result['oracle']['reward'].get('reward')==1.0,result['oracle']
            assert result['empty']['reward'].get('reward') is not None and result['empty']['reward']['reward']<1.0,result['empty']
            assert not any(result[k]['reward'].get('grader_failed') for k in ('oracle','empty'))
    result.update(status='verified',finished_at=time.time());save(out,result);return result


def export_task(info,pkg,spec=None):
    folder=Path(info['task_dir'])
    verified=check_task(folder,agent_image=info['agent_image'],verifier_image=info['verifier_image'])
    data=io.BytesIO()
    with tarfile.open(fileobj=data,mode='w:gz') as archive:
        for p in sorted(folder.rglob('*')):
            if p.is_file():
                member=archive.gettarinfo(str(p),arcname=info['task_name']+'/'+str(p.relative_to(folder)))
                member.mtime=0;member.uid=member.gid=0;member.uname=member.gname=''
                with p.open('rb') as stream:archive.addfile(member,stream)
    raw=data.getvalue();ident=hashlib.sha256(raw).hexdigest()
    path=ROOT/'exports'/(info['source_id']+'-scored-'+ident[:16]+'.tar.gz')
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+str(os.getpid())+'.tmp');tmp.write_bytes(raw);tmp.replace(path)
    value={'status':'exported','path':str(path),'sha256':ident,'bytes':len(raw),'task':info['task_name'],'n_subtasks':verified['n_subtasks'],
           'delivery_profile':PROFILE,'agent_image':info['agent_image'],'verifier_image':info['verifier_image'],
           'oracle_reward':1.0,'empty_reward':info['empty_reward'],'at':time.time()}
    if spec:value.update({k:spec[k] for k in ('language','seed','repo') if k in spec})
    return value


def migrate_verified(source_id,kind):
    """Reuse byte-identical grading assets and successful fresh-image evidence.

    No model, build, or grading run is repeated when execution dependencies and
    image digests match the original successful run. Bind those receipts to the
    corrected complete task, rather than certifying the old no-op export.
    """
    return _convert(source_id,kind)


def _convert(source_id, kind):
    record_dir=ROOT/('targets' if kind=='multilang' else 'repos')/source_id
    top=record_dir/'image-delivery.json'
    with open(record_dir/'image-delivery.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        prior=read(top,{})
        pkg=read(record_dir/'package.json')
        if prior.get('status')=='published' and prior.get('schema')==PROFILE:
            frozen_source=Path(pkg.get('dockerfile_task_dir') or prior['source_task_dir'])
            if tree(frozen_source)!=prior['source_sha256']:
                raise ValueError('Frozen source task changed since scored delivery; revalidate under a new task revision')
            proof=check_task(Path(prior['task_dir']),agent_image=prior['agent_image'],verifier_image=prior['verifier_image'])
            if proof['task_sha256']!=prior['task_sha256']:raise ValueError('Delivered task changed since publication')
            if kind=='multilang':
                existing=read(record_dir/'export.json',{})
                if existing.get('delivery_profile')!=PROFILE or existing.get('n_subtasks')!=proof['n_subtasks']:
                    save(record_dir/'export.json',export_task(prior,pkg,read(record_dir/'env.json')))
            return prior
        val=read(record_dir/'validate.json',{})
        assert val.get('status')=='validated',source_id
        source=Path(pkg.get('dockerfile_task_dir') or pkg['task_dir'])
        source_sha=tree(source)
        fingerprint=source_sha.split(':')[1][:20]
        rebuild_modes = kind == 'swe-sweep' and not os.environ.get('PAPERPIPE_RECOVERY_LEGACY_STATE')
        if rebuild_modes:
            fingerprint=digest((source_sha+'|git-source-modes-v1').encode()).split(':')[1][:20]
        state_dir=ROOT/'resources/prebuilt'/source_id/fingerprint
        state_dir.mkdir(parents=True,exist_ok=True)
        if source_id=='rocm__hrx-system':
            locked=read(ROOT/'maintenance/prebuilt-recovery-20261119/rocm-locked-input.json')
            fingerprint=digest((source_sha+'|git-source-modes-v1|'+locked['asset_sha256']).encode()).split(':')[1][:20]
        if kind=='multilang':
            image=pkg['image']
            repository=config().get('prebuilt_repository','swe-agent-dev/swe-seed-mechanism-transfer-20261115-multilang-r1')
        else:
            from . import dockerfile_run,images
            base=dockerfile_run.base_image(source/'environment/Dockerfile')
            name,_,ident=base.partition('@')
            match=next(v for v in images.available().values() if v.get('docker_ref','').split(':')[0]==name.split(':')[0] and v.get('docker_digest')==ident)
            image=match['ccr_ref']
            repository=config().get('prebuilt_repository','swe-agent-dev/swe-sweep-paper-base')
        progress={'schema':PROFILE,'status':'publishing','source_id':source_id,'kind':kind,'source_task_dir':str(source),'source_sha256':source_sha,'state_dir':str(state_dir),'pid':os.getpid(),'host':socket.gethostname(),'started_at':time.time()}
        if rebuild_modes:
            progress['build_revision']='git-source-modes-v1'
        save(top,progress)
        published={}
        for phase in ('agent','verifier'):
            published[phase]=build_image(kind,source,phase,image,repository,fingerprint,state_dir)
            save(top,{**progress,'images':published})
            fresh_check(source,phase,published[phase],kind,state_dir)
        assert tree(source)==source_sha,'Source task changed during conversion'
        dest=ROOT/'harbor-tasks'/source.name/(fingerprint+'-scored-v2')
        staging=dest.with_name(dest.name+'.staging-'+str(os.getpid()))
        if staging.exists():shutil.rmtree(staging)
        staging.parent.mkdir(parents=True,exist_ok=True)
        shutil.copytree(source,staging)
        meta=tomllib.loads((staging/'task.toml').read_text())
        meta['version']='1.0'
        meta['name']=source.name
        env=meta['environment']
        env.update(docker_image=published['agent']['image'],entrypoint=[],cmd=['sleep','infinity'])
        verifier_env=copy.deepcopy(env)
        verifier_env['docker_image']=published['verifier']['image']
        meta['verifier']['environment_mode']='separate'
        meta['verifier']['environment']=verifier_env
        runtime_env=required_verifier_env(source_id,published['verifier'])
        if runtime_env:
            meta['verifier']['env']={**meta['verifier'].get('env',{}),**runtime_env}
        meta.setdefault('metadata',{})['delivery_profile']=PROFILE
        meta['metadata']['delivery_task_name']=source.name
        bundle=read(source/'tests/swesweep_eval.json')
        n_subtasks=len(bundle['subtasks'])
        if pkg.get('n_subtasks')!=n_subtasks:raise ValueError('Package subtask count differs from bundle')
        meta['metadata']['n_subtasks']=n_subtasks
        meta['metadata']['repo']=pkg.get('repo') or meta['metadata'].get('target_repo') or bundle.get('repository') or source_id.replace('__','/',1)
        (staging/'task.toml').write_text(toml.dumps(meta))
        # Build recipes stay in the immutable source task; scored delivery
        # keeps all runtime grading assets and the separate verifier image.
        shutil.rmtree(staging/'environment')
        (staging/'environment').mkdir()
        (staging/'tests/Dockerfile').unlink()
        if (staging/'build-recipes').exists():shutil.rmtree(staging/'build-recipes')
        verifier_proof=read(state_dir/'verifier-fresh-check.json')
        check_rewards(verifier_proof,n_subtasks)
        info={**progress,'status':'published','task_dir':str(dest),'task_name':source.name,'n_subtasks':n_subtasks,
              'agent_image':published['agent']['image'],'verifier_image':published['verifier']['image'],
              'oracle_reward':1.0,'empty_reward':verifier_proof['empty']['reward']['reward'],'published_at':time.time()}
        if dest.exists():shutil.rmtree(staging)
        else:staging.rename(dest)
        structural=check_task(dest,source,published['agent']['image'],published['verifier']['image'])
        info['task_sha256']=structural['task_sha256']
        info['grading_evidence']={'source_task_sha256':source_sha,'source_tests_unchanged':True,
                                  'agent_proof':str(state_dir/'agent-fresh-check.json'),'verifier_proof':str(state_dir/'verifier-fresh-check.json'),
                                  'grader_sha256':structural['grader_sha256'],'n_subtasks':n_subtasks,'receipt_reuse':'same image digests and byte-identical runtime grader assets'}
        save(state_dir/'delivery-scored-v2.json',info)
        backups=record_dir/'delivery-history';backups.mkdir(exist_ok=True)
        if prior:save(backups/('prior-'+str(time.time_ns())+'.json'),prior)
        save(record_dir/'package-before-scored-v2.json',pkg)
        updated={k:v for k,v in pkg.items() if k not in ('native_task_dir',)}
        updated.update(dockerfile_task_dir=str(source),task_dir=str(dest),delivery_profile=PROFILE,agent_image=info['agent_image'],verifier_image=info['verifier_image'],image_delivery_receipt=str(top))
        if kind=='multilang':
            spec=read(record_dir/'env.json')
            archive=export_task(info,updated,spec)
            save(record_dir/'export.json',archive)
        save(record_dir/'package.json',updated)
        save(top,info)
        return info


def convert(source_id,kind):
    folder=ROOT/('targets' if kind=='multilang' else 'repos')/source_id
    try:
        value=_convert(source_id,kind)
        (folder/'image-delivery-error.json').unlink(missing_ok=True)
        return value
    except Exception as error:
        save(folder/'image-delivery-error.json',{'status':'blocked_unknown' if isinstance(error,CCEUnknown) else 'publish_failed','error_type':type(error).__name__,'error':str(error)[-1200:],'at':time.time()})
        raise
