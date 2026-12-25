"""Cross-check the two submission documents against eight original Harbor trials."""
from pathlib import Path
import argparse
import collections
import gzip
import hashlib
import json
import math
import re

ROOT=Path(__file__).resolve().parents[1]
TASKS=('fsspec-repository-repair','nicer-archive-timing')
MODELS=('gpt-6.2-sol','deepseek-v4.1-flash-1017')


def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def verify():
    assert {p.name for p in (ROOT/'tasks').iterdir() if p.is_dir()}==set(TASKS)
    for task in TASKS:
        for name in ('task.toml','instruction.md','environment','solution','tests'):
            assert (ROOT/'tasks'/task/name).exists(),(task,name)
    assert (ROOT/'harness/run.sh').is_file() and (ROOT/'AGENTS.md').is_file()
    index=json.loads((ROOT/'runs/evidence/model-runs/index.json').read_text())
    runs=index['runs'];assert index['complete'] and len(runs)==8
    assert {(r['task'],r['model'],r['repeat']) for r in runs}=={(t,m,k) for t in TASKS for m in MODELS for k in (1,2)}
    baseline=json.loads(gzip.decompress((ROOT/'tasks'/TASKS[0]/'tests/base_tests.json.gz').read_bytes()))['passing']
    protected={str(p.relative_to(ROOT/'tasks'/TASKS[0]/'tests')):digest(p)
               for p in (ROOT/'tasks'/TASKS[0]/'tests').rglob('*') if p.is_file() and '__pycache__' not in p.parts}
    profile_ids=set();public_inputs=set();rows=[]
    for r in runs:
        directory=ROOT/r['path'];where=directory if (directory/'result.json').exists() else directory/'attempts'/r['trial']
        d=json.loads((where/'result.json').read_text());assert d['trial_name']==r['trial']
        assert r['completed_valid'] and r['status']=='completed' and d['reward_valid'] is True
        assert not d.get('exception_info') and d['verifier_environment_mode']=='separate'
        assert d['verifier_result']['rewards']['reward']==r['reward']
        assert type(r['reward']) in (int,float) and math.isfinite(r['reward'])
        manifest=json.loads((directory/'FILES-SHA256.json').read_text())
        for name,h in manifest.items():assert digest(directory/name)==h,(r['trial'],name)
        events=[json.loads(line) for line in (where/'agent/observable.jsonl').read_text().splitlines()]
        finish=next(e for e in events if e.get('event')=='finish');assert finish==r['finish']
        served=sorted({e['model'] for e in events if e.get('event')=='assistant'});assert served==[r['model']]
        start=next(e for e in events if e.get('event')=='start')
        assert (start['max_turns'],start['wall_budget_sec'],start['max_tokens'],start['tool_timeout_seconds'],start['sdk_retries'])==(1000,43200,128000,120,0)
        assert finish['tool_calls']==sum(e.get('event')=='command' for e in events)
        a=d['agent_result']
        for raw,key in [('n_input_tokens','input_tokens'),('n_output_tokens','output_tokens'),('n_cache_tokens','cache_read')]:assert a[raw]==finish[key]
        if r['task']==TASKS[0]:
            detail=json.loads((where/'verifier/eval.json').read_text());proof=json.loads((where/'verifier/verifier-inputs.json').read_text())
            assert detail['oracle'] is False and detail['score']==r['reward'] and d['verifier_result']['rewards']['grader_failed']==0
            assert proof['verified'] is True and proof['files']==protected
            probe=json.loads((where/'agent/preflight.json').read_text());assert probe['return_code']==0 and 'REAL_TERMINAL_READY' in probe.get('stdout','')
            items=detail['subtasks'];s=r['software'];assert (detail['n_resolved'],detail['n_subtasks'])==(s['resolved'],s['total'])
            assert len({n for x in items for n in x.get('f2p_passed',[])})==s['f2p_passed']
            assert len({n for x in items for n in x.get('p2p_passed',[])})==s['targeted_p2p_passed']
            assert sum(detail['visible_tests'].get(n)=='passed' for n in baseline)==s['native_passed']
            assert r['reward']==(round(s['resolved']/99,4) if detail['visible_ok'] else 0)
            first=next(e for e in events if e.get('event')=='request');profile_ids.add(first['system_sha256']);public_inputs.add(first['first_user_sha256'])
        else:
            detail=json.loads((where/'verifier/details.json').read_text());assert detail['reward']==r['reward']
            checks=detail['checks'];assert len(checks)==r['science']['total']==75
            assert sum(c['passed'] for c in checks)==r['science']['passed']
            groups={}
            for c in checks:
                g=groups.setdefault(c['group'],{'passed':0,'total':0});g['total']+=1;g['passed']+=int(c['passed'])
            assert groups==r['science']['groups']
        rows.append({'task':r['task'],'model':r['model'],'repeat':r['repeat'],'trial':r['trial'],'reward':r['reward'],'agent_seconds':finish['seconds']})
    assert len(profile_ids)==len(public_inputs)==1
    # The intended model tables contain links to a concrete run, never an inferred score.
    for name in ('README.md','REPORT.md'):
        text=(ROOT/name).read_text();table=[line for line in text.splitlines() if line.startswith('| ') and '/model-runs/' in line]
        assert len(table)==8,(name,len(table))
        for line in table:
            cells=[c.strip() for c in line.strip('|').split('|')]
            link=re.search(r'\[(\d)\]\(([^)]+)\)',cells[1]);assert link
            matched=[r for r in runs if link.group(2)==r['path']+'/README.md'];assert len(matched)==1
            r=matched[0];assert int(link.group(1))==r['repeat'] and cells[0]==r['label'] and float(cells[2])==r['reward']
            assert cells[-1]==f"{r['finish']['seconds']/60:.2f} 分钟"
            if r['task']==TASKS[0]:
                s=r['software'];assert cells[3:7]==[f"{s['resolved']}/99",f"{s['f2p_passed']}/434",f"{s['native_passed']}/1808",f"{s['targeted_p2p_passed']}/601"]
            else:assert cells[3]==f"{r['science']['passed']}/75"
        for path in re.findall(r'!?\[[^\]]*\]\(([^)]+)\)',text):
            if '://' in path or path.startswith('#'):continue
            assert (ROOT/path.split('#',1)[0]).exists(),(name,path)
    report=(ROOT/'REPORT.md').read_text();body='\n'.join(l for l in report.splitlines() if not l.startswith('|'))
    body=re.sub(r'!?\[([^\]]*)\]\([^)]*\)',r'\1',body)
    count=len(re.findall('[\u4e00-\u9fff]',body))+len(re.findall(r'[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*',body))
    assert count<=3000,('report_body_count',count)
    totals={'agent_seconds':sum(r['finish']['seconds'] for r in runs),'input_tokens':sum(r['finish']['input_tokens'] for r in runs),'output_tokens':sum(r['finish']['output_tokens'] for r in runs),'cache_read':sum(r['finish']['cache_read'] for r in runs)}
    for key in ('input_tokens','output_tokens','cache_read'):assert f"{totals[key]:,}" in report
    assert f"{totals['agent_seconds']/60:.2f}" in report
    assert not (ROOT/'STATUS.md').exists() and not (ROOT/'PROVENANCE.md').exists()
    return {'passed':True,'tasks':list(TASKS),'valid_model_trials':8,'same_software_system_prompt':True,'same_software_public_input':True,'protected_software_test_files':len(protected),'report_body_count':count,'count_method':'CJK characters + alphanumeric words; tables excluded','totals':totals,'trials':rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--out',type=Path);args=parser.parse_args();result=verify()
    if args.out:args.out.parent.mkdir(parents=True,exist_ok=True);args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
