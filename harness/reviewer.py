"""Connect a reviewer's model service to the validated offline task environments."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.current import TASKS, fingerprint, parse_trial


def validated_gate(path, tasks, backend=None, full_audit=False):
    if path is None:
        candidates = sorted((ROOT / 'runs').glob('current-*/summary.json'), reverse=True)
        path = next((p for p in candidates if json.loads(p.read_text()).get('complete')), None)
    if path is None:
        raise ValueError('Run ./run.sh first, or provide --controls with a completed control summary.')
    gate = json.loads(path.read_text())
    if not gate.get('complete') or any(gate.get('task_files', {}).get(t) != fingerprint(t) for t in tasks):
        raise ValueError('The completed control gate must match the selected task files.')
    if backend is not None and gate.get('backend') != backend:
        raise ValueError('Run controls with the selected execution backend.')
    if full_audit:
        names = {j.get('name') for j in gate.get('jobs', []) if j.get('task') == TASKS[1]}
        if TASKS[1] in tasks and not {'wrong-orbit','duplicate','ignore-windows','ignore-timezero','forge-only','equivalent-copy','equivalent-fit'} <= names:
            raise ValueError('Run the full audit for the selected science task.')
    if not gate.get('runtime_files') or any(
        not (ROOT / name).is_file() or hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest
        for name, digest in gate['runtime_files'].items()
    ):
        raise ValueError('The runtime differs from the control gate; run ./run.sh with this checkout.')
    return path.resolve()


def transport_env(base, key, protocol):
    parsed = urlsplit(base)
    if parsed.scheme not in ('https', 'http') or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Use an HTTP(S) API base URL; supply the API key separately.')
    env = os.environ.copy()
    env.update(BENCH_API_KEY=key, BENCH_KEY_ENV='BENCH_API_KEY', BENCH_BASE_URL=base, BENCH_API_FORMAT=protocol)
    base = base.rstrip('/')
    if protocol == 'anthropic':
        for suffix in ('/v1/messages', '/v1'):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        env.update(ANTHROPIC_API_KEY=key, ANTHROPIC_BASE_URL=base, ANTHROPIC_API_BASE=base)
    else:
        env.update(OPENAI_API_KEY=key, OPENAI_BASE_URL=base, OPENAI_API_BASE=base)
    if not env.get('BENCH_WHEELS'):
        env['BENCH_WHEELS'] = str(ROOT / 'vendor/science-wheels')
    env.setdefault('NICER_OFFLINE_RECEIPTS', str(ROOT / 'runs/network-receipts'))
    return env


def main(argv=None):
    parser = argparse.ArgumentParser(prog='run.sh', description=__doc__)
    parser.add_argument('--model', default=os.getenv('BENCH_MODEL'))
    parser.add_argument('--base-url', default=os.getenv('BENCH_BASE_URL'))
    parser.add_argument('--api-format', choices=('openai', 'anthropic'), default=os.getenv('BENCH_API_FORMAT', 'openai'))
    parser.add_argument('--agent', default=os.getenv('BENCH_AGENT', 'terminus-2'), help='Harbor agent name/import path, or matched-mini for the recorded comparison harness.')
    parser.add_argument('--backend', choices=('docker', 'rle'), default=os.getenv('BENCH_BACKEND', 'rle' if os.getenv('BENCH_RLE_CREDENTIALS') or os.getenv('V3_RLE_CREDENTIALS') else 'docker'))
    parser.add_argument('--task', choices=TASKS, action='append')
    parser.add_argument('--repeats', type=int, default=int(os.getenv('BENCH_REPEATS', '2')))
    parser.add_argument('--concurrency', type=int, default=1)
    parser.add_argument('--controls', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--full-audit', action='store_true', help='Include every negative and equivalent control before evaluation.')
    parser.add_argument('--ensure-controls', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if sys.version_info < (3, 12):
        parser.error('Use Python 3.12 and install requirements.txt.')
    if args.repeats < 1 or args.concurrency < 1:
        parser.error('Repeats and concurrency must be positive.')
    tasks = list(dict.fromkeys(args.task or TASKS))
    try:
        if not args.model and sys.stdin.isatty(): args.model = input('Model ID: ').strip()
        if not args.base_url and sys.stdin.isatty(): args.base_url = input('API base URL: ').strip()
        key = os.getenv('BENCH_API_KEY') or os.getenv('OPENAI_API_KEY' if args.api_format == 'openai' else 'ANTHROPIC_API_KEY')
        if not key and sys.stdin.isatty(): key = getpass.getpass('API key (hidden): ')
        if not args.model or not args.base_url or not key:
            raise ValueError('Set BENCH_MODEL, BENCH_BASE_URL and BENCH_API_KEY, or use an interactive terminal.')
        env = transport_env(args.base_url, key, args.api_format)
        env.update(BENCH_MODEL=args.model, BENCH_AGENT=args.agent)
        if args.agent == 'matched-mini':
            if args.api_format != 'anthropic' or args.model not in ('gpt-6.2-sol', 'deepseek-v4.1-flash', 'deepseek-v4.1-flash-1017'):
                raise ValueError('matched-mini uses the recorded model IDs and Messages API; use your Harbor agent for other services.')
            from harness.prepare_agent import prepare
            env['PYTHONPATH'] = str(ROOT) + ':' + str(prepare())
        else:
            env['PYTHONPATH'] = str(ROOT) + os.pathsep + env.get('PYTHONPATH', '')
        if shutil.which('harbor') is None:
            raise ValueError('Activate the environment containing Harbor 0.31.0.')
        try:
            gate = validated_gate(args.controls, tasks, args.backend, args.full_audit)
        except ValueError:
            if not args.ensure_controls or args.controls is not None:
                raise
            controls_out = ROOT / 'runs' / datetime.now(timezone.utc).strftime('current-%Y%m%dT%H%M%S%fZ')
            command = [sys.executable, '-B', '-m', 'harness.current', '--backend', args.backend,
                       '--out', str(controls_out), '--concurrency', str(args.concurrency)]
            for task in tasks: command += ['--task', task]
            if args.full_audit: command.append('--full-audit')
            print('Validating task environments and the independent verifier before model calls', flush=True)
            result = subprocess.run(command, cwd=ROOT)
            if result.returncode:
                raise ValueError('Control validation failed; model evaluation was not started. Inspect '+str(controls_out))
            gate = validated_gate(controls_out/'summary.json', tasks, args.backend, args.full_audit)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    out = (args.out or ROOT / 'runs' / datetime.now(timezone.utc).strftime('review-%Y%m%dT%H%M%S%fZ')).resolve()
    out.mkdir(parents=True, exist_ok=False)
    # The connection secret stays in the host child environment, outside CLI arguments and metadata.
    summary = {'controls': str(gate), 'model': args.model, 'agent': args.agent,
               'api_format': args.api_format, 'backend': args.backend, 'repeats': args.repeats, 'jobs': []}
    for task in tasks:
        software = task == TASKS[0]
        adapter = 'harness.reviewer_docker:OfflineDocker' if args.backend == 'docker' else (
            'harness.software_environment:SoftwareRLE' if software else 'harness.science_environment:ScienceRLE')
        agent = ('harness.agents:SoftwareMiniSWE' if software else 'harness.agents:ScienceMiniSWE') if args.agent == 'matched-mini' else args.agent
        cmd = ['harbor', 'run', '-p', str(ROOT / 'tasks' / task), '-e', adapter, '-a', agent, '-m', args.model,
               '-k', str(args.repeats), '-n', str(min(args.concurrency, args.repeats)), '-r', '0', '-o', str(out), '--job-name', task]
        print('Evaluating', task, 'with', agent, flush=True)
        result = subprocess.run(cmd, cwd=ROOT, env=env)
        rows = [parse_trial(p, task) for p in sorted((out / task).glob('*/result.json'))]
        summary['jobs'].append({'task': task, 'exit': result.returncode, 'trials': rows,
                                'valid': len(rows) == args.repeats and all(r['valid'] for r in rows)})
        (out / 'review.json').write_text(json.dumps(summary, indent=2) + '\n')
    return 0 if all(j['exit'] == 0 and j['valid'] for j in summary['jobs']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
