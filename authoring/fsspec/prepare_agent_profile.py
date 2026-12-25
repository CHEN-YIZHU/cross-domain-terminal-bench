"""Adapt the complete source YAML to the task's public repository and environment."""
from pathlib import Path
import hashlib
import json
import yaml

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'tools/reference_pipeline/upstream-samelang-r2/paperpipe/templates/mini_swe_agent.dateutil.yaml'
TARGET = ROOT / 'harness/agent-config/fsspec-mini-swe.yaml'


class LiteralDumper(yaml.SafeDumper):
    pass


def string(dumper, value):
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style='|' if '\n' in value else None)


def main():
    raw = SOURCE.read_text()
    if raw.count('/dateutil') != 2:
        raise ValueError('Source template repository substitution changed')
    data = yaml.safe_load(raw.replace('/dateutil', '/filesystem_spec'))
    instruction = (ROOT / 'tasks/fsspec-repository-repair/instruction.md').read_text()
    marker = '## Offline test environment\n'
    if instruction.count(marker) != 1:
        raise ValueError('Public environment section changed')
    note = marker + instruction.split(marker, 1)[1]
    data['agent']['system_template'] += '\n\n' + note
    LiteralDumper.add_representer(str, string)
    TARGET.write_text(yaml.dump(data, Dumper=LiteralDumper, sort_keys=False, allow_unicode=True))
    proof = {'source': str(SOURCE.relative_to(ROOT)), 'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
             'profile': str(TARGET.relative_to(ROOT)), 'profile_sha256': hashlib.sha256(TARGET.read_bytes()).hexdigest(),
             'adaptations': ['Replace the two /dateutil repository paths with /filesystem_spec',
                             'Append the existing public offline environment section to the system template'],
             'public_environment_note_sha256': hashlib.sha256(note.encode()).hexdigest(),
             'sections': list(data), 'agent_fields': list(data['agent']), 'model_fields': list(data['model']),
             'environment_fields': list(data['environment'])}
    TARGET.with_suffix('.source.json').write_text(json.dumps(proof, indent=2) + '\n')
    print(TARGET)


if __name__ == '__main__':
    main()
