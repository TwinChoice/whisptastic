// Copyright (C) 2026 TwinChoice
// SPDX-License-Identifier: GPL-3.0-or-later
import { spawn } from 'node:child_process';
import { closeSync, constants, fstatSync, openSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

// same limit as bridge.MAX_REPLY: 96 KiB of text (backend.MAX_TEXT), each " or \ escaped to two bytes
const MAX_REPLY = 2 * 96 * 1024 + 1024;
const MAX_SETTINGS = 64 * 1024; // same limit as i18n.MAX_SETTINGS
const SHORTCUT = 'ctrl+alt+v';
// Without key event types a held Esc reads as one press after another, the first repeat after the keyboard's delay
// (500 to 600 ms by default). Unless the release was reported, an Esc therefore counts only after this long without one.
const ESC_PAUSE_MS = 1000;
// settings.json "dictation_key": one more key, Ctrl+Space when missing, none when "". Same rules as hotkey.py.
const DEFAULT_KEY = 'ctrl+space';
const MODIFIERS = ['ctrl', 'shift', 'alt', 'super'];
const BLOCKED = new Set(['ctrl+c', 'ctrl+d', 'ctrl+z', 'ctrl+s', 'ctrl+q', 'ctrl+g', 'ctrl+x', 'ctrl+i', 'ctrl+j', 'ctrl+m',
  'ctrl+h', 'ctrl+alt+v']);
// Interface language: settings.json "ui_language" (auto/de/en), auto follows this process's locale.
const TEXT = {
  en: {
    desc: (k) => `Local dictation as a draft (${k})`, help: 'Local dictation',
    usage: (c) => `Usage: /${c} [de|en|auto]`, busy: 'Dictation needs an idle session.',
    cancelled: 'Dictation cancelled.', invalidReply: 'Dictation failed. Nothing inserted.',
    unavailable: 'Dictation window not available.', ended: 'Dictation ended. Nothing inserted.',
    failed: 'Dictation window failed.', empty: 'Dictation was empty.',
    changed: 'Not inserted yet. Use dictation again to insert the text.', inserted: 'Inserted, not sent.',
    conflict: (c) => `Shortcut taken. Use /${c}.`,
  },
  de: {
    desc: (k) => `Lokales Diktat als Entwurf (${k})`, help: 'Lokales Diktat',
    usage: (c) => `Verwendung: /${c} [de|en|auto]`, busy: 'Diktat benötigt eine freie Sitzung.',
    cancelled: 'Diktat abgebrochen.', invalidReply: 'Diktat fehlgeschlagen. Nichts eingefügt.',
    unavailable: 'Diktatfenster nicht verfügbar.', ended: 'Diktat beendet. Nichts eingefügt.',
    failed: 'Diktatfenster fehlgeschlagen.', empty: 'Diktat war leer.',
    changed: 'Noch nicht eingefügt. Diktat erneut auslösen, dann kommt der Text.', inserted: 'Eingefügt, nicht gesendet.',
    conflict: (c) => `Kürzel belegt. /${c} nutzen.`,
  },
};

// Same rules as i18n.read_small: only a regular file up to MAX_SETTINGS counts, else null. A pipe in its place would
// block the start of Pi or OMP, so the file is opened without blocking and a pipe is never read.
function readSmall(path) {
  let fd;
  try {
    fd = openSync(path, constants.O_RDONLY | constants.O_NONBLOCK);
    const info = fstatSync(fd);
    return info.isFile() && info.size <= MAX_SETTINGS ? readFileSync(fd, 'utf8') : null;
  } catch {
    return null;
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

function uiLanguage() {
  const saved = settings().ui_language;
  if (saved === 'de' || saved === 'en') return saved;
  // Same order as i18n.system_language(): environment, then the Plasma and system locale files.
  const candidates = [process.env.LANGUAGE, process.env.LC_ALL, process.env.LC_MESSAGES, process.env.LANG];
  for (const [file, keys] of [[join(homedir(), '.config/plasma-localerc'), ['LANGUAGE=', 'LANG=']],
    [join(homedir(), '.config/locale.conf'), ['LANG=']], ['/etc/locale.conf', ['LANG=']], ['/etc/default/locale', ['LANG=']]]) {
    const lines = (readSmall(file) ?? '').split('\n').slice(0, 50);
    for (const key of keys) {
      for (const line of lines.filter((l) => l.startsWith(key))) candidates.push(line.split('=')[1].trim().replace(/"/g, ''));
    }
  }
  const locale = candidates.map((v) => (v || '').split(':')[0])
    .find((v) => v && !/^(C|POSIX)([._]|$)/i.test(v)) || '';
  return locale.toLowerCase().startsWith('de') ? 'de' : 'en';
}

const T = () => TEXT[uiLanguage()];

export function settings(path = join(homedir(), '.config/whisptastic/settings.json')) {
  try {
    const data = JSON.parse(readSmall(path) ?? '{}');
    return data && typeof data === 'object' && !Array.isArray(data) ? data : {};
  } catch {
    return {};
  }
}

export function validKey(name) {
  if (typeof name !== 'string' || name.length > 40 || !/^((ctrl|shift|alt|super)\+)*([a-z0-9]|space)$/.test(name)) {
    return false;
  }
  const mods = name.split('+').slice(0, -1);
  const ordered = [...mods].sort((a, b) => MODIFIERS.indexOf(a) - MODIFIERS.indexOf(b));
  return new Set(mods).size === mods.length && ordered.join() === mods.join()
    && mods.some((m) => m !== 'shift') && !reserved(mods, name.split('+').at(-1));
}

// Same rule as hotkey.reserved: legacy terminals drop Shift from Ctrl+Shift+letter, and Alt plus the bytes of Tab,
// Enter or Backspace is a key people type.
function reserved(mods, key) {
  const name = (keep) => [...mods.filter(keep), key].join('+');
  return BLOCKED.has(name(() => true)) || BLOCKED.has(name((m) => m !== 'shift'))
    || (mods.includes('alt') && BLOCKED.has(name((m) => m !== 'alt' && m !== 'shift')));
}

export function dictationKeys(data = settings()) {
  const value = data.dictation_key ?? DEFAULT_KEY;
  const extra = value === '' ? null : validKey(value) ? value : DEFAULT_KEY;
  return extra ? [SHORTCUT, extra] : [SHORTCUT];
}

function keyLabel(name, de) {
  const words = { ctrl: de ? 'Strg' : 'Ctrl', shift: 'Shift', alt: 'Alt', super: 'Meta' };
  return name.split('+').map((p) => words[p] ?? (p === 'space' ? (de ? 'Leertaste' : 'Space') : p.toUpperCase()))
    .join('+');
}

// Survives session switches and extension reloads (/new, /resume, /reload), which load this module again.
const HELD = Symbol.for('whisptastic.held');

export function registerVoice(pi, host, matchesKey, truncateToWidth, command = 'voice') {
  let cancelActive;
  let disposed = false;
  // Finished texts that could not go in, kept in this process's memory only until the next use inserts them.
  const held = (globalThis[HELD] ??= new Map());
  pi.on('session_shutdown', () => {
    disposed = true;
    cancelActive?.();
  });

  async function dictate(language, ctx) {
    if (disposed || ctx.mode !== 'tui') return;
    if (!['de', 'en', 'auto'].includes(language)) {
      ctx.ui.notify(T().usage(command), 'warning');
      return;
    }
    if (cancelActive || !ctx.isIdle() || ctx.hasPendingMessages()) {
      ctx.ui.notify(T().busy, 'warning');
      return;
    }
    if (held.has(command)) {
      const text = held.get(command);
      held.delete(command);
      return insert(ctx, ctx.ui.getEditorText(), text);
    }
    // Preserve an existing draft; don't replace it if an outside action changed it.
    const draft = ctx.ui.getEditorText();
    const session = ctx.sessionManager.getSessionId();
    const leaf = ctx.sessionManager.getLeafId();
    const reply = await ctx.ui.custom((_tui, _theme, _keys, done) => {
      const home = homedir();
      const env = { HOME: home, PATH: '/usr/bin', LANG: 'C.UTF-8',
        XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR, WAYLAND_DISPLAY: process.env.WAYLAND_DISPLAY,
        XDG_ACTIVATION_TOKEN: process.env.XDG_ACTIVATION_TOKEN };
      const child = spawn(join(home, '.local/bin/whisptastic'), ['--host', host, '--language', language], {
        cwd: '/', env, stdio: ['pipe', 'pipe', 'ignore'],
      });
      let finished = false;
      let rejected;
      let escaped = false;
      let escAt = -Infinity;
      let killTimer;
      let bytes = 0;
      const chunks = [];
      const finish = (result) => {
        if (finished) return;
        finished = true;
        clearTimeout(killTimer);
        cancelActive = undefined;
        child.stdin.destroy();
        chunks.length = 0;
        done(result);
      };
      const reject = (notice) => {
        if (rejected || finished) return;
        rejected = { notice };
        child.stdin.destroy();
        child.kill();
        killTimer = setTimeout(() => child.kill('SIGKILL'), 1200);
        killTimer.unref();
      };
      cancelActive = () => reject(T().cancelled);
      child.stdin.on('error', () => {});
      child.stdout.on('data', (chunk) => {
        if (finished || rejected) return;
        bytes += chunk.length;
        if (bytes > MAX_REPLY) reject(T().invalidReply);
        else chunks.push(chunk);
      });
      child.once('error', () => reject(T().unavailable));
      child.once('close', (code) => {
        if (finished) return;
        if (rejected) return finish(rejected);
        if (code !== 0) return finish({ notice: code !== 1 ? T().failed : escaped ? T().cancelled : T().ended });
        try {
          const { version, text } = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
          if (version !== 1 || typeof text !== 'string' || !text.trim() ||
              /[\p{Cc}\p{Cf}]/u.test(text) || /^[\s]*[!/#]/u.test(text)) throw new Error();
          finish({ text });
        } catch {
          finish({ notice: T().empty });
        }
      });
      return {
        render: (width) => [truncateToWidth(T().help, width)],
        wantsKeyRelease: true, // pi-tui keeps releases from a component that does not ask
        handleInput: (key) => {
          if (matchesKey(key, 'ctrl+c')) return cancelActive?.();
          // The window decides, so a long recording takes a second press. A held key is one press.
          // The release of Esc (codepoint 27, event 3) is read from its bytes: OMP's matchesKey is false for it.
          if (/^\x1b\[27(:\d*)*;\d*:3(;[\d:]*)?u$/.test(key)) {
            escAt = -Infinity;
            return;
          }
          if (!matchesKey(key, 'escape') || /:2(;[\d:]*)?[u~]$/.test(key)) return;
          const now = performance.now();
          const held = now - escAt < ESC_PAUSE_MS;
          escAt = now;
          if (held) return;
          escaped = true;
          child.stdin.write('esc\n');
        },
        invalidate() {},
        dispose() { if (!finished) cancelActive?.(); },
      };
    });

    if (disposed || !reply) return;
    if ('notice' in reply) return ctx.ui.notify(reply.notice, 'info');
    if (ctx.sessionManager.getSessionId() !== session || ctx.sessionManager.getLeafId() !== leaf ||
        !ctx.isIdle() || ctx.hasPendingMessages() || ctx.ui.getEditorText() !== draft) {
      held.set(command, reply.text);
      ctx.ui.notify(T().changed, 'warning');
      return;
    }
    insert(ctx, draft, reply.text);
  }

  function insert(ctx, draft, text) {
    ctx.ui.setEditorText(draft.trim() ? `${draft.trimEnd()}\n\n${text}` : text); // Never submit or synthesize keys.
    ctx.ui.notify(T().inserted, 'info');
  }

  // Pi and OMP read their shortcuts once at start: a key changed in the settings needs a restart there.
  const keys = dictationKeys();
  const de = uiLanguage() === 'de';
  const desc = T().desc(keys.map((k) => keyLabel(k, de)).join(', '));
  pi.registerCommand(command, { description: desc, handler: (args, ctx) => dictate(args.trim() || 'auto', ctx) });
  for (const key of keys) {
    pi.registerShortcut(key, {
      description: desc,
      handler: (ctx) => {
        if (pi.getShortcutConflict?.(key)) {
          ctx.ui.notify(T().conflict(command), 'warning');
          return;
        }
        return dictate('auto', ctx);
      },
    });
  }
}
