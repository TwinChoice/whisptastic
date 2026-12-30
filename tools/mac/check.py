"""The installed Whisptastic on a hosted Mac: window, recorder, recognition, sandboxes and protections.
Run with the Python of the installed commands. Usage: check.py OUTDIR"""
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

if os.environ.get('GITHUB_ACTIONS') != 'true':
    raise SystemExit('These checks run only on a hosted GitHub Mac.')

HOME = Path.home()
SHARE = HOME / '.local/share/whisptastic'
OUT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SHARE))
import backend  # noqa: E402 - the installed one
import macos  # noqa: E402
import sound  # noqa: E402

SENTENCE = 'Please add a test for the login page.'
failures = []


def check(name, condition, detail=''):
    print(f'{"ok    " if condition else "FAILED"} {name}{f": {detail}" if detail else ""}', flush=True)
    if not condition:
        failures.append(name)


def run(*args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL, **kwargs)


def section(function):
    try:
        function()
    except Exception:  # noqa: BLE001 - one broken part must not hide the others
        check(function.__name__, False, traceback.format_exc())


def window():
    version = run(str(HOME / '.local/bin/whisptastic'), '--version')
    check('version', version.stdout.startswith('Whisptastic '), version.stdout.strip() or version.stderr)
    start = time.monotonic()
    opened = run(str(HOME / '.local/bin/whisptastic'), '--open-check')
    check('window opens', opened.returncode == 0, f'{time.monotonic() - start:.1f} s {opened.stderr[-500:]}')


def record(target):
    """What the app records while macOS's own voice says the sentence."""
    say = OUT / 'sentence.wav'
    subprocess.run(['/usr/bin/say', '-o', str(say), '--data-format=LEI16@16000', SENTENCE], check=True)
    audio = backend.Audio(backend.runtime_dir())
    audio.start(target)
    time.sleep(1.5)
    subprocess.run(['/usr/bin/afplay', str(say)], check=True)
    time.sleep(1)
    audio.stop()
    return audio


def recognize(audio, options):
    start = time.monotonic()
    audio.transcribe('en', options)
    while (text := audio.transcript()) is None:
        if time.monotonic() - start > 90:
            raise TimeoutError('no transcript within 90 s')
        time.sleep(0.1)
    return text, time.monotonic() - start


def speech():
    inventory = backend.audio_inventory()
    check('microphones listed', inventory.answered and inventory.microphones, str(inventory.microphones))
    blackhole = next(m.name for m in inventory.microphones if 'BlackHole' in m.label)
    audio = record(blackhole)
    try:
        text, seconds = recognize(audio, backend.engine_options({}))
        check('sentence recorded and recognized', 'login page' in text.lower(), f'{seconds:.1f} s, {text!r}')
    finally:
        audio.close()
    # a chosen microphone that is gone must not fall back to another one
    audio = backend.Audio(backend.runtime_dir())
    try:
        audio.start('b64.bm8gc3VjaCBkZXZpY2U')
        time.sleep(1.5)
        audio.stop()
        check('missing microphone records nothing', not audio.size, f'{audio.size} bytes')
    except backend.VoiceError as exc:
        check('missing microphone records nothing', True, str(exc))
    finally:
        audio.close()


def whisper():
    """whisper.cpp's untrained test model: its words mean nothing, but the command has to run in the sandbox."""
    model = backend.WHISPER.resolve() / 'models/for-tests-ggml-tiny.bin'
    say = (OUT / 'sentence.wav').read_bytes()
    for prompt in (None, 'Whisptastic, TwinChoice'):
        command = backend.whisper_command('en', model=model, prompt=prompt)
        process = backend.spawn(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, error = process.communicate(say, timeout=90)
        check(f'whisper runs sandboxed, prompt {prompt is not None}', process.returncode == 0,
              error.decode('utf-8', 'replace')[-600:])


def denied(done):
    """Stopped by the sandbox, and not by anything else that fails a command."""
    return done.returncode != 0 and 'Operation not permitted' in done.stderr


def boxes():
    canary = HOME / 'canary.txt'
    canary.write_text('private words\n')
    engine = backend.WHISPER.resolve()
    model = next((SHARE / 'models').glob('*.bin')).resolve()
    probes = (('read the home folder', '/bin/cat', [str(canary)]),
              # a bare connection to an address: curl already fails in either box while it reads its TLS settings
              ('reach the network', '/usr/bin/nc', ['-v', '-z', '-G', '10', '1.1.1.1', '443']),
              ('write a file', '/usr/bin/touch', [str(HOME / 'written.txt')]))
    for title, program, args in probes:
        check(f'works outside a sandbox: {title}', run(program, *args).returncode == 0)
        boxed = run(*macos.sandbox('engine.sb', program, args,
                                   (('PROGRAM', program), ('ENGINE', engine), ('MODEL', model))))
        check(f'engine sandbox denies: {title}', denied(boxed), boxed.stderr.strip()[-200:])
        boxed = run(*macos.sandbox('recorder.sb', program, args, (('HOME', HOME), ('RECORDER', program))))
        check(f'recorder sandbox denies: {title}', denied(boxed), boxed.stderr.strip()[-200:])


def protections():
    runtime = backend.runtime_dir()
    check('runtime folder private', runtime.stat().st_mode & 0o077 == 0, str(runtime))
    with backend.anonymous_file(runtime) as file:
        file.write(b'x' * 100)
        view = backend.reopen(file.fileno())
        check('nameless file readable again', os.read(view, 200) == b'x' * 100 and os.fstat(view).st_nlink == 0)
        os.close(view)
    load = f'import sys, time; sys.path.insert(0, {str(SHARE)!r}); import backend; '
    ready = 'print("ready", flush=True); time.sleep(120)'
    # the unprotected process is the control: without it a debugger that never attaches would pass
    check('debugger attaches to an unprotected process', 'stopped' in debugger(load + ready))
    text = debugger(load + 'backend.disable_core_dumps(); ' + ready)
    check('debugger attach refused', 'stopped' not in text, ' '.join(text.split())[-200:])


def debugger(code):
    child = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE)
    try:
        child.stdout.readline()
        done = run('/usr/bin/lldb', '--batch', '-o', f'process attach --pid {child.pid}', '-o', 'detach')
        return done.stdout + done.stderr
    finally:
        child.kill()
        child.wait()


def cues():
    player = sound.Player()
    for name in sound.MAC_FILES:
        player.child = None  # no main loop here to run the player's own child watch
        started = player.play(name)
        check(f'cue sound plays: {name}', started and player.child.wait(timeout=30) == 0, str(sound.path(name)))


def desktop():
    words = 'Grüße "quoted" $(not run) 👋'
    check('clipboard keeps the text', macos.copy_text(words) and macos.pasted_text() == words, repr(macos.pasted_text()))
    command, options = macos.notification('Title\nbody "with quotes"')
    check('notification command runs', subprocess.run(command, timeout=30, **options).returncode == 0)


for part in (window, speech, whisper, boxes, protections, cues, desktop):
    section(part)
print(f'{len(failures)} failed: {", ".join(failures)}' if failures else 'all passed')
sys.exit(bool(failures))
