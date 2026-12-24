"""Read-only reference inspection; run on the node holding the shared manifest.

No image layers, model calls, candidate code execution or changes to the source
package. Grader probes call only its pure evaluate() function, using stored
historical results. They do not constitute independent container verification.
"""
import collections
import datetime
import hashlib
import json
import runpy
from pathlib import Path
import tomllib

TASK = Path('/root/paddlejob/pfsl3-root/sunyuxuan03/sunyuxuan03/delivery/'
            'swe-three-sources-prebuilt-20261117/tasks/q-0009e8e98627bd54382606cc')
BUG = 'bug-326217592561e27833de1dbb'


def inspect():
    bug = TASK / 'private-bug-records' / BUG
    provenance = json.loads((TASK / 'provenance.json').read_text())
    config = tomllib.loads((TASK / 'task.toml').read_text())
    record = json.loads((bug / 'record.json').read_text())
    evidence = json.loads((bug / 'evidence.json').read_text())
    grader = json.loads((TASK / 'tests/grader.json').read_text())
    evaluate = runpy.run_path(str(TASK / 'tests/grading_policy.py'))['evaluate']
    cases = [{'id':c['id'], 'marker':c['filename'][:-3]} for c in grader['cases']]
    original = evidence['atomic']['upstream']['nodes']

    def grade(hidden, rc):
        result = evaluate(grader['baseline_nodes'], original, 0, hidden, rc, cases, [])
        return {k:result[k] for k in ['reward', 'n_resolved', 'visible_ok', 'regressions']}

    replay = {}
    for key, rc in [('final_image_empty', 1), ('final_image_oracle', 0)]:
        replay[key] = grade(evidence[key], rc)
        replay[key]['scope'] = 'current pure-function replay of stored historical nodes'
    incomplete = dict(evidence['final_image_oracle'])
    removed = next(k for k in incomplete if 'test_core_' in k)
    del incomplete[removed]
    replay['missing_hidden_node'] = {
        **grade(incomplete, 0), 'removed':removed,
        'reported_nodes':len(incomplete),
        'expected_nodes':len(evidence['final_image_oracle']),
        'scope':'synthetic grading-function probe; not an end-to-end exploit',
    }
    checked = {}
    for field, name in [('injection_patch_sha256','injection.patch'),
                        ('golden_patch_sha256','golden.patch'),
                        ('evidence_sha256','evidence.json'),
                        ('issue_sha256','issue.md'),('test_sha256','test_case.py')]:
        actual = hashlib.sha256((bug/name).read_bytes()).hexdigest()
        checked[field] = {'actual':actual, 'matches_record':actual == record[field]}
    ref = hashlib.sha256((TASK/'solution/reference.diff').read_bytes()).hexdigest()
    checked['reference_sha256'] = {'actual':ref, 'matches_provenance':ref == provenance['reference_sha256']}
    files = ['instruction.md', 'task.toml', 'provenance.json',
             'tests/grade.py', 'tests/grading_policy.py', 'tests/grader.json',
             'private-bug-records/index.json',
             'private-bug-records/'+BUG+'/record.json']
    return {
        'inspected_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'source_package':str(TASK), 'repo':provenance['repo'],
        'task_id':provenance['id'], 'upstream_commit':provenance['upstream_commit'],
        'image':provenance['image'],
        'issue_origin':record['issue_origin'],
        'migration_kind':record['migration_kind'],
        'source_swe_sweep_bug_id':record['source_swe_sweep_bug_id'],
        'actual_bugs':len(grader['cases']), 'policy_target_bugs':provenance['task_policy']['target_bugs'],
        'f2p_count':len(record['f2p']), 'p2p_count':len(record['p2p']),
        'stored_baseline_status_counts':dict(collections.Counter(grader['baseline_nodes'].values())),
        'stored_atomic_counts':{
            k:{a:v[a] for a in ['passed','failed','errors','skipped','returncode']}
            for k,v in evidence['atomic'].items()},
        'grading_function_replay':replay,
        'artifact_hash_checks':checked,
        'source_file_sha256':{f:hashlib.sha256((TASK/f).read_bytes()).hexdigest() for f in files},
        'verifier_mode_declared':config['verifier'].get('environment_mode'),
        'separate_verifier_config_declared':'environment' in config['verifier'],
        'agent_network_mode_declared':config['environment'].get('network_mode'),
        'agent_timeout_sec':config['agent']['timeout_sec'],
        'verifier_timeout_sec':config['verifier']['timeout_sec'],
        'independent_container_tests_run':False, 'model_trials_run':False,
        'admitted_as_our_task':False,
        'exclusion_reason':'Existing delivered task with an explicit SWE-sweep source-bug mechanism transfer; method reference only.',
    }


if __name__ == '__main__':
    print(json.dumps(inspect(), indent=2, ensure_ascii=False))
