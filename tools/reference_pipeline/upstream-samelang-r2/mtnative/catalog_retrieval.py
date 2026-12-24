"""Read-only full-catalog coarse retrieval. No model, Docker, or network calls.

Returns the current batch candidate shape, with source-located test fragments.
Language verification uses source-located test evidence for every published language.
"""
import os
import argparse,gzip,hashlib,json,re,sqlite3,time,zlib
from pathlib import Path
ROOT=Path('/home/disk3/sunyuxuan03/f2p-taskgen-20260912')
DEFAULT_INDEX=Path(os.environ.get('TASKGEN_CATALOG_INDEX','/ssd2/sunyuxuan03/f2p-index/deepswe_full_v1/catalog.sqlite'))
DEFAULT_MANIFEST=Path(os.environ.get('TASKGEN_CATALOG_MANIFEST',str(ROOT/'retrieval_work/deepswe_full_v1/catalog.index.json')))

# Kept local to freeze the batch's evidence policy alongside its retrieval code.
LANGUAGE_EXTENSIONS = {
 'Python': ('.py', '.pyi'), 'JavaScript': ('.js', '.jsx', '.mjs', '.cjs'),
 'TypeScript': ('.ts', '.tsx', '.mts', '.cts'), 'Go': ('.go',),
 'Rust': ('.rs',), 'Ruby': ('.rb',), 'PHP': ('.php', '.phpt'),
 'Java': ('.java',), 'C': ('.c',), 'C++': ('.cc', '.cpp', '.cxx', '.hpp', '.hxx'),
}
LANGUAGE_ALIASES = {'py':'Python', 'python2':'Python', 'python3':'Python',
 'js':'JavaScript', 'nodejs':'JavaScript', 'ts':'TypeScript', 'golang':'Go',
 'rs':'Rust', 'rb':'Ruby', 'cpp':'C++', 'cxx':'C++'}
def canonical_language(value):
 value=str(value or '').strip().lower()
 return next((x for x in LANGUAGE_EXTENSIONS if x.lower()==value), LANGUAGE_ALIASES.get(value))
def path_language(path):
 # Case-sensitive .C is conventionally C++, while .c is C.
 suffix=Path(str(path)).suffix
 if suffix=='.C': return 'C++'
 return next((lang for lang,exts in LANGUAGE_EXTENSIONS.items() if suffix.lower() in exts),None)
def patch_path_evidence(text,source_field):
 result=[];seen=set()
 for m in re.finditer(r'(?m)^(?:\+\+\+|---)\s+(?:[ab]/)?([^\t\r\n]+)',str(text or '')):
  path=m.group(1).strip().strip('"')
  if path=='/dev/null' or path in seen:continue
  lang=path_language(path)
  if lang:
   seen.add(path);result.append({'language':lang,'path':path,'source_field':source_field,'field_start':m.start(),'field_end':m.end(),'method':'actual_patch_file_header'})
 return result
RUNNER_PATTERNS = {
 'Python': r'(?:^|[\s;&|])(?:[^\s;&|]*/)?(?:pytest|python(?:[23](?:\.\d+)*)?\s+-m\s+(?:pytest|unittest))(?=\s|$)',
 'Go': r'(?:^|[\s;&|])(?:[^\s;&|]*/)?go\s+test(?=\s|$)',
 'Rust': r'(?:^|[\s;&|])(?:[^\s;&|]*/)?cargo\s+(?:\+\S+\s+)?(?:test|nextest\s+run)(?=\s|$)',
 'Ruby': r'(?:^|[\s;&|])(?:bundle\s+exec\s+)?(?:rspec|ruby\s+[^\n;]*\b(?:test|spec)[^\n;]*\.rb)(?=\s|$)',
 'PHP': r'(?:^|[\s;&|])(?:[^\s;&|]*/)?(?:phpunit|pest|php\s+[^\n;]*phpunit)(?=\s|$)',
 'Java': r'(?:^|[\s;&|])(?:\./)?(?:mvnw?|gradlew?)(?:\s+[^\n;]*?)?\s+test(?=\s|$)',
}
def runner_evidence(raw):
 evidence=[]
 for field in ('eval_script','generated_test_script','test_sh'):
  value=raw.get(field)
  if not isinstance(value,str):continue
  # Comments and prose are not executable runner evidence. These are syntax
  # observations, not proof that the commands or their tests ran successfully.
  text='\n'.join(x for x in value.splitlines() if not x.lstrip().startswith('#'))
  for lang,pattern in RUNNER_PATTERNS.items():
   if re.search(pattern,text,re.M):
    evidence.append({'language':lang,'source_field':field,'method':'declared_test_command_syntax','source_sha256':hashlib.sha256(value.encode()).hexdigest()})
 return evidence

def infer_seed_language(record):
 """Infer source language mechanically; retain mislabel conflicts for audit.

 Production patch paths take precedence over test paths (e.g. a Python harness
 for a Go program). A multilingual SDK patch can prefer its uniquely declared
 test runner only when the label and actual production/test paths agree.
 Otherwise runner syntax remains fallback evidence; a label alone is not proof.
 """
 production=[];tests=[]
 for field in ('patch','solution_patch','reference_patch','gold_patch'):
  if isinstance(record.get(field),str):production+=patch_path_evidence(record[field],field)
 for field in ('test_patch','tests_patch'):
  if isinstance(record.get(field),str):tests+=patch_path_evidence(record[field],field)
 runners=runner_evidence(record)
 declared=canonical_language(record.get('language'))
 def choose(items):
  counts={}
  for x in items:counts[x['language']]=counts.get(x['language'],0)+1
  if not counts:return None
  largest=max(counts.values());winners=[x for x,n in counts.items() if n==largest]
  return winners[0] if len(winners)==1 else None
 # Exclude clearly named test-only files from the production preference.
 def is_test_path(path):
  return bool(re.search(r'(^|/)(?:tests?|specs?|__tests__)(?:/|$)|(?:[._](?:test|spec)|_test)\.',path,re.I))
 core=[x for x in production if not is_test_path(x['path'])]
 language=choose(core) or choose(production) or choose(tests) or choose(runners)
 basis={'method':'actual_source_patch_paths_then_test_patch_paths_then_runner_syntax',
        'declared_language':record.get('language'),'production_paths':production,
        'test_paths':tests,'runner_evidence':runners,'runtime_verified':False}
 core_languages={x['language'] for x in core}
 runner_languages={x['language'] for x in runners}
 test_languages={x['language'] for x in tests if is_test_path(x['path'])}
 if (len(core_languages)>1 and len(runner_languages)==1 and declared in runner_languages
         and declared in core_languages and declared in test_languages):
  basis['method']='multilingual_declared_runner_with_production_and_test_paths'
  basis['multilingual_runner_preference']={
   'selected_language':declared,'prior_source_priority_language':language,
   'production_languages':sorted(core_languages),'runner_languages':sorted(runner_languages),
   'test_path_languages':sorted(test_languages),
   'policy':'unique explicit runner agrees with declared language and actual production/test paths'}
  language=declared
 if not language:raise ValueError('Seed language lacks unambiguous source/test evidence: '+json.dumps(basis,ensure_ascii=False))
 basis['declaration_conflict']=bool(declared and declared!=language)
 return {'language':language,'basis':basis}

def language_evidence(document,fragments,runners,required_language):
 actual=[]
 for fragment in fragments:
  if fragment.get('source_kind')=='supplied_test_patch':
   for item in patch_path_evidence(fragment['text'],fragment['source_field']):
    item['field_start']+=fragment.get('field_start',0);item['field_end']+=fragment.get('field_start',0)
    item['source_value_sha256']=fragment.get('source_value_sha256');actual.append(item)
 summary=document.get('test_summary',{})
 legacy=summary.get('test_patch_paths',[])
 if isinstance(legacy,dict):legacy=legacy.get('items',[])
 for path in legacy if isinstance(legacy,list) else []:
  lang=path_language(path)
  if lang:actual.append({'language':lang,'path':path,'source_field':'document.test_summary.test_patch_paths','method':'indexed_test_patch_path'})
 runner=runner_evidence(runners)
 matches=[x for x in actual if x['language']==required_language]
 other=[x for x in actual if x['language']!=required_language]
 matching_runners=[x for x in runner if x['language']==required_language]
 # JS/TS intentionally require actual extension evidence: npm/jest/vitest alone
 # cannot distinguish JS from TS; C/C++ headers or cmake alone cannot either.
 verified=bool(matches or (matching_runners and not other))
 return {'status':'declared_language_test_evidence' if verified else 'contradiction' if other else 'unknown',
         'verified':verified,'exclude':not verified,'required_language':required_language,
         'declared_language':document.get('language'),'test_path_evidence':actual,
         'runner_evidence':runner,'runtime_verified':False,
         'basis':'actual supplied test patch headers and language-specific declared test command syntax; labels, audit prose and generic JS/C runners are not proof'}


def unpack(x):return json.loads(zlib.decompress(x)) if isinstance(x,bytes) else json.loads(x)
def queries(seed,profile):
 groups=list(profile['query_groups']);family=seed.get('attribution',{}).get('family',{})
 words=re.findall('[A-Za-z][a-z]+',family.get('test_family','').replace('_',' '))
 if words:groups.append({'channel':'test_name','terms':[w.lower() for w in words if w.lower() not in {'test','tests','py'}][:12]})
 result=[];seen=set()
 for g in groups:
  terms=list(dict.fromkeys(t.strip() for t in g['terms'] if t.strip()))[:12];expr=[]
  for term in terms:
   tokens=re.findall('[A-Za-z0-9]+',term)
   if tokens:expr.append(' AND '.join('"'+w+'"' for w in tokens))
  expression=' OR '.join('('+x+')' for x in expr);support=g['channel']=='error_type' or g.get('support_only',False)
  if not expression or (expression,support) in seen:continue
  seen.add((expression,support));result.append({'channel':g['channel'],'expression':expression,'support_only':support,'terms':terms})
 return result

def manifest_binding(dbpath,manifest):
 meta=json.loads(Path(manifest).read_text());p=Path(dbpath).resolve()
 allowed=[meta.get('database'),meta.get('fast_read_replica')]
 if meta.get('status')!='complete':raise ValueError('Full catalog is not published')
 if str(p) not in allowed:
  receipt=json.loads((p.parent/'BOUND.json').read_text())
  complete=json.loads((p.parent/'COMPLETE.json').read_text())
  for proof in [receipt,complete]:
   if proof.get('status')!='verified' or proof.get('local')!=str(p) or proof.get('source')!=meta['database'] or proof.get('sha256')!=meta['database_sha256'] or proof.get('bytes')!=meta['database_bytes'] or proof.get('source_manifest_sha256')!=hashlib.sha256(Path(manifest).read_bytes()).hexdigest():raise ValueError('Unverified full-index local replica')
 if p.stat().st_size!=meta['database_bytes']:raise ValueError('Published database size mismatch')
 if meta.get('validation',{}).get('fts_external_content_integrity')!='all 3 passed':raise ValueError('Missing verified three-channel build receipt')
 return {'manifest':str(manifest),'manifest_sha256':hashlib.sha256(Path(manifest).read_bytes()).hexdigest(),'database':str(p),'published_database_sha256':meta['database_sha256'],'database_stat':{'size':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns},'verification':'published manifest/path/size/validation receipt; 289GB SHA is NOT recomputed per query','records':meta['counts']['records'],'language_counts':meta['languages']}

def validate_index():
 return manifest_binding(DEFAULT_INDEX,DEFAULT_MANIFEST)

def compatible_testdoc(doc,td,required_language=None):
 required_language=canonical_language(required_language or doc.get("language"))
 # Preserve raw-source positions and disclosure; do not treat audit prose as tests.
 fields={x['source_field']:x for x in td.get('field_inventory',[])};fragments=[];runners={}
 for i,part in enumerate(td.get('context_parts',[])):
  field=part['source_field'];meta=fields.get(field,{})
  text=td.get('context_text','')[part['context_start']:part['context_end']]
  kind=meta.get('source_kind')
  if kind in ('supplied_test_patch','supplied_test_text'):
   fragments.append({'fragment_id':'full-context-'+str(i),'source_path':field,'text':text,'source_field':field,'field_start':part['field_start'],'field_end':part['field_end'],'source_value_sha256':meta.get('full_value_sha256'),'partial':meta.get('context_truncated',True),'source_kind':kind,'tests_executed':False})
  if kind=='declared_test_runner_script' and field in ['eval_script','generated_test_script','test_sh']:runners[field]=text
 check=language_evidence(doc,fragments,runners,required_language)
 converted=dict(td,fragments=fragments,language_verification=check,source_scope='Full-catalog supplied test fields; bounded source-located excerpt, original fulltext retained separately. No repository test execution.')
 return converted,check

_FALLBACK_STOP = {
 'test','tests','spec','specs','src','lib','pkg','cmd','internal','main','util','utils','helper','helpers',
 'python','java','javascript','typescript','rust','golang','ruby','php','cpp',
 'org','com','net','io','dev','app','api','core','base','common','default','impl',
 'the','and','for','with','from','that','this','not','when','into','after','before','over','under','only',
 'null','none','true','false','new','get','set','run','add','remove','check','make','call','read','write',
 'error','errors','exception','value','values','data','type','types','class','method','function','string','int','list','map','object','item','items',
}

def fallback_queries(profile):
 result=[];seen=set()
 for g in profile.get('query_groups',[]):
  if g.get('support_only') or g.get('channel')=='error_type':continue
  toks=[]
  for term in g.get('terms',[]):
   sub=re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',str(term))
   for w in re.findall(r'[A-Za-z][A-Za-z0-9]*',sub):
    wl=w.lower()
    if len(wl)>=4 and wl not in _FALLBACK_STOP:toks.append(wl)
  toks=list(dict.fromkeys(toks))[:16]
  if len(toks)<2:continue
  pairs=[]
  for i in range(0,len(toks)-1,2):
   pairs.append(f'("{toks[i]}" AND "{toks[i+1]}")')
  for w in toks[:10]:
   pairs.append(f'"{w}"')
  expression=' OR '.join(dict.fromkeys(pairs))
  if expression and expression not in seen:
   seen.add(expression)
   result.append({'channel':g.get('channel','mechanism')+'_decomposed','expression':expression,'support_only':False,'terms':toks,'fallback':True})
 return result

_LANG_ROWIDS: dict[str, frozenset[int]] = {}

def _language_rowids(db, language):
 if language not in _LANG_ROWIDS:
  _LANG_ROWIDS[language]=frozenset(r[0] for r in db.execute('SELECT rowid FROM records INDEXED BY records_language WHERE language=?',(language,)))
 return _LANG_ROWIDS[language]

def retrieve(seed,profile,source_record,*,db_path=DEFAULT_INDEX,manifest=DEFAULT_MANIFEST,top_k=300,per_query=1200,max_per_repo=1,query_timeout=90,include_fulltext=False,exclude_candidate_ids=(),exclude_repos=()):
 language=canonical_language(seed.get('language'))
 if language not in LANGUAGE_EXTENSIONS:raise ValueError('Seed language must be verified before retrieval')
 if not 1<=top_k<=1000 or per_query<top_k:raise ValueError('Invalid retrieval limits')
 excl_cids={str(x) for x in (exclude_candidate_ids or ()) if x}
 excl_repos={str(x).lower() for x in (exclude_repos or ()) if x}
 excl_repos.add(str(source_record['repo']).lower())
 src_iid=str(seed.get('source_instance_id',''))
 started=time.perf_counter();binding=manifest_binding(db_path,manifest)
 db=sqlite3.connect(Path(db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=5);db.execute('PRAGMA query_only=ON');db.execute('PRAGMA cache_size=-65536')
 score={};hits={};independent=set();logs=[]
 try:
  lang_rids=_language_rowids(db,language)
  seed_repo_rids=frozenset(r[0] for r in db.execute('SELECT rowid FROM records INDEXED BY records_repo WHERE repo=?',(source_record['repo'],)))
  seed_iid_rids=frozenset(r[0] for r in db.execute('SELECT rowid FROM records INDEXED BY records_instance_id WHERE instance_id=?',(src_iid,))) if src_iid else frozenset()
  excl_rids=set(seed_repo_rids)|set(seed_iid_rids)
  for cid in excl_cids:
   excl_rids.update(r[0] for r in db.execute('SELECT rowid FROM records INDEXED BY records_candidate_id WHERE candidate_id=?',(cid,)))
  allowed_rids=lang_rids-excl_rids
  def run_queries(qlist,weight_scale=1.0):
   for q in qlist:
    for corpus,table,weight in [('issue','issue_fts',1.*weight_scale),('tests','test_fts',.7*weight_scale)]:
     start=time.perf_counter();end=start+query_timeout;db.set_progress_handler(lambda:int(time.perf_counter()>end),10000)
     try:
      matched=[(rid,bm) for rid,bm in db.execute(f'SELECT rowid,bm25({table}) FROM {table} WHERE {table} MATCH ?',(q['expression'],)) if rid in allowed_rids]
      matched.sort(key=lambda x:(x[1],x[0]))
      rows=matched[:per_query]
      timed_out=False
     except sqlite3.OperationalError as exc:
      if 'interrupted' not in str(exc).lower():raise
      rows=[];timed_out=True
     elapsed=time.perf_counter()-start;logs.append(dict(q,corpus=corpus,hits=len(rows),seconds=elapsed,timed_out=timed_out))
     for rank,(rid,bm) in enumerate(rows,1):
      score[rid]=score.get(rid,0)+weight/(60+rank);hits.setdefault(rid,[]).append({'corpus':corpus,'channel':q['channel'],'rank':rank,'bm25':bm})
      if not q['support_only']:independent.add(rid)
  run_queries(queries(seed,profile),1.0)
  fallback_used=False
  if len(independent)<top_k*2:
   fb=fallback_queries(profile)
   if fb:
    fallback_used=True
    run_queries(fb,0.35)
  query_seconds=time.perf_counter()-started;db.set_progress_handler(None,0);selected=[];selected_rids=set();repos={};identities=set();rejected=[];excluded_hits={'prior_candidate_ids':len(excl_cids),'prior_repos':len(excl_repos)-1}
  def select_from_pool():
   # Resolve candidate_id + repo for ranked rowids in small point-lookup steps (only until top_k reached)
   ranked_rids=sorted(independent,key=lambda rid:(-score[rid],rid))
   for rid in ranked_rids:
    if rid in selected_rids:continue
    cid,repo_name,docblob,testblob=db.execute('SELECT candidate_id,repo,document,test_document FROM records WHERE id=?',(rid,)).fetchone()
    if cid in excl_cids or str(repo_name).lower() in excl_repos:continue
    if repos.get(repo_name,0)>=max_per_repo:continue
    doc=unpack(docblob)
    if str(doc.get('repo','')).lower() in excl_repos:continue
    td,check=compatible_testdoc(doc,unpack(testblob),language)
    if not check['verified'] or check['exclude']:rejected.append({'candidate_id':cid,'language_evidence':check});continue
    identity=(doc['repo'],doc['base_commit'],doc['instance_id'])
    if identity in identities or repos.get(doc['repo'],0)>=max_per_repo:continue
    identities.add(identity);repos[doc['repo']]=repos.get(doc['repo'],0)+1;selected_rids.add(rid)
    selected.append({'candidate_id':cid,'document':doc,'test_document':td,'coarse_rrf':score[rid],'hits':hits[rid],'identity':list(identity),'language_evidence':check})
    if len(selected)==top_k:break
  select_from_pool()
  if len(selected)<top_k and not fallback_used:
   fb=fallback_queries(profile)
   if fb:
    fallback_used=True
    run_queries(fb,0.35)
    db.set_progress_handler(None,0)
    select_from_pool()
  return {'schema_version':'full-catalog-coarse-20261120-samelang-r2','seconds':time.perf_counter()-started,'timing':{'queries_and_binding_seconds':query_seconds,'selection_seconds':time.perf_counter()-started-query_seconds},'scope':'all published deepswe source records; strict same-language retrieval excluding prior batch top-50; supplied tests only','index_binding':binding,'language':language,'declared_language_candidates':binding['language_counts'].get(language,0),'language_filter_limitation':'SQL uses published declared language; candidates with incorrect source labels outside the required partition cannot be found without rebuilding the index','candidate_count':len(selected),'top_k':top_k,'per_query':per_query,'max_per_repo':max_per_repo,'seed_repo_excluded':source_record['repo'],'prior_excluded':excluded_hits,'fallback_used':fallback_used,'independent_pool':len(independent),'language_rejected':rejected,'queries':logs,'selected':selected,'test_fulltext_enabled':include_fulltext,'model_calls':0,'docker_pulls':0,'rank_order':'SQLite FTS5 native rank (default BM25), rowid tie break; deterministic rank after RRF'}
 finally:db.close()

def coarse(seed,profile,out):
 out=Path(out);result=retrieve(seed,profile,json.loads((out/'source_record.json').read_text()));(out/'coarse.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
 # Preserve partial eligible recall; caller reports any <15 authoring shortfall.
 if result['candidate_count']==0:raise ValueError('No source-verified same-language candidates; no sample fallback or unrelated padding')
 return result['selected']

def raw_record(document):
 import os
 if os.environ.get('TASKGEN_BACKEND')=='rle':
  import rle_backend as R
  source=document['source'];digest=source['raw_sha'];cache=R.home()/'raw_records'/(digest+'.json')
  with R.locked('raw-record:'+digest):
   if cache.exists():
    data=cache.read_bytes()
    if hashlib.sha256(data).hexdigest()!=digest:raise ValueError('Cached source record hash mismatch')
    row=json.loads(data)
    if any(row.get(k)!=document.get(k) for k in ['repo','instance_id','base_commit']):raise ValueError('Cached source identity mismatch')
    return row
   row=_uncached_raw_record(document,cache)
   return row
 return _uncached_raw_record(document)

def _uncached_raw_record(document,cache=None):
 source=document['source']
 meta=json.loads(Path(DEFAULT_MANIFEST).read_text())
 if meta.get('status')!='complete':raise ValueError('Raw lookup requires a published catalog manifest')
 aliases=meta.get('spool_root_aliases',{})
 if not isinstance(aliases,dict) or any(not isinstance(k,str) or not isinstance(v,str) or not Path(k).is_absolute() or not Path(v).is_absolute() for k,v in aliases.items()):raise ValueError('Invalid registered raw-root aliases')
 root=Path(aliases.get(source['spool_root'],source['spool_root'])).resolve();rel=Path(source['spool_file'])
 if rel.is_absolute() or '..' in rel.parts:raise ValueError('Unsafe spool locator')
 path=(root/rel).resolve()
 if not path.is_relative_to(root):raise ValueError('Spool escapes source root')
 with gzip.open(path,'rb') as f:
  for i,line in enumerate(f,1):
   if i==source['spool_line']:
    if hashlib.sha256(line).hexdigest()!=source['raw_sha']:raise ValueError('Source record hash mismatch')
    row=json.loads(line)
    if cache is not None:
     cache.parent.mkdir(parents=True,exist_ok=True);temp=cache.with_suffix('.tmp');temp.write_bytes(line);temp.replace(cache)
    if any(row.get(k)!=document.get(k) for k in ['repo','instance_id','base_commit']):raise ValueError('Source identity mismatch')
    return row
 raise ValueError('Missing source row')

if __name__=='__main__':
 ap=argparse.ArgumentParser();ap.add_argument('--seed',required=True,type=Path);ap.add_argument('--profile',required=True,type=Path);ap.add_argument('--source-record',required=True,type=Path);ap.add_argument('--output',required=True,type=Path);ap.add_argument('--index',type=Path,default=DEFAULT_INDEX);ap.add_argument('--manifest',type=Path,default=DEFAULT_MANIFEST);ap.add_argument('--top-k',type=int,default=30);ap.add_argument('--include-fulltext',action='store_true');a=ap.parse_args()
 if a.output.exists():raise ValueError('Use a new output file')
 result=retrieve(json.loads(a.seed.read_text()),json.loads(a.profile.read_text()),json.loads(a.source_record.read_text()),db_path=a.index,manifest=a.manifest,top_k=a.top_k,include_fulltext=a.include_fulltext);a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');print(json.dumps({k:v for k,v in result.items() if k not in ['selected','queries','language_rejected']},ensure_ascii=False))
