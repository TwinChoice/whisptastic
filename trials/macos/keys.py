"""Run inside Terminal.app: what reaches a program there. Usage: keys.py OUTFILE"""
import os
import select
import sys
import termios
import time
import tty

out = open(sys.argv[1], 'w', encoding='utf-8')
attrs = termios.tcgetattr(0)
tty.setraw(0)
try:
    # kitty keyboard protocol query, then device attributes (every terminal answers the second)
    os.write(1, b'\x1b[?u\x1b[c')
    seen = b''
    end = time.monotonic() + 2
    while time.monotonic() < end:
        if select.select([0], [], [], 0.1)[0]:
            seen += os.read(0, 1024)
    out.write(f'keyboard protocol query answered with {seen!r}\n')
    out.flush()
    open(sys.argv[1] + '.ready', 'w').close()
    end = time.monotonic() + 25
    while time.monotonic() < end:
        if select.select([0], [], [], 0.1)[0]:
            data = os.read(0, 1024)
            out.write(f'received {data!r}\n')
            out.flush()
            if data == b'q':
                break
finally:
    termios.tcsetattr(0, termios.TCSADRAIN, attrs)
    open(sys.argv[1] + '.done', 'w').close()
