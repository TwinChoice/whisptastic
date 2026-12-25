#!/usr/bin/python3
# Copyright (C) 2026 LabHali
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the unit tests in several private sandboxes at once: tools/run_tests.py [-j N] [--repeat N] [NAME...]

NAME is what unittest takes (test_voice, test_install.InstallerReleaseTests, one test); without one, everything runs.
Each worker is one tools/sandbox.sh with a screen, bus and sound server of its own, because tests that share a screen
take the keyboard focus from each other.
"""
import argparse
import faulthandler
import json
import os
from pathlib import Path
import queue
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
    started, stopping, lock = [], False, threading.Lock()

    def __init__(self, folder, wanted=()):
        self.noise, self.out = [], Path(tempfile.mkdtemp(dir=folder))
        with Box.lock:
            if Box.stopping:
                raise RuntimeError('the run is being stopped')
            self.process = subprocess.Popen(
                [REPO / 'tools/sandbox.sh', '/usr/bin/python3', '-B', 'tools/run_tests.py', '--worker', *wanted],
                cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                errors='replace', env={**os.environ, 'SANDBOX_OUT': str(self.out)})
            Box.started.append(self.process)

    def ask(self, message):
        """The worker's answer, or None once it has died."""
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
        for log in sorted(self.out.glob('*.log')):  # deleted with the folder, and they say why a sandbox did not start
            self.noise += [f'{log.name}: {line}\n' for line in log.read_text(errors='replace').splitlines()[-5:]]
        return None

    def close(self):
        self.process.communicate()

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
            if not process.stdout.closed:
                process.communicate()  # the output ends only when everything in the sandbox has


def units_of(tests):
    units = {}
    for name, unit in tests:
        units.setdefault(unit, []).append(name)
    return sorted(units.values(), key=len, reverse=True)


def main():
    parser = argparse.ArgumentParser(description='Run the unit tests in several private sandboxes at once.')
    parser.add_argument('-j', '--jobs', type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)),
                        help='sandboxes at once (default: half the processors, at most 8)')
    parser.add_argument('--repeat', type=int, default=1, help='run every test this many times')
    parser.add_argument('names', nargs='*', metavar='NAME', help='module, class or test, as for unittest')
    args = parser.parse_args()
    if args.jobs < 1 or args.repeat < 1:
        parser.error('--jobs and --repeat must be at least 1')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that the cleanup below runs then too
    with tempfile.TemporaryDirectory(prefix='run-tests-', ignore_cleanup_errors=True) as folder:
        try:
            return run(args, folder)
        finally:
            Box.stop_all()


def run(args, folder):
    began = time.monotonic()
    first = Box(folder, args.names)
    tests, unloaded = first.ask(None) or ([], [])
    if not tests and not unloaded:
        first.close()
        sys.stderr.write(''.join(first.noise) + 'no tests found, or the sandbox did not start\n')
        return 2
    todo, rows, lock = queue.SimpleQueue(), list(unloaded), threading.Lock()
    units = units_of(tests) * args.repeat
    for unit in units:
        todo.put(unit)
    for name, kind, text, _ in unloaded:
        print(f'{name} ... {kind}' + (f' {text!r}' if kind == 'skipped' else ''))

    def work(box):
        while True:
            try:
                unit = todo.get_nowait()
            except queue.Empty:
                break
            box = box or Box(folder)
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

    def guarded(box):
        try:
            work(box)
        except Exception as exc:
            thread_error.append(exc)

    threads = [threading.Thread(target=guarded, args=(first if n == 0 else None,), daemon=True)
               for n in range(max(1, min(args.jobs, len(units))))]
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
