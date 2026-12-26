#!/usr/bin/python3
# Copyright (C) 2026 LabHali
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the unit tests in parallel: tools/run_tests.py [-j N] [--repeat N] [--direct [--weston]] [--shard K/N] [NAME...]

NAME is what unittest takes (test_voice, test_install.InstallerReleaseTests, one test); without one, everything runs.
By default each worker is one tools/sandbox.sh with a screen, bus and sound server of its own, because tests that share
a screen take the keyboard focus from each other. Inside an already-isolated CI container or tools/sandbox.sh, --direct
runs workers without nested bubblewrap (--weston starts one private headless weston per worker).
"""
import argparse
import faulthandler
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest

REPO = Path(__file__).resolve().parent.parent
MARK = '\x1erun-tests '  # tests and GTK print to the same pipe, so each answer line starts with this
STUCK_SECONDS = 180  # for one class, or one installer test; the longest takes about 30 on a busy laptop
BAD = ('FAIL', 'ERROR', 'unexpected success')


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows, self.notes, self.began = [], None, 0.0

    def startTest(self, test):
        super().startTest(test)
        self.notes, self.began = [], time.monotonic()

    def note(self, kind, test, text=''):
        if self.notes is None:  # setUpClass or tearDownClass: no test is running
            self.rows.append([str(test), kind, text, 0.0])
        else:
            self.notes.append((kind, text))

    def addSuccess(self, test):
        self.note('ok', test)

    def addSkip(self, test, reason):
        self.note('skipped', test, reason)

    def addError(self, test, err):
        self.note('ERROR', test, ''.join(traceback.format_exception(*err)))

    def addFailure(self, test, err):
        self.note('FAIL', test, ''.join(traceback.format_exception(*err)))

    def addSubTest(self, test, subtest, err):
        if err is not None:
            kind = 'FAIL' if issubclass(err[0], test.failureException) else 'ERROR'
            self.note(kind, test, f'{subtest}\n' + ''.join(traceback.format_exception(*err)))

    def addExpectedFailure(self, test, err):
        self.note('expected failure', test)

    def addUnexpectedSuccess(self, test):
        self.note('unexpected success', test)

    def stopTest(self, test):
        super().stopTest(test)
        order = (*BAD, 'expected failure', 'skipped', 'ok')
        kind = min((k for k, _ in self.notes), key=order.index, default='ERROR')
        text = '\n'.join(t for _, t in self.notes if t)
        self.rows.append([test.id(), kind, text, time.monotonic() - self.began])
        self.notes = None


def tests_in(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from tests_in(item)
        else:
            yield item


def unit_of(test):
    """What a worker takes at a time: the whole class, in order. test_install's tests each build a home folder of their
    own and take seconds, so a class of them would outlast everything else; it is split unless its tests share a setup."""
    kind = type(test)
    shared = kind.setUpClass.__func__ is not unittest.TestCase.setUpClass.__func__
    return test.id() if kind.__module__ == 'test_install' and not shared else f'{kind.__module__}.{kind.__qualname__}'


def worker(wanted):
    """Answer each line of stdin: null lists the tests of the wanted names, a list of tests runs them."""
    sys.path.insert(0, str(Path.cwd()))
    for line in sys.stdin:
        names, loader = json.loads(line), unittest.TestLoader()
        if names is None:
            suite = loader.loadTestsFromNames(wanted) if wanted else loader.discover('.')
            tests, unloaded = [], Result()
            for test in tests_in(suite):
                # unittest's stand-in for a module that failed or skipped at import: it cannot be loaded again by
                # name, and only this one knows the reason
                if type(test).__module__ == 'unittest.loader':
                    test.run(unloaded)
                else:
                    tests.append([test.id(), unit_of(test)])
            answer = [tests, unloaded.rows]
        else:
            faulthandler.dump_traceback_later(STUCK_SECONDS, exit=True)
            result = Result()
            loader.loadTestsFromNames(names).run(result)
            faulthandler.cancel_dump_traceback_later()
            answer = result.rows
        print('\n' + MARK + json.dumps(answer), flush=True)


class Box:
    started, runtimes, stopping, lock = [], [], False, threading.Lock()

    def __init__(self, folder, wanted=(), *, direct=False, weston=False, allow_wayland=True):
        self.noise, self.out = [], Path(tempfile.mkdtemp(dir=folder))
        self.process, self.weston_proc, self.runtime = None, None, None
        with Box.lock:
            if Box.stopping:
                raise RuntimeError('the run is being stopped')
            if not direct:
                self.process = subprocess.Popen(
                    [REPO / 'tools/sandbox.sh', '/usr/bin/python3', '-B', 'tools/run_tests.py', '--worker', *wanted],
                    cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                    errors='replace', env={**os.environ, 'SANDBOX_OUT': str(self.out)})
                Box.started.append(self.process)
                return
            env = dict(os.environ)
            if weston:
                # backend.runtime_dir() requires a tmpfs XDG_RUNTIME_DIR; container /tmp is often overlayfs.
                shm = Path('/dev/shm')
                base = shm if shm.is_dir() and os.access(shm, os.W_OK) else self.out
                self.runtime = Path(tempfile.mkdtemp(prefix='run-tests-rt-', dir=base))
                self.runtime.chmod(0o700)
                Box.runtimes.append(self.runtime)
                env.pop('DISPLAY', None)
                env.pop('WAYLAND_DISPLAY', None)
                env['XDG_RUNTIME_DIR'] = str(self.runtime)
                log_path = self.out / 'weston.log'
                with log_path.open('wb') as log_file:
                    self.weston_proc = subprocess.Popen(
                        ['weston', '--backend=headless', '--socket=wayland-ci', '--idle-time=0'],
                        stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT, env=env)
                Box.started.append(self.weston_proc)
            elif not allow_wayland:
                env.pop('WAYLAND_DISPLAY', None)

        if weston:
            sock = self.runtime / 'wayland-ci'
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if sock.is_socket():
                    break
                if self.weston_proc.poll() is not None:
                    break
                time.sleep(0.05)
            if not sock.is_socket():
                self._stop_weston()
                self._collect_logs()
                self.noise.append('weston did not create wayland-ci socket\n')
                return
            env['WAYLAND_DISPLAY'] = 'wayland-ci'

        with Box.lock:
            if Box.stopping:
                self._stop_weston()
                raise RuntimeError('the run is being stopped')
            self.process = subprocess.Popen(
                [sys.executable, '-B', str(REPO / 'tools/run_tests.py'), '--worker', *wanted],
                cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                errors='replace', env=env)
            Box.started.append(self.process)

    def _collect_logs(self):
        for log in sorted(self.out.glob('*.log')):  # deleted with the folder, and they say why a sandbox did not start
            self.noise += [f'{log.name}: {line}\n' for line in log.read_text(errors='replace').splitlines()[-5:]]

    def _stop_weston(self):
        if self.weston_proc is not None:
            if self.weston_proc.poll() is None:
                self.weston_proc.terminate()
                try:
                    self.weston_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.weston_proc.kill()
                    self.weston_proc.wait()
            self.weston_proc = None
        if self.runtime is not None:
            shutil.rmtree(self.runtime, ignore_errors=True)
            self.runtime = None

    def ask(self, message):
        """The worker's answer, or None once it has died."""
        if self.process is None:
            return None
        self.noise = []
        try:
            self.process.stdin.write(json.dumps(message) + '\n')
            self.process.stdin.flush()
        except OSError:
            pass  # the output below says why it died
        for line in self.process.stdout:
            if line.startswith(MARK):
                return json.loads(line[len(MARK):])
            self.noise.append(line)
        self._collect_logs()
        return None

    def close(self):
        if self.process is not None:
            self.process.communicate()
        self._stop_weston()

    @classmethod
    def stop_all(cls):
        """After Ctrl+C or a kill: end what still runs, and return once nothing can write to the folder any more."""
        with cls.lock:  # first, or a thread that sees its sandbox die starts the next one
            cls.stopping = True
        for process in cls.started:
            if process.poll() is None:
                process.terminate()
        for thread in threading.enumerate():
            if thread is not threading.main_thread():
                thread.join()
        for process in cls.started:
            if process.stdout is not None and not process.stdout.closed:
                process.communicate()  # the output ends only when everything in the sandbox has
            elif process.poll() is None:
                process.wait()
        for runtime in cls.runtimes:
            shutil.rmtree(runtime, ignore_errors=True)


def units_of(tests):
    units = {}
    for name, unit in tests:
        units.setdefault(unit, []).append(name)
    return sorted(units.values(), key=lambda u: (-len(u), u[0]))


def parse_shard(spec):
    parts = spec.split('/')
    if len(parts) != 2:
        raise ValueError('shard must be K/N')
    index, total = int(parts[0]), int(parts[1])
    if total < 1 or not (1 <= index <= total):
        raise ValueError('shard must satisfy 1 <= K <= N')
    return index, total


def select_shard(units, index, total):
    return [unit for pos, unit in enumerate(units) if pos % total == index - 1]


def is_wayland_unit(unit):
    return any(name.startswith(('test_voice.', 'test_install.InstallerOpeningCheckTests.')) for name in unit)


def main():
    parser = argparse.ArgumentParser(description='Run the unit tests in parallel.')
    parser.add_argument('-j', '--jobs', type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)),
                        help='workers at once (default: half the processors, at most 8)')
    parser.add_argument('--repeat', type=int, default=1, help='run every test this many times')
    parser.add_argument('--direct', action='store_true',
                        help='run workers directly without nested tools/sandbox.sh (for CI containers or inside a sandbox)')
    parser.add_argument('--weston', action='store_true',
                        help='with --direct, start a private headless weston per worker')
    parser.add_argument('--shard', metavar='K/N',
                        help='run only shard K of N (1 <= K <= N) of the discovered units')
    parser.add_argument('names', nargs='*', metavar='NAME', help='module, class or test, as for unittest')
    args = parser.parse_args()
    if args.jobs < 1 or args.repeat < 1:
        parser.error('--jobs and --repeat must be at least 1')
    if args.weston and not args.direct:
        parser.error('--weston requires --direct')
    if args.shard is not None:
        try:
            args.shard = parse_shard(args.shard)
        except ValueError as exc:
            parser.error(str(exc))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that the cleanup below runs then too
    with tempfile.TemporaryDirectory(prefix='run-tests-', ignore_cleanup_errors=True) as folder:
        try:
            return run(args, folder)
        finally:
            Box.stop_all()


def run(args, folder):
    began = time.monotonic()
    first = Box(folder, args.names, direct=args.direct, weston=args.weston, allow_wayland=True)
    tests, unloaded = first.ask(None) or ([], [])
    if not tests and not unloaded:
        first.close()
        sys.stderr.write(''.join(first.noise) + 'no tests found, or the sandbox did not start\n')
        return 2
    rows, lock = list(unloaded), threading.Lock()
    units = units_of(tests)
    if args.shard is not None:
        units = select_shard(units, *args.shard)
    units = units * args.repeat
    for name, kind, text, _ in unloaded:
        print(f'{name} ... {kind}' + (f' {text!r}' if kind == 'skipped' else ''))
    if not units:
        first.close()
        print(f'\nRan {len(rows)} tests in {time.monotonic() - began:.3f}s, 0 at once\n\nOK')
        return 0

    shared_display = args.direct and not args.weston
    gui_todo, todo = queue.SimpleQueue(), queue.SimpleQueue()
    for unit in units:
        (gui_todo if shared_display and is_wayland_unit(unit) else todo).put(unit)

    def next_unit(allow_wayland):
        if allow_wayland:
            try:
                return gui_todo.get_nowait()
            except queue.Empty:
                pass
        try:
            return todo.get_nowait()
        except queue.Empty:
            return None

    def work(box, allow_wayland):
        while (unit := next_unit(allow_wayland)) is not None:
            box = box or Box(folder, direct=args.direct, weston=args.weston, allow_wayland=allow_wayland)
            answer = box.ask(unit)
            lost = answer is None
            answer = answer or []
            missing = set(unit) - {row[0] for row in answer}
            why = 'the worker died\n' if lost else 'the worker gave no result\n'
            # a class or module setup that skips or fails answers once for all its tests
            if missing and not any(row[0].startswith(('setUpClass', 'setUpModule')) for row in answer):
                answer += [[name, 'ERROR', why + ''.join(box.noise[-40:]), 0.0] for name in unit if name in missing]
            with lock:
                rows.extend(answer)
                for name, kind, text, seconds in answer:
                    print(f'{name} ... {kind}' + (f' {text!r}' if kind == 'skipped' else f' ({seconds:.2f}s)'))
                sys.stdout.flush()
            if lost:
                box.close()
                box = None
        if box:
            box.close()

    thread_error = []  # a thread's exception would otherwise vanish, and its tests with it

    def guarded(box, allow_wayland):
        try:
            work(box, allow_wayland)
        except Exception as exc:
            thread_error.append(exc)

    if shared_display:
        worker_count = min(args.jobs, todo.qsize() + (1 if gui_todo.qsize() else 0))
    else:
        worker_count = min(args.jobs, len(units))
    worker_count = max(1, worker_count)
    threads = [threading.Thread(target=guarded,
                                args=(first if n == 0 else None, (not shared_display) or n == 0),
                                daemon=True)
               for n in range(worker_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    if thread_error:
        raise thread_error[0]
    for name, kind, text, _ in rows:
        if kind in BAD:
            print(f'{"=" * 70}\n{kind}: {name}\n{"-" * 70}\n{text}')
    print('\nSlowest:', *(f'\n  {s:6.2f}s  {name}' for name, _, _, s in sorted(rows, key=lambda r: -r[3])[:10]))
    counts = {kind: sum(row[1] == kind for row in rows) for kind in (*BAD, 'expected failure', 'skipped')}
    bad = any(counts[kind] for kind in BAD)
    details = ', '.join(f'{kind}={n}' for kind, n in counts.items() if n)
    print(f'\nRan {len(rows)} tests in {time.monotonic() - began:.3f}s, {len(threads)} at once\n')
    print(('FAILED' if bad else 'OK') + (f' ({details})' if details else ''))
    return int(bad)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--worker']:
        worker(sys.argv[2:])
    else:
        sys.exit(main())
