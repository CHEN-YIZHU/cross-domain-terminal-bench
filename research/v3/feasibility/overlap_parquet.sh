python3 -m pip install -q pyarrow==19.0.1 fsspec==2025.3.2 >/tmp/takehome-v3-metadata-pip.log 2>&1
printf 'metadata_dependencies_exit=%s\n' "$?"
python3 - <<'PY'
from pathlib import Path
import urllib.request,urllib.parse,json,hashlib
import pyarrow.parquet as pq
import fsspec
root=Path('/tmp/takehome-v3-overlap');root.mkdir(exist_ok=True)
targets={'d2976be44438ce2652b796e911b0978ccb87e11b','df7208decfbc8edae2a33ed017c9a337d58c9eb3','d1c908d28751c8aab783d5c7490db92507a30e75'}
for ds in ['R2E-Gym/R2E-Gym-Subset','R2E-Gym/R2E-Gym-V1']:
 try:
  with urllib.request.urlopen('https://huggingface.co/api/datasets/'+ds+'/revision/main',timeout=30) as r:info=json.load(r)
  revision=info['sha'];files=[x['rfilename'] for x in info.get('siblings',[]) if x['rfilename'].endswith('.parquet')]
  print(json.dumps({'dataset':ds,'revision':revision,'shards':len(files)}),flush=True)
  fs=fsspec.filesystem('http',client_kwargs={'trust_env':True})
  rows=[];total=0;shards=[]
  for name in files:
   url='https://huggingface.co/datasets/'+ds+'/resolve/'+revision+'/'+name
   with fs.open(url,'rb',block_size=262144,cache_type='blockcache') as f:
    p=pq.ParquetFile(f);cols=[c for c in ['repo_name','commit_hash','base_commit','instance_id'] if c in p.schema.names]
    if 'repo_name' not in cols:raise ValueError('missing repository metadata')
    table=p.read(columns=cols);data=table.to_pylist();total+=len(data)
    matched=[x for x in data if 'filesystem_spec' in str(x.get('repo_name','')).lower() or 'fsspec' in str(x.get('repo_name','')).lower() or any(str(v) in targets for v in x.values())]
    rows.extend(matched);shards.append({'file':name,'rows':len(data),'metadata_rows':p.metadata.num_rows,'columns':cols})
    print(json.dumps({'dataset':ds,'shard':name,'rows_scanned':len(data),'matches':len(matched)}),flush=True)
  result={'dataset':ds,'revision':revision,'shards':shards,'total_projected_rows_scanned':total,'matching_repository_rows':rows,
    'target_commit_matches':[x for x in rows if any(str(v) in targets for v in x.values())],
    'scope':'Complete parquet projection of metadata columns only; no benchmark prompts, fixes or test patches copied.'}
  b=(json.dumps(result,indent=2)+'\n').encode();(root/(ds.split('/')[-1]+'-projected.json')).write_bytes(b)
  print(json.dumps({'dataset':ds,'complete':True,'rows':total,'repository_matches':len(rows),'target_commit_matches':len(result['target_commit_matches']),'receipt_sha256':hashlib.sha256(b).hexdigest()}),flush=True)
 except Exception as e:print(json.dumps({'dataset':ds,'complete':False,'error_type':type(e).__name__,'status':getattr(e,'code',None),'message':str(e)[:400] if not 'http' in str(e) else 'network/remote file error'}),flush=True)
PY
