"""macOS trial: which of the Linux protections have a working stand-in. Each probe runs without and with it.
Usage: protect.py"""
import os
from pathlib import Path
import subprocess
import sys

import mac

if os.environ.get('GITHUB_ACTIONS') != 'true':
    raise SystemExit('This trial runs only on a hosted GitHub Mac.')

backend = mac.apply()
HOME = Path.home()
canary = HOME / 'canary.txt'
canary.write_text('private words\n')
model = (backend.MODELS / backend.PREFERRED_MODELS[0]).resolve()
engine = backend.WHISPER.resolve()


def outcome(command):
    done = subprocess.run(command, capture_output=True, timeout=60)
    error = done.stderr.decode('utf-8', 'replace').strip().splitlines()
    return f'exit {done.returncode}' + (f' ({error[-1][:120]})' if done.returncode and error else '')


probes = [
    ('read a file in the home folder', '/bin/cat', [str(canary)]),
    ('reach the network', '/usr/bin/curl', ['-sS', '-m', '10', '-o', '/dev/null', 'https://github.com']),
    ('write a file', '/usr/bin/touch', [str(HOME / 'written.txt')]),
    ('allowed: read the model', '/usr/bin/head', ['-c', '4', str(model)]),
]
for title, program, args in probes:
    plain = outcome([program, *args])
    boxed = outcome(mac.sandbox(program, *args, params=(('ENGINE', engine), ('MODEL', model))))
    print(f'engine sandbox | {title} | without: {plain} | inside: {boxed}')
for title, program, args in probes[:3]:
    boxed = outcome(['/usr/bin/sandbox-exec', '-D', f'HOME={HOME}', '-f', str(mac.HERE / 'recorder.sb'), program, *args])
    print(f'recorder sandbox | {title} | inside: {boxed}')

print(f'O_TMPFILE exists: {hasattr(os, "O_TMPFILE")}; /proc exists: {os.path.exists("/proc")}')
folder = Path(os.environ.get('TMPDIR', '/tmp')) / 'audio-probe'
folder.mkdir(mode=0o700, exist_ok=True)
with mac.anonymous_file(folder) as audio:
    audio.write(b'x' * 32000)
    print(f'unlinked audio file | names in its folder while open: {os.listdir(folder)} | size {os.fstat(audio.fileno()).st_size}')
print('temporary folder is on:', subprocess.check_output(['/bin/df', str(folder)], text=True).splitlines()[-1].split()[0])
print('swap:', subprocess.check_output(['/usr/sbin/sysctl', '-n', 'vm.swapusage'], text=True).strip())

# Another program of the same user attaching a debugger to read memory: the job prctl(PR_SET_DUMPABLE) does on Linux.
for title, harden in (('plain process', ''), ('after PT_DENY_ATTACH', 'mac.disable_core_dumps();')):
    child = subprocess.Popen([sys.executable, '-c', f'import sys,time; sys.path.insert(0,{str(mac.HERE)!r}); import mac;'
                              f'mac.apply(); {harden} print("ready", flush=True); time.sleep(120)'], stdout=subprocess.PIPE)
    child.stdout.readline()
    try:
        done = subprocess.run(['/usr/bin/lldb', '--batch', '-o', f'process attach --pid {child.pid}', '-o', 'detach'],
                              capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        text = ' '.join((done.stdout + done.stderr).split())
        print(f'debugger attach | {title} | {"attached" if "stopped" in text else "refused"} | {text[-200:]}')
    except subprocess.TimeoutExpired:
        print(f'debugger attach | {title} | no answer within 90 s')
    child.kill()
    child.wait()
