# macOS trial

A throwaway trial, not macOS support: it runs the unchanged relay, editor adapter and dictation window on a hosted
Mac, with stand-ins (`mac.py`) for the calls that only Linux has. Nothing here is installed or used on Linux.

## Running it

It runs only on GitHub's hosted Macs, from a private repository: `assemble.sh DIR` puts the published source and this
trial into a checkout of it. A push to `run/mic-*`, `run/full-*` or `run/intel-*` starts one job; results return on a
`results/…` branch. macOS minutes count against the account's included minutes. Do not run the trial on a Mac you use:
it installs an audio driver with `sudo`, changes Terminal's settings and overwrites files in the home folder. The
scripts that do this stop outside GitHub Actions.

## What the trial found (hosted macOS 26.7)

These results hold for the published 1.16.0 source the runs used; the stand-ins do not fit later sources yet.

- Feasible. One spoken sentence reached Claude Code 2.1.341's input line unsent, through the relay, in a terminal.
- whisper.cpp v1.9.5 at the pinned commit builds on Apple chips (about 30 s) and Intel (about 75 s, without Metal).
- A virtual microphone records from the job's shell. Inside Terminal.app macOS first asks for permission.
- Build the engine without Metal: with it, recognition inside the sandbox took 12 to 18 s on an Apple chip
  and about 46 s on Intel; without it, 0.4 s and 1.2 s.
- GTK's default renderer showed the window after about 24 s, `GSK_RENDERER=cairo` after 0.8 s (virtual Mac).
- The window opens in front and drops behind Terminal once Terminal is used: GTK 4 cannot keep a window on top.
- Terminal.app sends Ctrl+Option+V as plain Ctrl+V unless "Use Option as Meta key" is on. It has no kitty keyboard
  protocol, so a single modifier key cannot be the dictation key there.

## What the stand-ins give up

| Linux | Trial | Lost |
| --- | --- | --- |
| PipeWire | AVAudioEngine (`recorder.swift`) | device choice and the no-fallback guarantee |
| Bubblewrap, engine | `sandbox-exec`, deny by default | own namespaces; file names and sizes stay readable; Apple marks it deprecated |
| Bubblewrap, recorder | `sandbox-exec`, allow by default | only network, writing and the home folder are denied |
| `O_TMPFILE` and `/proc` | create, unlink, feed by pipe | a name exists for a moment; audio is on disk, not in RAM |
| tmpfs runtime folder | private folder in `$TMPDIR` | pending text touches the disk |
| `PR_SET_DUMPABLE` | `PT_DENY_ATTACH` | covers debugger attach, which was refused |
