# Review checklist

Review the exact commit and its recorded checks, not just the diff.

- Does the change meet the requested behavior without unnecessary changes?
- Are recordings, transcripts, credentials and personal information protected?
- Can installation, downloads or releases execute untrusted input or bypass verification?
- Are audio, keyboard, clipboard, windows and notifications isolated during tests?
- Are errors, cancellation and recovery handled without losing user data?
- Do tests exercise the requested behavior without weakened assertions or hidden skips?
- Does the full sandbox gate pass, and is user-visible behavior supported by direct evidence?
- Are documentation, accessibility and translations consistent with the change?
- Record concrete findings, missing evidence and any real-device checks still needed.
