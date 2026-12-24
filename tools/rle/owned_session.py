"""A small owned-session CLI using the installed company Harbor RLE backend.

Authentication stays in a user-owned file outside the task repository. Creation
and commands are not replayed after an uncertain transport response. This CLI
never enumerates or destroys sessions other than the one in its own receipt.
"""
import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import time
import uuid

from harbor.environments.rle import RLEEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths


class OnceRLE(RLEEnvironment):
    async def _post(self, path, *args, **kwargs):
        kwargs['retry'] = 1
        return await super()._post(path, *args, **kwargs)

    async def _session_init(self, payload):
        fn = getattr(RLEEnvironment._session_init, '__wrapped__', RLEEnvironment._session_init)
        return await fn(self, payload)

    async def _exec_run(self, *args, **kwargs):
        fn = getattr(RLEEnvironment._exec_run, '__wrapped__', RLEEnvironment._exec_run)
        return await fn(self, *args, **kwargs)

    async def exec(self, *args, **kwargs):
        fn = getattr(RLEEnvironment.exec, '__wrapped__', RLEEnvironment.exec)
        return await fn(self, *args, **kwargs)

    async def _download_file_once(self, *args, **kwargs):
        fn = getattr(RLEEnvironment._download_file_once, '__wrapped__', RLEEnvironment._download_file_once)
        return await fn(self, *args, **kwargs)

    async def _upload_file_once(self, *args, **kwargs):
        fn = getattr(RLEEnvironment._upload_file_once, '__wrapped__', RLEEnvironment._upload_file_once)
        return await fn(self, *args, **kwargs)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with temporary.open('w') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(value, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


async def run(args):
    credential_path = Path(args.credentials)
    if credential_path.is_symlink() or credential_path.stat().st_mode & 0o077:
        raise ValueError('credentials must be a private regular file')
    credentials = json.loads(credential_path.read_text())
    state_path = Path(args.state)
    if args.action == 'start':
        if state_path.exists():
            raise ValueError('refusing to overwrite an owned session receipt')
        if not (0 < args.cpu_request <= args.cpu_limit <= 8 * args.cpu_request):
            raise ValueError("require positive CPU request <= limit <= 8 * request")
        if not (0 < args.memory_request_mb <= args.memory_limit_mb <= 8 * args.memory_request_mb):
            raise ValueError("require positive memory request <= limit <= 8 * request")
        state = {'scope':'takehome-v3-' + uuid.uuid4().hex,
                 'session_id':None, 'image':args.image,
                 'tool_type':args.tool_type or credentials['RLE_TOOL_TYPE'],
                 'business_id':args.business_id or credentials['RLE_API_KEY'].partition(':')[0],
                 'network_mode':args.network, 'created_at':time.time(),
                 'cpu_request':args.cpu_request, 'memory_request_mb':args.memory_request_mb,
                 'cpu_limit':args.cpu_limit, 'memory_limit_mb':args.memory_limit_mb,
                 'minutes':args.minutes, 'events':[], 'stopped':False}
        state_path.parent.mkdir(parents=True, exist_ok=True)
        with state_path.open('x') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(state, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
    else:
        state = json.loads(state_path.read_text())
    if not state['scope'].startswith('takehome-v3-') or state['stopped']:
        raise ValueError('not an active session owned by this driver')
    if state.get('business_id') and credentials['RLE_API_KEY'].partition(':')[0] != state['business_id']:
        raise ValueError('RLE credential business does not match requested scope')
    logger = logging.getLogger('takehome-v3-private-rle')
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    trial = state_path.parent / (state['scope'] + '-trial')
    trial.mkdir(exist_ok=True)
    environment = OnceRLE(
        environment_dir=trial, environment_name='takehome-v3-authoring',
        session_id=state['scope'], trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image=state['image'],
            cpus=state.get('cpu_request', 1), memory_mb=state.get('memory_request_mb', 4096),
            cpus_limit=state.get('cpu_limit', 2), memory_mb_limit=state.get('memory_limit_mb', 8192),
            network_mode=state['network_mode']),
        task_set='takehome-v3-isolated', logger=logger,
        rle_auth_token=credentials['RLE_API_KEY'],
        tool_type=state.get('tool_type',credentials['RLE_TOOL_TYPE']), source=credentials['owner'],
        user_name=credentials['owner'], job_id=state['scope'],
        agent_name='authoring-control', agent_version='v3', model_name='',
        rle_host='https://rlenv.baidu-int.com', no_mount_agent=True,
        use_create_resource=False,
    )
    environment.session_init_timeout_sec = 360
    environment.session_timeout_minutes = state['minutes']
    environment._rle_session_id = state['session_id']
    event = {'action':args.action, 'started_at':time.time(), 'event_id':uuid.uuid4().hex}
    journal = state_path.parent / (state_path.stem+'-events')
    event_path = journal / (event['event_id']+'.json')
    save(event_path, event)
    try:
        if args.action == 'start':
            payload = environment._build_session_init_payload()
            payload['allow_internet_access'] = state['network_mode'] == 'public'
            state['resources'] = payload['container_resources']
            response = await environment._session_init(payload)
            state['session_id'] = response['session_id']
            event['success'] = True
            print(json.dumps({'started':True, 'scope':state['scope'], 'session_id':state['session_id']}))
        elif args.action == 'exec':
            result = await environment.exec(Path(args.file).read_text(), timeout_sec=args.timeout)
            value = result.model_dump()
            save(Path(args.output), value)
            event.update(success=True, command_return_code=result.return_code)
            print(json.dumps({'command_return_code':result.return_code, 'output':args.output}))
        elif args.action == 'download':
            if Path(args.output).exists():
                raise ValueError('refusing to overwrite a downloaded artifact')
            if not await environment.download_file(args.file, args.output):
                raise RuntimeError('artifact download failed')
            event.update(success=True, bytes=Path(args.output).stat().st_size)
            print(json.dumps({'downloaded':args.output,'bytes':event['bytes']}))
        elif args.action == 'upload':
            if not await environment.upload_file(args.file, args.output):
                raise RuntimeError('artifact upload failed')
            event.update(success=True, bytes=Path(args.file).stat().st_size)
            print(json.dumps({'uploaded':args.output,'bytes':event['bytes']}))
        elif args.action == 'stop':
            response = await environment._post('/tool_server/session_destroy', timeout_sec=120, json={})
            event['success'] = response.get('code') == 0
            state['stopped'] = event['success']
            if not state['stopped']:
                raise RuntimeError('cleanup was not confirmed')
            print(json.dumps({'stop_confirmed':True, 'scope':state['scope']}))
    except Exception as error:
        event.update(success=False, error_type=type(error).__name__)
        import traceback
        event['error_frames'] = [{'file':Path(f.filename).name,'line':f.lineno,'function':f.name}
                                 for f in traceback.extract_tb(error.__traceback__)]
        if isinstance(error, FileNotFoundError) and isinstance(error.filename,str) and not error.filename.startswith('http'):
            event['missing_file_basename'] = Path(error.filename).name
        print(json.dumps({'action':args.action, 'error_type':type(error).__name__}))
        raise
    finally:
        event['finished_at'] = time.time()
        save(event_path, event)
        if args.action in ('start','stop'):
            save(state_path, state)
        await environment.rle_client.aclose()


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['start','exec','upload','download','stop'])
    p.add_argument('--credentials', required=True)
    p.add_argument('--state', required=True)
    p.add_argument('--image')
    p.add_argument('--tool-type')
    p.add_argument('--business-id')
    p.add_argument('--network', choices=['public','no-network'], default='public')
    p.add_argument('--minutes', type=int, default=60)
    p.add_argument('--cpu-request', type=float, default=1)
    p.add_argument('--memory-request-mb', type=int, default=4096)
    p.add_argument('--cpu-limit', type=float, default=4)
    p.add_argument('--memory-limit-mb', type=int, default=16384)
    p.add_argument('--file')
    p.add_argument('--output')
    p.add_argument('--timeout', type=int, default=120)
    a = p.parse_args()
    try:
        asyncio.run(run(a))
    except Exception as e:
        print(json.dumps({'failed':type(e).__name__}))
        raise SystemExit(2)
