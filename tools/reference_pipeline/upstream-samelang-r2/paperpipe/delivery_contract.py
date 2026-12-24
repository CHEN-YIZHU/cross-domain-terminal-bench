"""Checks for a scored Harbor task; importable without pipeline dependencies."""
import hashlib
import json
from pathlib import Path
import tomllib

PROFILE='harbor-scored-prebuilt-v2'

def tree(path):
    rows=[]
    for p in sorted(Path(path).rglob('*')):
        if p.is_symlink():raise ValueError('Symlink in delivered task: '+str(p))
        if p.is_file():rows.append([str(p.relative_to(path)),'sha256:'+hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mode & 0o777])
    return 'sha256:'+hashlib.sha256(json.dumps(rows,separators=(',',':')).encode()).hexdigest()

def check_task(folder, source=None, agent_image=None, verifier_image=None):
    folder=Path(folder)
    cfg=tomllib.loads((folder/'task.toml').read_text())
    if cfg.get('metadata',{}).get('delivery_profile')!=PROFILE:raise ValueError('Wrong scored-delivery profile')
    if cfg.get('name')!=cfg['metadata'].get('delivery_task_name'):raise ValueError('Task identity mismatch')
    if cfg['metadata']['delivery_task_name'] not in (folder.name,folder.parent.name):raise ValueError('Directory must retain the original task identity')
    agent=cfg.get('environment',{}).get('docker_image','')
    verify=cfg.get('verifier',{}).get('environment',{}).get('docker_image','')
    if '@sha256:' not in agent or '@sha256:' not in verify:raise ValueError('Both environments must pin a prebuilt image digest')
    if agent_image and agent!=agent_image:raise ValueError('Agent image differs from publication receipt')
    if verifier_image and verify!=verifier_image:raise ValueError('Verifier image differs from publication receipt')
    if cfg['verifier'].get('environment_mode')!='separate':raise ValueError('Separate verifier is required')
    if not cfg['verifier'].get('collect') or not cfg.get('artifacts'):raise ValueError('Agent patch collection is missing')
    for path in ['instruction.md','solution/solve.sh','tests/test.sh','tests/swesweep_eval.json','tests/shared/swesweep_grade.py']:
        if not (folder/path).is_file():raise ValueError('Required task asset missing: '+path)
    script=(folder/'tests/test.sh').read_text()
    if 'swesweep_grade.py' not in script:raise ValueError('Verifier entry point does not invoke the real grader')
    if (folder/'environment/Dockerfile').exists() or (folder/'tests/Dockerfile').exists():raise ValueError('Runtime task still requires a Dockerfile build')
    bundle=json.loads((folder/'tests/swesweep_eval.json').read_text())
    n=len(bundle.get('subtasks',[]))
    if not n or cfg['metadata'].get('n_subtasks')!=n:raise ValueError('Subtask count differs from grading bundle')
    if source is not None:
        source=Path(source)
        if (folder/'instruction.md').read_bytes()!=(source/'instruction.md').read_bytes():raise ValueError('Instruction changed in conversion')
        if (folder/'solution/solve.sh').read_bytes()!=(source/'solution/solve.sh').read_bytes():raise ValueError('Reference solution changed')
        for original in (source/'tests').rglob('*'):
            if original.is_file() and original.relative_to(source/'tests').as_posix()!='Dockerfile':
                rel=original.relative_to(source)
                if not (folder/rel).is_file() or (folder/rel).read_bytes()!=original.read_bytes():raise ValueError('Grading asset changed: '+str(rel))
    return {'profile':PROFILE,'task_name':cfg['metadata']['delivery_task_name'],'n_subtasks':n,'agent_image':agent,'verifier_image':verify,'task_sha256':tree(folder),'grader_sha256':hashlib.sha256((folder/'tests/shared/swesweep_grade.py').read_bytes()).hexdigest()}

def check_rewards(proof,n):
    if proof.get('status')!='verified':raise ValueError('Image runtime verification incomplete')
    for kind in ['oracle','empty']:
        result=proof.get(kind) or {};reward=result.get('reward') or {}
        if result.get('rc')!=0 or reward.get('grader_failed') or reward.get('n_subtasks')!=n:raise ValueError('Invalid grader execution or subtask count')
        if kind=='oracle' and (reward.get('reward')!=1.0 or reward.get('n_resolved')!=n):raise ValueError('Oracle did not solve every subtask')
        if kind=='empty' and (reward.get('reward') is None or reward['reward']>=1.0):raise ValueError('Empty patch unexpectedly full score')
    return True
