"""Load every section of the complete, pinned software Agent profile."""
from pathlib import Path
import re
import yaml

SOFTWARE = Path(__file__).resolve().parents[1] / 'harness/agent-config/fsspec-mini-swe.yaml'


def load_profile(path):
    data = yaml.safe_load(Path(path).read_text())
    if set(data) != {'agent', 'model', 'environment'}:
        raise ValueError('Expected agent, model and environment sections')
    if set(data['agent']) != {'system_template', 'instance_template', 'step_limit', 'cost_limit', 'wall_time_limit_seconds'}:
        raise ValueError('Unsupported Agent configuration field')
    if set(data['model']) != {'observation_template', 'format_error_template'}:
        raise ValueError('Unsupported model formatting field')
    if set(data['environment']) != {'env', 'timeout'}:
        raise ValueError('Unsupported environment configuration field')
    if (data['agent']['step_limit'], data['agent']['cost_limit'], data['agent']['wall_time_limit_seconds'], data['environment']['timeout']) != (1000, 0.0, 43200, 120):
        raise ValueError('Profile differs from the authorized matched budget')
    for key, value in data['environment']['env'].items():
        if not re.fullmatch(r'[A-Z_][A-Z0-9_]*', key) or not isinstance(value, str):
            raise ValueError('Invalid public environment entry')
    return data
