"""Check that the single entry validates controls before using a model."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from harness import cli, current, reviewer


class UnifiedEntryTests(unittest.TestCase):
    def test_default_runs_controls_without_model(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(current, 'main', return_value=0) as control, patch.object(reviewer, 'main') as review:
            self.assertEqual(cli.main(['--full-audit']), 0)
            control.assert_called_once()
            review.assert_not_called()

    def test_configured_model_ensures_controls(self):
        with patch.dict(os.environ, {'BENCH_MODEL':'openai/unit'}, clear=True), patch.object(reviewer, 'main', return_value=0) as review:
            self.assertEqual(cli.main(['--task', current.TASKS[0]]), 0)
            self.assertIn('--ensure-controls', review.call_args.args[0])

    def test_controls_only_overrides_model_environment(self):
        with patch.dict(os.environ, {'BENCH_MODEL':'openai/unit'}, clear=True), patch.object(current, 'main', return_value=0) as control, patch.object(reviewer, 'main') as review:
            self.assertEqual(cli.main(['--controls-only']), 0)
            control.assert_called_once()
            review.assert_not_called()

    def test_failed_controls_prevent_model_process(self):
        with tempfile.TemporaryDirectory() as directory:
            args=['--model','openai/unit','--base-url','https://example.test/v1','--task',current.TASKS[0],
                  '--ensure-controls','--out',str(Path(directory)/'out')]
            with patch.dict(os.environ, {'BENCH_API_KEY':'test-only-credential'}, clear=True), \
                 patch.object(reviewer, 'validated_gate', side_effect=ValueError('Missing controls')), \
                 patch.object(reviewer.shutil, 'which', return_value='/test/harbor'), \
                 patch.object(reviewer.subprocess, 'run', return_value=subprocess.CompletedProcess([],1)) as run, \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as stopped: reviewer.main(args)
                self.assertEqual(stopped.exception.code,2)
            self.assertEqual(run.call_count,1)
            self.assertIn('harness.current',run.call_args.args[0])
            self.assertNotIn('test-only-credential',' '.join(run.call_args.args[0]))


if __name__=='__main__': unittest.main()
