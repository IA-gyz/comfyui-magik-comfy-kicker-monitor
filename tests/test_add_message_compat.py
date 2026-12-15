"""Regression tests for the ComfyUI 0.48 add_message signature change.

ComfyUI 0.48 changed PromptExecutor.add_message from
(self, event, data, broadcast) to (self, run, event, data, broadcast), which
broke the monitor's monkeypatch with "got multiple values for argument
'broadcast'". These tests stub the ComfyUI modules and exercise the pack's
wrapper against both layouts, mirroring how execution.py calls add_message.
"""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

PACK_DIR = Path(__file__).resolve().parents[1]


class _FakeRoutes:
    def post(self, path):
        def decorator(fn):
            return fn
        return decorator

    get = post


class _FakePromptServer:
    instance = None

    def __init__(self):
        self.routes = _FakeRoutes()
        self.prompt_queue = None
        self.sent = []

    def send_sync(self, event, data, sid=None):
        self.sent.append((event, data, sid))


def _import_pack(tag, shape):
    """Import the pack with stubbed ComfyUI modules.

    shape '0.48' uses the leading-run add_message layout; '0.47' the older one.
    The stubs stay in place until the returned restore() runs, so call it via
    addCleanup. Returns (module, PromptExecutor, fake_server, restore).
    """
    server_mod = types.ModuleType('server')
    execution_mod = types.ModuleType('execution')
    folder_mod = types.ModuleType('folder_paths')
    folder_mod.get_temp_directory = lambda: '/tmp'
    server_mod.PromptServer = _FakePromptServer
    _FakePromptServer.instance = _FakePromptServer()

    class PromptExecutor:
        def __init__(self):
            self.recorded = []

        if shape == '0.48':
            def add_message(self, run, event, data, broadcast):
                self.recorded.append((run, event, data, broadcast))
        else:
            def add_message(self, event, data, broadcast):
                self.recorded.append((event, data, broadcast))

        def _lifecycle(self, prompt_id):
            # Mirrors the call forms used by ComfyUI's execute_async.
            if shape == '0.48':
                self.add_message(None, 'execution_start', {'prompt_id': prompt_id}, broadcast=False)
                self.add_message(None, 'execution_cached',
                                 {'nodes': ['1'], 'prompt_id': prompt_id}, broadcast=False)
                self.add_message(None, 'execution_success', {'prompt_id': prompt_id}, broadcast=False)
            else:
                self.add_message('execution_start', {'prompt_id': prompt_id}, broadcast=False)
                self.add_message('execution_cached',
                                 {'nodes': ['1'], 'prompt_id': prompt_id}, broadcast=False)
                self.add_message('execution_success', {'prompt_id': prompt_id}, broadcast=False)

        async def execute_async(self, prompt, prompt_id, extra_data={}, execute_outputs=[]):
            self._lifecycle(prompt_id)

        def execute(self, prompt, prompt_id, extra_data={}, execute_outputs=[]):
            self._lifecycle(prompt_id)

    execution_mod.PromptExecutor = PromptExecutor
    stubs = {'server': server_mod, 'execution': execution_mod, 'folder_paths': folder_mod}
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)

    def restore():
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

    pkg_name = 'kicker_compat_' + tag
    spec = importlib.util.spec_from_file_location(
        pkg_name, str(PACK_DIR / '__init__.py'), submodule_search_locations=[str(PACK_DIR)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        restore()
        raise
    return module, PromptExecutor, _FakePromptServer.instance, restore


class AddMessageCompatTests(unittest.TestCase):
    def _load(self, tag, shape):
        module, executor_cls, server, restore = _import_pack(tag, shape)
        self.addCleanup(restore)
        return module, executor_cls, server

    def test_execute_async_survives_048_signature(self):
        # Regression for the production crash: with the leading run argument,
        # the old fixed-signature wrapper raised TypeError: add_message() got
        # multiple values for argument 'broadcast'.
        module, PromptExecutor, server = self._load('v048', '0.48')
        executor = PromptExecutor()
        asyncio.run(executor.execute_async({'1': {}}, 'prompt-048', {'client_id': None}, []))
        self.assertEqual([event for _, event, _, _ in executor.recorded],
                         ['execution_start', 'execution_cached', 'execution_success'])
        snapshot = server._comfy_kicker_ledger.snapshot(0)
        entry = next(e for e in snapshot['entries'] if e['prompt_id'] == 'prompt-048')
        self.assertEqual(entry['outcome'], 'success')
        self.assertEqual(snapshot['active'], [])

    def test_execute_async_survives_047_signature(self):
        module, PromptExecutor, server = self._load('v047', '0.47')
        executor = PromptExecutor()
        asyncio.run(executor.execute_async({'1': {}}, 'prompt-047', {'client_id': None}, []))
        self.assertEqual([event for event, _, _ in executor.recorded],
                         ['execution_start', 'execution_cached', 'execution_success'])
        snapshot = server._comfy_kicker_ledger.snapshot(0)
        entry = next(e for e in snapshot['entries'] if e['prompt_id'] == 'prompt-047')
        self.assertEqual(entry['outcome'], 'success')

    def test_keyword_call_forms(self):
        module, PromptExecutor, server = self._load('v048kw', '0.48')
        executor = PromptExecutor()
        executor.add_message(None, event='execution_error',
                             data={'prompt_id': 'prompt-kw', 'node_id': '1'}, broadcast=False)
        snapshot = server._comfy_kicker_ledger.snapshot(0)
        entry = next(e for e in snapshot['entries'] if e['prompt_id'] == 'prompt-kw')
        self.assertEqual(entry['outcome'], 'error')

    def test_execute_reports_graph_node_total(self):
        # The execute wrappers count class_type entries in the prompt graph and
        # hand the total to the ledger before execution_start creates the record.
        module, PromptExecutor, server = self._load('v048total', '0.48')
        executor = PromptExecutor()
        asyncio.run(executor.execute_async(
            {'1': {'class_type': 'EmptyLatentImage'}, '2': {'class_type': 'SaveImage'}},
            'prompt-total', {'client_id': None}, []))
        snapshot = server._comfy_kicker_ledger.snapshot(0)
        entry = next(e for e in snapshot['entries'] if e['prompt_id'] == 'prompt-total')
        self.assertEqual(entry['nodes_total'], 2)

    def test_monitor_failure_does_not_break_execution(self):
        module, PromptExecutor, server = self._load('v048boom', '0.48')

        def boom(event, data):
            raise RuntimeError('monitor failure')

        server._comfy_kicker_ledger.observe = boom
        executor = PromptExecutor()
        with self.assertLogs(module._log, level='ERROR'):
            asyncio.run(executor.execute_async({'1': {}}, 'prompt-boom', {'client_id': None}, []))
        self.assertEqual(len(executor.recorded), 3)


if __name__ == '__main__':
    unittest.main()