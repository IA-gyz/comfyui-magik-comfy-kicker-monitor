"""Thread-safe lifecycle ledger; independent of ComfyUI and Qt."""
import threading
import time
import uuid
import posixpath
from collections import OrderedDict


class Ledger:
    def __init__(self, limit=9999, clock=time.monotonic, wall=time.time, url_for=None):
        self.session = uuid.uuid4().hex
        self.limit, self.clock, self.wall = limit, clock, wall
        self.url_for = url_for  # optional: (name, filepath) -> ComfyUI /view URL or None
        self.lock = threading.RLock()
        self.active, self.completed = {}, OrderedDict()
        self.sequence = 0
        self.batches_finished = 0
        self.queue_count = 0
        self.batch_had_execution = False
        self.cached_nodes = {}
        self.pending_totals = {}  # node totals reported before execution_start created the record

    def observe(self, event, data):
        if not isinstance(data, dict) or not data.get('prompt_id'):
            return
        pid = str(data['prompt_id'])
        with self.lock:
            if event == 'execution_cached':
                self.cached_nodes[pid] = set(map(str, data.get('nodes') or []))
            elif event == 'executed':
                run = self.active.get(pid)
                if run is not None:
                    run['nodes_done'] = run.get('nodes_done', 0) + 1
                if str(data.get('node')) not in self.cached_nodes.get(pid, set()):
                    self.add_outputs(pid, data.get('output'))
            elif event == 'execution_start':
                if pid not in self.active and pid not in self.completed:
                    self.sequence += 1
                    self.batch_had_execution = True
                    self.active[pid] = dict(prompt_id=pid, start_time=self.wall(),
                                            started=self.clock(), sequence=self.sequence, files=[],
                                            nodes_done=0, nodes_total=self.pending_totals.pop(pid, None))
            elif event in ('execution_success', 'execution_error', 'execution_interrupted'):
                if pid in self.completed:
                    return
                run = self.active.pop(pid, None)
                # A monitor loaded mid-run cannot fabricate its start time.
                if run is None:
                    run = dict(prompt_id=pid, start_time=None, files=[])
                started = run.pop('started', None)
                self.sequence += 1
                run.update(end_time=self.wall(), duration=max(0, self.clock()-started) if started is not None else None,
                           outcome={'execution_success': 'success', 'execution_error': 'error',
                                    'execution_interrupted': 'interrupted'}[event], sequence=self.sequence)
                cached = self.cached_nodes.pop(pid, None)
                if cached is not None:
                    run['cached'] = len(cached)
                self.pending_totals.pop(pid, None)
                if event != 'execution_success':
                    # Keep a small, bounded summary; the full traceback stays in the ComfyUI log.
                    error = {'node_id': str(data.get('node_id') or ''), 'node_type': data.get('node_type')}
                    if event == 'execution_error':
                        error['exception_type'] = data.get('exception_type')
                        message = data.get('exception_message')
                        error['exception_message'] = str(message)[:400] if isinstance(message, str) else None
                    run['error'] = error
                self.completed[pid] = run
                while len(self.completed) > self.limit:
                    old_pid, _ = self.completed.popitem(last=False)
                    self.cached_nodes.pop(old_pid, None)

    def set_nodes_total(self, pid, total):
        """Record a run's graph size. execute() reports it before execution_start
        creates the record, so it may park here until the run begins."""
        with self.lock:
            record = self.active.get(pid) or self.completed.get(pid)
            if record is not None:
                record['nodes_total'] = total
                self.sequence += 1
                record['revision'] = self.sequence
            else:
                self.pending_totals[pid] = total
                while len(self.pending_totals) > 200:
                    self.pending_totals.pop(next(iter(self.pending_totals)))

    def add_outputs(self, pid, output):
        """Extract standard saved-output descriptors, excluding temporary previews."""
        def leaves(value):
            if isinstance(value, dict):
                name = value.get('filename')
                if isinstance(name, str) and name and value.get('type', 'output') == 'output':
                    yield value
                for child in value.values():
                    if isinstance(child, (dict, list, tuple)):
                        yield from leaves(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    yield from leaves(child)
        with self.lock:
            record = self.active.get(pid) or self.completed.get(pid)
            if record is not None:
                files = record.setdefault('files', [])
                paths = record.setdefault('file_paths', {})
                sizes = record.setdefault('file_sizes', {})
                urls = record.setdefault('file_urls', {})
                for descriptor in leaves(output):
                    # ComfyUI descriptors use '/' for subfolders. On Linux,
                    # backslashes are literal filename characters.
                    name = posixpath.basename(descriptor['filename'])
                    changed = name not in files
                    if changed:
                        files.append(name)
                    path = descriptor.get('filepath')
                    if isinstance(path, str) and path:
                        listed = paths.setdefault(name, [])
                        if path not in listed:
                            listed.append(path)
                            changed = True
                    size = descriptor.get('size')
                    if isinstance(size, int) and size > 0 and sizes.get(name) != size:
                        sizes[name] = size
                        changed = True
                    if self.url_for is not None and name not in urls:
                        try:
                            # The descriptor filename keeps subfolder structure; `name` is the basename.
                            url = self.url_for(descriptor['filename'], path if isinstance(path, str) else None)
                        except Exception:
                            url = None
                        if url:
                            urls[name] = url
                            changed = True
                    if changed:
                        self.sequence += 1
                        record['revision'] = self.sequence

    def add_history_outputs(self, pid, outputs):
        with self.lock:
            if isinstance(outputs, dict):
                for node, output in outputs.items():
                    if str(node) not in self.cached_nodes.get(pid, set()):
                        self.add_outputs(pid, output)

    def queue_update(self, count):
        with self.lock:
            self.queue_count = max(0, count)
            if count == 0 and self.batch_had_execution and not self.active:
                self.batches_finished += 1
                self.batch_had_execution = False

    def snapshot(self, since=0, session=None, summary=False):
        with self.lock:
            if summary:
                return dict(protocol=1, session=self.session, sequence=self.sequence,
                            batches_finished=self.batches_finished, queue=self.queue_count, summary=True)
            reset = session is not None and session != self.session
            if reset:
                since = 0
            active = [dict((k, v) for k, v in r.items() if k != 'started') |
                      {'elapsed': max(0, self.clock()-r['started'])} for r in self.active.values()]
            return dict(protocol=1, session=self.session, sequence=self.sequence, batches_finished=self.batches_finished, queue=self.queue_count,
                        reset=reset, retained=list(self.completed),
                        oldest_sequence=next(iter(self.completed.values()))['sequence'] if self.completed else self.sequence,
                        active=active, entries=[dict(r, files=list(r.get('files', [])),
                                                     file_paths={k: list(v) for k, v in r.get('file_paths', {}).items()},
                                                     file_sizes=dict(r.get('file_sizes', {})),
                                                     file_urls=dict(r.get('file_urls', {})))
                                                for r in self.completed.values() if max(r['sequence'], r.get('revision', 0)) > since])
