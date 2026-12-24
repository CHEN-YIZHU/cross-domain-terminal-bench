"""Render frozen official templates without adding locally authored rubric text."""
from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parent

def sha_bytes(value):
    return hashlib.sha256(value).hexdigest()

def messages(name, context):
    from jinja2 import Environment, StrictUndefined, meta
    manifest=json.loads((ROOT/'manifest.json').read_text())
    entry=manifest['assets'][name]
    for filename, expected in entry['files'].items():
        if sha_bytes((ROOT/filename).read_bytes()) != expected:
            raise ValueError('Official prompt file hash mismatch: '+filename)
    directory=ROOT/'prompts'/name
    system=(directory/'system.txt').read_text()
    template=(directory/'user.jinja').read_text()
    env=Environment(undefined=StrictUndefined, autoescape=False,
                    keep_trailing_newline=True)
    variables=meta.find_undeclared_variables(env.parse(template))
    missing=variables-context.keys()
    if missing:
        raise ValueError('Missing official prompt fields: '+', '.join(sorted(missing)))
    user=env.from_string(template).render(context)
    rendered=[{'role':'system','content':system}, {'role':'user','content':user}]
    receipt={
        'prompt_name':name, 'paper_section':entry['section'],
        'paper_sha256':manifest['paper_sha256'],
        'prompt_files':entry['files'],
        'rendered_request_sha256':sha_bytes(json.dumps(
            rendered,sort_keys=True,ensure_ascii=False).encode()),
        'rubric_rewritten':False,
    }
    return rendered,receipt
