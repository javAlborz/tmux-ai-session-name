"""Exercise generic adapter callbacks against a real isolated tmux server."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('status', str(ROOT / 'status/ai-status.py'))
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


class Adapter(core.Status):
    fields = core.FIELDS[:-1] + ['@provider-state'] + core.FIELDS[-1:]
    allowed = True
    observation = None
    def accept_event(self, row, event, payload):
        self.seen_payload = payload
        return self.allowed
    def reconcile(self, row, event, payload):
        if self.observation is not None:
            self.set(row, '@ai-pane-working', self.observation)
            self.set(row, '@provider-state', event)


class AdapterTests(unittest.TestCase):
    def test_final_title_written_between_snapshot_and_exit_stays_idle(self):
        with tempfile.TemporaryDirectory() as directory:
            command = ['tmux', '-S', str(Path(directory) / 'socket')]
            def call(*args):
                return subprocess.check_output(command + list(args), text=True).strip()
            call('-f', '/dev/null', 'new-session', '-d', '-s', 'fixture', 'sleep 300')
            self.addCleanup(subprocess.run, command + ['kill-server'], stderr=subprocess.DEVNULL)
            pane = call('display-message', '-p', '#{pane_id}')
            status = core.Status(command[2])
            call('select-pane', '-T', 'Shell')
            status.refresh('start', pane)

            def exit_after_snapshot(row):
                call('select-pane', '-t', row['pane_id'], '-T', '⠋ Finished task')
                return True

            with patch.object(core.renderer, 'pane_exited', side_effect=exit_after_snapshot):
                status.refresh()
            # The next poll sees an unrelated command and the agent's final title.
            status.refresh()
            self.assertEqual(call('display-message', '-p', '#{@ai-pane-working} #{@ai-working}'), '0 0')
            status.refresh('start', pane)
            self.assertEqual(call('display-message', '-p', '#{@ai-working}'), '1')

    def test_native_permission_hook_waits_for_a_visible_dialog(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        command = ['tmux', '-S', str(Path(directory.name) / 'socket')]
        def call(*args):
            return subprocess.check_output(command + list(args), text=True).strip()
        def flags():
            return call('display-message', '-p', '#{@ai-working} #{@ai-waiting}')
        call('-f', '/dev/null', 'new-session', '-d', '-s', 'fixture', 'sleep 300')
        self.addCleanup(subprocess.run, command + ['kill-server'], stderr=subprocess.DEVNULL)
        pane = call('display-message', '-p', '#{pane_id}')
        status = core.Status(command[2])
        session = '6524b561-e015-4f34-814f-312e8f11969b'
        payload = dict(session_id=session, hook_event_name='PermissionRequest',
                       transcript_path=f'/sessions/rollout-2026-12-08T10-40-21-{session}.jsonl')
        status.refresh('start', pane)
        call('select-pane', '-T', '⠋ Fixture')
        status.refresh('waiting', pane, payload)
        self.assertEqual(flags(), '1 0')
        call('select-pane', '-T', '[ ! ] Action Required | Fixture')
        status.refresh()
        self.assertEqual(flags(), '1 1')
        pid = call('display-message', '-p', '#{pane_pid}')
        self.assertRegex(call('display-message', '-p', '#{@ai-pane-status}'), rf'^1:{pid}:\d+:110$')
        call('select-pane', '-T', '⠹ Fixture')
        status.refresh('tool', pane, {'tool_use_id': 'result'})
        self.assertEqual(flags(), '1 0')
        self.assertRegex(call('display-message', '-p', '#{@ai-pane-status}'), rf'^1:{pid}:\d+:010$')
        self.assertEqual(call('show', '-pqv', '-t', pane, status.review_field), '')
        # A Claude permission hook with the same event name still waits immediately.
        status.refresh('waiting', pane, dict(payload, transcript_path=f'/projects/{session}.jsonl'))
        self.assertEqual(flags(), '1 1')

    def test_event_rejection_and_reconciliation_before_window_aggregation(self):
        with tempfile.TemporaryDirectory() as directory:
            command = ['tmux', '-S', str(Path(directory) / 'socket')]
            def call(*args):
                return subprocess.check_output(command + list(args), text=True).strip()
            call('-f', '/dev/null', 'new-session', '-d', '-s', 'fixture', 'sleep 300')
            try:
                pane = call('display-message', '-p', '#{pane_id}')
                status = Adapter(command[2])
                status.refresh('start', pane, {'identity': 'current'})
                self.assertEqual(status.seen_payload, {'identity': 'current'})
                status.allowed = False
                status.refresh('stop', pane, {'identity': 'old'})
                self.assertEqual(call('display-message', '-p', '#{@ai-working}'), '1')
                status.observation = 0
                status.refresh()
                self.assertEqual(call('display-message', '-p', '#{@ai-working}'), '0')
                self.assertEqual(call('show-option', '-pqv', '-t', pane, '@provider-state'), 'refresh')
            finally:
                call('kill-server')


if __name__ == '__main__':
    unittest.main()
