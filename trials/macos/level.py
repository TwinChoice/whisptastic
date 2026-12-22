"""Seconds and loudest 100 ms (dBFS) of a raw 16 kHz mono s16 file."""
import array
import math
import sys

samples = array.array('h', open(sys.argv[1], 'rb').read()[:])
loudest = max((math.sqrt(sum(v * v for v in samples[i:i + 1600]) / 1600) for i in range(0, len(samples), 1600)), default=0)
print(f'{len(samples) / 16000:.1f} s, loudest {20 * math.log10(loudest / 32768) if loudest else -100:.0f} dBFS')
