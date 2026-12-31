# Legacy installer fixtures

`herdr-voice-v1.6.2.tar.gz` contains every file the v1.6.2 installer copied into its program folder, byte-identical
to the `v1.6.2` tag. The archive is used in disposable installer sandboxes and does not run the old installer.

The two SVG files in `v1.4.0/` are the unmodified symbolic icons installed by that release.

`v1.13.2/claude-editor` is the unmodified Claude editor adapter that release installed into the program folder, before
it was renamed to `agent-editor`.

# Terminal recordings

`terminals/*.rec` is what each terminal or multiplexer sent the relay in a real run in a closed container, with times,
and what came of it. The format is described in `test_voice.TerminalRecordingTests`. Do not edit the bytes or write
new files by hand: record a new run. `herdr-bridge.rec` is the relay around Herdr; it ends after the tap, since each
later gain of focus repeats tens of kilobytes of colour queries. The recording includes one spurious Shift+F25
when a read ended inside colour 242. The replay expects exactly the recorded bytes except for that pause.
