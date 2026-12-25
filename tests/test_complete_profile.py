"""Validate the complete source profile without making model requests."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import yaml
from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import Submitted, FormatError
from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages
from harness.profiles import SOFTWARE, load_profile
from harness.model_gateway import GatewayModel
from harness.workers import SoftwareWorker

ROOT = Path(__file__).resolve().parents[1]


class CompleteProfileTests(unittest.TestCase):
    def test_all_source_sections_retained(self):
        source = yaml.safe_load((ROOT / 'tools/reference_pipeline/upstream-samelang-r2/paperpipe/templates/mini_swe_agent.dateutil.yaml').read_text().replace('/dateutil', '/filesystem_spec'))
        profile = load_profile(SOFTWARE)
        self.assertTrue(profile['agent']['system_template'].startswith(source['agent']['system_template']))
        for key in source['agent']:
            if key != 'system_template': self.assertEqual(profile['agent'][key], source['agent'][key])
        self.assertEqual(profile['model'], source['model'])
        self.assertEqual(profile['environment'], source['environment'])
        self.assertIn('ENVIRONMENT_BASELINE.json', profile['agent']['system_template'])

    def test_native_agent_receives_full_system_and_instance(self):
        profile = load_profile(SOFTWARE)
        class Model:
            messages = None
            def format_message(self, **kwargs): return kwargs
            def get_template_vars(self): return {}
            def serialize(self): return {}
            def query(self, messages):
                self.messages = list(messages)
                raise Submitted({'role': 'exit', 'content': '', 'extra': {'exit_status': 'Submitted', 'submission': ''}})
        class Environment:
            def get_template_vars(self): return dict(system='Linux', release='', version='', machine='x86_64')
            def serialize(self): return {}
        model = Model()
        with tempfile.TemporaryDirectory() as directory:
            agent = DefaultAgent(model, Environment(), **profile['agent'], output_path=Path(directory)/'unit.json')
            agent.run('Public task input')
        self.assertEqual(agent.config.step_limit, 1000)
        self.assertEqual(agent.config.wall_time_limit_seconds, 43200)
        self.assertGreater(len(model.messages[0]['content']), 6500)
        self.assertIn('## Fairplay', model.messages[0]['content'])
        self.assertIn('## Command Execution Rules', model.messages[0]['content'])
        self.assertEqual(model.messages[1]['content'], profile['agent']['instance_template'].removesuffix('\n'))

    def test_complete_observation_and_format_error_templates(self):
        profile = load_profile(SOFTWARE)
        output = {'output': 'A'*11000, 'returncode': 0, 'exception_info': ''}
        messages = format_toolcall_observation_messages(actions=[{'tool_call_id':'unit'}], outputs=[output],
            observation_template=profile['model']['observation_template'],
            template_vars={'wall_time_limit_seconds':43200, 'elapsed_seconds':43000})
        self.assertIn('1000 characters elided', messages[0]['content'])
        self.assertIn('running low on time', messages[0]['content'])
        def bridge(coroutine):
            coroutine.close()
            return ('gpt-6.2-sol', [], 'max_tokens', {})
        model = GatewayModel('gpt-6.2-sol', None, bridge, lambda *a,**k:None, lambda *a:None,
                             profile['model'], 'https://example.test/v1/messages', {})
        with self.assertRaises(FormatError) as raised:
            model.query([{'role':'system','content':'unit'}, {'role':'user','content':'unit'}])
        self.assertIn('output token limit', raised.exception.messages[-1]['content'])

    def test_public_environment_is_applied_inside_worker(self):
        class Environment:
            captured = None
            async def exec(self, command, **kwargs):
                self.captured = command
        environment = Environment(); worker = SoftwareWorker(environment)
        worker.extra_env = load_profile(SOFTWARE)['environment']['env']
        asyncio.run(worker.exec('printf unit', 120))
        for name in worker.extra_env:
            self.assertIn(name+'=', environment.captured)


if __name__ == '__main__': unittest.main()
