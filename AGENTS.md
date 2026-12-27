# Whisptastic

Whisptastic is a Linux voice-dictation app. Keep recordings, transcripts and user data private.

- Read CONTRIBUTING.md and the relevant code before changing behavior. The maintainer decides what ships.
- Run all tests and app previews in the isolated sandbox described in `.claude/skills/verify/SKILL.md`.
- Never use the real desktop, sound server, microphone, clipboard or keyboard for verification.
- Run `scripts/check.sh` for the full local gate; use the verify skill for targeted checks and proof.
- Do not weaken tests to make a change pass. Preserve acceptance tests unless the maintainer approves changes.
- Check installer, model and release changes for security, privacy and offline behavior.
- Do not download packages or models, publish, push, merge or change access without the required consent.
- Report what was tested, skipped or could not be verified, including real-device limitations.
- Keep comments useful and user-facing language clear. Update documentation made stale by a change.
