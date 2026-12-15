"""Unit tests for the lifecycle ledger's 1.1 additions: error details, cached
counts, node progress, output sizes and view URLs. The ledger is independent of
ComfyUI, so these run without any server stubs."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from state import Ledger


def _start(ledger, pid):
    ledger.observe('execution_start', {'prompt_id': pid})


def _finish(ledger, pid, event='execution_success', **extra):
    ledger.observe(event, dict({'prompt_id': pid}, **extra))


def _entry(ledger, pid):
    return next(e for e in ledger.snapshot(0)['entries'] if e['prompt_id'] == pid)


class ErrorDetailsTests(unittest.TestCase):
    def test_error_details_are_captured_and_bounded(self):
        ledger = Ledger()
        _start(ledger, 'p1')
        _finish(ledger, 'p1', 'execution_error', node_id='7', node_type='KSampler',
                exception_type='RuntimeError', exception_message='x' * 5000)
        entry = _entry(ledger, 'p1')
        self.assertEqual(entry['outcome'], 'error')
        error = entry['error']
        self.assertEqual(error['node_id'], '7')
        self.assertEqual(error['node_type'], 'KSampler')
        self.assertEqual(error['exception_type'], 'RuntimeError')
        self.assertEqual(len(error['exception_message']), 400)

    def test_interrupted_and_success_have_no_error(self):
        ledger = Ledger()
        _start(ledger, 'p1')
        _finish(ledger, 'p1', 'execution_interrupted', node_id='3', node_type='SaveImage')
        _start(ledger, 'p2')
        _finish(ledger, 'p2')
        self.assertIn('error', _entry(ledger, 'p1'))
        self.assertNotIn('error', _entry(ledger, 'p2'))


class CachedCountTests(unittest.TestCase):
    def test_cached_node_count_is_exposed(self):
        ledger = Ledger()
        _start(ledger, 'p1')
        ledger.observe('execution_cached', {'prompt_id': 'p1', 'nodes': ['1', '2']})
        _finish(ledger, 'p1')
        self.assertEqual(_entry(ledger, 'p1')['cached'], 2)

    def test_success_without_cache_has_no_cached_field(self):
        ledger = Ledger()
        _start(ledger, 'p1')
        _finish(ledger, 'p1')
        self.assertNotIn('cached', _entry(ledger, 'p1'))


class NodeProgressTests(unittest.TestCase):
    def test_total_reported_before_start_is_applied(self):
        ledger = Ledger()
        ledger.set_nodes_total('p1', 12)
        _start(ledger, 'p1')
        for _ in range(3):
            ledger.observe('executed', {'prompt_id': 'p1', 'node': '1', 'output': {}})
        _finish(ledger, 'p1')
        entry = _entry(ledger, 'p1')
        self.assertEqual(entry['nodes_total'], 12)
        self.assertEqual(entry['nodes_done'], 3)

    def test_total_on_active_record_and_done_in_snapshot(self):
        ledger = Ledger()
        _start(ledger, 'p1')
        ledger.set_nodes_total('p1', 5)
        snapshot = ledger.snapshot(0)
        self.assertEqual(snapshot['active'][0]['nodes_total'], 5)
        self.assertEqual(snapshot['active'][0]['nodes_done'], 0)

    def test_pending_totals_are_pruned(self):
        ledger = Ledger()
        for i in range(250):
            ledger.set_nodes_total(f'ghost-{i}', 3)
        self.assertLessEqual(len(ledger.pending_totals), 200)

    def test_total_cleaned_up_when_run_never_starts(self):
        ledger = Ledger()
        ledger.set_nodes_total('p1', 4)
        _start(ledger, 'p1')
        self.assertNotIn('p1', ledger.pending_totals)


class OutputMetadataTests(unittest.TestCase):
    def test_sizes_and_urls_are_recorded(self):
        ledger = Ledger(url_for=lambda name, path: f"/view?filename={name}")
        _start(ledger, 'p1')
        ledger.add_outputs('p1', {'9': {'images': [
            {'filename': 'sub/a.png', 'filepath': '/out/sub/a.png', 'type': 'output', 'size': 1234}]}})
        _finish(ledger, 'p1')
        entry = _entry(ledger, 'p1')
        self.assertEqual(entry['file_sizes'], {'a.png': 1234})
        self.assertEqual(entry['file_urls'], {'a.png': '/view?filename=sub/a.png'})

    def test_url_failure_is_ignored(self):
        def boom(name, path):
            raise ValueError('outside output dir')
        ledger = Ledger(url_for=boom)
        _start(ledger, 'p1')
        ledger.add_outputs('p1', {'filename': 'a.png', 'type': 'output'})
        _finish(ledger, 'p1')
        entry = _entry(ledger, 'p1')
        self.assertEqual(entry['files'], ['a.png'])
        self.assertEqual(entry['file_urls'], {})

    def test_temp_outputs_stay_excluded(self):
        ledger = Ledger()
        _start(ledger, 'p1')
        ledger.add_outputs('p1', {'filename': 'preview.png', 'type': 'temp'})
        _finish(ledger, 'p1')
        self.assertEqual(_entry(ledger, 'p1')['files'], [])


if __name__ == '__main__':
    unittest.main()