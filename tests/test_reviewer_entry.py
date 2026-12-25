"""Host-side connection tests; these never invoke a model or a task verifier."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness import reviewer


class ReviewerConnectionTests(unittest.TestCase):
    def test_messages_url_normalization(self):
        for url in ('https://example.test', 'https://example.test/v1', 'https://example.test/v1/messages'):
            env = reviewer.transport_env(url, 'test-only-credential', 'anthropic')
            self.assertEqual(env['ANTHROPIC_BASE_URL'], 'https://example.test')
            self.assertEqual(env['BENCH_KEY_ENV'], 'BENCH_API_KEY')

    def test_openai_url_and_credential_fields(self):
        env = reviewer.transport_env('https://example.test/v1', 'test-only-credential', 'openai')
        self.assertEqual(env['OPENAI_BASE_URL'], 'https://example.test/v1')
        self.assertEqual(env['OPENAI_API_KEY'], 'test-only-credential')

    def test_rejects_credentials_in_url(self):
        for url in ('ftp://example.test', 'https://user:pass@example.test', 'https://example.test?key=private'):
            with self.assertRaises(ValueError):
                reviewer.transport_env(url, 'test-only-credential', 'openai')

    def test_key_stays_out_of_command_and_summary(self):
        key = 'test-only-credential'
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / 'review'
            argv = ['reviewer', '--model', 'openai/test-model', '--base-url', 'https://example.test/v1',
                    '--task', reviewer.TASKS[0], '--out', str(out)]
            with patch.dict(os.environ, {'BENCH_API_KEY': key}, clear=True), \
                 patch.object(sys, 'argv', argv), \
                 patch.object(reviewer, 'validated_gate', return_value=Path(directory) / 'gate.json'), \
                 patch.object(reviewer.shutil, 'which', return_value='/test/harbor'), \
                 patch.object(reviewer.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                # No trial result is fabricated: an empty mocked run remains invalid.
                self.assertEqual(reviewer.main(), 1)
            command = run.call_args.args[0]
            self.assertNotIn(key, ' '.join(command))
            self.assertEqual(run.call_args.kwargs['env']['OPENAI_API_KEY'], key)
            self.assertNotIn(key, (out / 'review.json').read_text())
            self.assertFalse(json.loads((out / 'review.json').read_text())['jobs'][0]['valid'])

    def test_neutral_configuration_aliases(self):
        env = dict(os.environ, BENCH_WHEELS='/test/wheels', BENCH_RLE_CREDENTIALS='/test/auth',
                   V3_WHEELS='/outdated', V3_RLE_CREDENTIALS='/outdated')
        code = "import os,harness; assert os.environ['V3_WHEELS']=='/test/wheels'; assert os.environ['V3_RLE_CREDENTIALS']=='/test/auth'"
        result = subprocess.run([sys.executable, '-c', code], cwd=reviewer.ROOT, env=env, capture_output=True)
        self.assertEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()
