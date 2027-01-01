# Sicherheit und Datenschutz

[README](../../README.de.md) · [Einrichtung](einrichtung.md) · [Bedienung](bedienung.md) · [Modelle](modelle.md) · **Sicherheit** · [Fehlerhilfe](fehlerhilfe.md) · [Entwicklung](entwicklung.md)

Warum überhaupt lokal: Die Stimme ist ein biometrisches Merkmal und verrät mehr über dich als die Worte. Whisptastic
nimmt lokal auf und sendet den Entwurf nicht ab. Das Zielprogramm kann ihn speichern oder verarbeiten. Ein lokales Modell allein garantiert nicht, dass der Agent den Text lokal verarbeitet.

Sicherheitslücke gefunden? Siehe [SECURITY.md](../../SECURITY.md).

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="../assets/architecture-de-light.svg">
    <img alt="Whisptastic-Aufbau: GTK-4-Overlay, der Hintergrunddienst whisptasticd mit Offline-Bubblewrap-Sandboxen für pw-record und whisper.cpp, privater Socket oder Pipe und offizielle Entwurfsübergabe an Coding-Tools oder Vorschau" src="../assets/architecture-de-dark.svg" width="100%">
  </picture>
</div>

## Sandboxen (bubblewrap)

**Erkennung (whisper.cpp)**

- Eigener Netzwerk-, PID- und Benutzer-Namespace, `--new-session`.
- Kein Home-Ordner, kein Wayland, kein D-Bus, kein PipeWire.
- Lesbar: nur das Programm, seine Bibliotheken und das Modell. Whisper bekommt auch seine Optionsdatei sowie bash,
  das sein Ergebnis herauskopiert.
- Die Aufnahme kommt schreibgeschützt oder als Kopie durch eine Pipe an: Die Engine kann den Ton, den ein zweiter
  Versuch auf dem Prozessor erneut erkennt, nicht verändern.
- Mit Parakeet auf der Grafikkarte startet eine Engine in derselben Sandbox schon mit der Aufnahme. Bis zum Stopp bekommt
  sie nur Stille zum Aufwärmen, dann erkennt sie ein Stück und endet. Keine Engine dient einem zweiten Diktat.
- Mit Grafikkarte: nur der Render-Knoten (`/dev/dri/renderD*`, nie `card*`), der Ordner der Systembibliotheken, der
  Radeon-Treiber und der passende sysfs-Zweig. Der Render-Knoten ist als Gerät eingebunden, nicht schreibgeschützt; Bibliotheken, Treiberdaten und sysfs (einschließlich `/sys/dev/char`) sind schreibgeschützt. Shader-Cache aus. Kein beschreibbarer Pfad auf der Festplatte.

**Aufnahme (`pw-record`)**

- Kein Netzwerk, keine Geräte (`/dev/snd` fehlt). Einziger Weg nach draußen ist der lokale PipeWire-Socket.
- Lesbar: `pw-record`, bash, der Datenordner von PipeWire und der Ordner der Systembibliotheken, alles schreibgeschützt.
- Falls vorhanden, ist `libstdbuf` aus coreutils schreibgeschützt eingebunden, damit `pw-record` ungepuffert schreibt.

Der Ordner der Systembibliotheken ist der des Systemladers der Distribution: `/usr/lib64` (Fedora),
`/usr/lib/x86_64-linux-gnu` (Debian, Ubuntu) oder ganz `/usr/lib` (Arch). Alles darin ist öffentliche Systemsoftware und
nur lesbar.

**Grenzen**

- Dateigrößen-Limit je Helfer (`prlimit`): Aufnahme 15 min Audio plus 4 MiB, Erkennung 16 MiB.
- Watchdog: Aufnahme 15:02, Erkennung 600 s je Stück einer langen Aufnahme.
- Stirbt Whisptastic, sterben die Helfer mit (`--die-with-parent`).
- `/dev` und jedes tmpfs in einer Sandbox sind schreibgeschützt oder größenbegrenzt, ein Helfer kann darüber nicht den
  gemeinsamen Speicher füllen. Sein eigener Arbeitsspeicher (auch namenlose Dateien im Speicher) zählt zu seinem
  Prozess und endet mit ihm, spätestens beim Watchdog.
- Auf x86_64 und aarch64 laden beide Sandboxen zusätzlich einen seccomp-BPF-Filter, der die Schlüsselaufrufe des Kernels (`add_key`, `request_key`, `keyctl`),
  `socket(AF_ALG, ...)`, `socket(AF_VSOCK, ...)`, `io_uring_setup`, x32-Syscalls (auf x86_64) und nicht-native ABIs mit `EPERM` ablehnt. Ein Hilfsprogramm erreicht damit weder die Schlüssel
  deiner Anmeldung noch, unter WSL2, den vsock-Kanal von Hyper-V zu Windows. Auf anderen Prozessoren gibt es keinen Filter, und unter WSL2 startet das Diktat dort nicht.

**macOS (experimentell)**

- macOS hat kein Bubblewrap und keinen tmpfs-Laufzeitordner. `install-macos.sh` kompiliert einen kleinen Swift-Rekorder (`mac/recorder.swift`) und startet ihn sowie `whisper.cpp` unter `sandbox-exec` (`mac/engine.sb` nach dem Prinzip „standardmäßig verbieten“, `mac/recorder.sb` nach „standardmäßig erlauben“ mit Verbot von Netzwerk, Schreiben und Lesen im Home-Ordner). Aufnahmen, wartende Texte und Agenten-Entwürfe liegen im privaten temporären Ordner auf der Festplatte (`CS_DARWIN_USER_TEMP_DIR`, Rechte 0700), und eigenständige Kopien nutzen einfaches `pbcopy` ohne Geheimnis-Markierung. Der Prozessspeicher schützt sich mit `PT_DENY_ATTACH`. Der genaue Vergleich mit Linux steht in [mac/README.md](../../mac/README.md) (englisch).

## Was wo bleibt

- **Netzwerk und Abschottung.** `install.sh` lädt whisper.cpp von GitHub und Modelle von Hugging Face. Wie bei
  jedem Download sehen diese Anbieter deine IP-Adresse. Aufnahme und Erkennung laufen ohne Netzwerk; Agent, Geräteabfrage und Tonwiedergabe liegen außerhalb dieser Sandboxen.
- **Audio, Diagnose, Transkript** nutzen namenlose `0600`-Dateien (`O_TMPFILE`) in `$XDG_RUNTIME_DIR`, also im
  Arbeitsspeicher (tmpfs). Whisper schreibt außerdem kurz eine benannte Ergebnisdatei in sein privates Sandbox-tmpfs. Solange eine lange Aufnahme mit einem Parakeet-Modell oder einem Whisper-Modell auf der Grafikkarte läuft, liegen Kopien ihrer fertigen
  Stücke und deren Texte zusätzlich in namenlosen Dateien im Speicher und im Speicher von Whisptastic. Wie jeder Speicher kann er im Swap landen, wenn dein System auf die Platte auslagert. Spätestens mit dem Prozessende sind sie weg. Keine Logs mit Transkripten. Aider führt im Projektordner einen eigenen
  Eingabe- und Chatverlauf (`.aider.input.history`, `.aider.chat.history.md`), diktierter Text eingeschlossen, wie
  getippter. Aiders `--input-history-file` und `--chat-history-file` legen fest, wo sie landen.
- **Diktierdienst.** `whisptasticd.py` besitzt das eine Diktat des Rechners: Er nimmt auf und erkennt, führt die Fenster
  der Relay-Starter und hält jeden fertigen Text, bis sein Empfänger ihn bestätigt. Das erste Diktat oder der erste
  Relay-Text startet ihn, und zehn Minuten nach der letzten Nutzung beendet er sich. Er lauscht an
  `$XDG_RUNTIME_DIR/whisptastic.sock` in dem Ordner, den nur dein Benutzer betreten kann (unter Linux prüft er auch, wer
  sich verbindet), und schreibt weder Text noch Audio auf die Platte. Wie die Dateien und Geräte deiner Sitzung steht der
  Socket jedem Programm offen, das unter deinem Benutzer läuft: Ein solches Programm kann ein Diktat starten, so wie es
  auch selbst das Mikrofon aufnehmen könnte. Der Dienst übernimmt von einem Client weder ein Programm noch einen Ordner.
  Ein Update erreicht einen laufenden Dienst erst, wenn keine Agenten-Sitzung mehr mit ihm verbunden ist. Bis dahin
  behält er seine alten Programmdateien. Auch eine Agenten-Sitzung von vor dem Update startet den Dienst der aktiven
  Version, nie den ihrer eigenen.
- Bei den acht Relay-Startern (Claude Code, Codex, OpenCode, Aider, Antigravity, Grok Build, `pi-voice` und `omp-voice`): Zwischen Diktatende und Editor-Aufruf
  des Agenten wartet der fertige Text im Arbeitsspeicher des Dienstes. Der Editor nimmt ihn nur an, solange das Relay ihn
  übergibt, höchstens 8 s nach der ersten Editor-Taste des Relays (Strg+G, in OpenCode Strg+Alt+G, in Aider Strg+X
  Strg+E), angehaltene Zeit nicht mitgerechnet. Bei Codex wiederholt das Relay die Taste gegebenenfalls innerhalb dieser
  Zeit. Eine wiederholte Taste, die nicht mehr gebraucht wird, lässt den Entwurf unverändert, wenn sie höchstens 30 s
  nach dem vorherigen Editorlauf gelesen wird. Das Relay merkt sich jedes Strg+G, das du selbst tippst, damit deine Taste
  nicht als Wiederholung zählt. Nach dem Übergabefenster öffnet deine eigene Editor-Taste deinen normalen Editor, und nur
  die nächste Diktiertaste bietet den Text erneut an, bis zu 10 Minuten lang. Das begrenzt das erneute Anbieten, nicht die
  Speicherung. Gelöscht wird er, wenn der Editor bestätigt hat, dass der Entwurf ihn enthält, und sobald das Relay endet
  oder beendet wird. Er geht verloren, wenn der Dienst hart beendet wird; das Fenster behält dann die Kopie.
- **Pi und OMP.** Ihre Erweiterung behält einen Text, den sie nicht einfügen konnte, bis zur nächsten Nutzung des
  Diktats im Speicher des Agenten. Wie anderer Prozessspeicher kann er im Swap oder Ruhezustandsabbild landen.
- **Letztes Diktat erneut.** Neben dem Dienst hält das Relay den zuletzt fertigen Text im eigenen Prozessspeicher, damit
  das Fenster ihn noch einmal anbieten kann (Taste R). Bei erneuter Übergabe geht er wie ein neues Diktat an den Dienst, aber nicht in ein Log, eine
  Benachrichtigung oder eine Zustandszeile ans Fenster und verwirft ihn, wenn das Relay endet. Wie jeder Prozessspeicher kann er im Swap landen, wenn dein System
  auslagert. Das Fenster erfährt nur, dass ein Text da ist, nicht was darin steht.
- **Tastenbrücke um Herdr.** `whisptastic-agent herdr` (einfaches `herdr` mit Shell-Integration) startet Herdr auf
  einem privaten Pseudo-Terminal. Alles, was du in Herdr tippst, geht durch sie. Sie speichert und schreibt nichts davon,
  startet kein Diktat und ändert nur eines: Die rechte <kbd>Strg</kbd> wird auf dem Weg zu Herdr zu F25.
- **Dienst für die rechte Strg** (optional, installierst nur du mit `sudo … right-ctrl-service install`). Er liest die
  Tastaturen unter `/dev/input` und sieht damit jede Taste, auch Passwörter. Darum ist er ein eigenes Programm, das sonst
  nichts kann, und darum muss niemand in die Gruppe `input`, was die Tastaturen allen deinen Programmen öffnen würde. Der Dienst braucht systemd, die Gruppe `input` und eine aktive lokale Sitzung auf seat0.
  - Heraus kommt ein Byte je Ereignis: Die rechte <kbd>Strg</kbd> wurde allein gedrückt, eine andere Taste wurde gedrückt, während
    sie gehalten war (nicht welche, einmal je Druck), die rechte <kbd>Strg</kbd> wurde losgelassen. Über andere Tasten sagt er
    nichts. Jede virtuelle Tastatur eines Programms zählt für sich: Wer darauf die rechte <kbd>Strg</kbd> tippt, erfährt nicht,
    wann du echte Tasten drückst.
  - Er bewahrt nichts auf. Eine zugelassene Verbindung kann die Tastaturen öffnen, auch eine Statusprüfung. Beim Halten kann ein Relay nach einem Fokuswechsel verbunden bleiben. Zwei Sekunden nach der letzten Trennung schließt der Dienst die Tastaturen.
  - systemd startet ihn als eigenen Benutzer in der Gruppe `input`, ohne Netzwerk und ohne den Systembus. Er sieht keinen
    Home-Ordner und keinen anderen Prozess, liest keine Geräte außer Eingabegeräten, kann keine Tastendrücke erzeugen und
    nur in den Ordner seines Sockets schreiben (`/run/whisptastic-keys`), der mit ihm verschwindet.
  - Er antwortet nur dem Benutzer, dessen Sitzung auf dem Bildschirm ist, bei jedem Ereignis neu geprüft. Jedes Programm
    dieses Benutzers kann ihn fragen und erfährt dieselben drei Dinge.
  - Er läuft aus einer Kopie, die nur root ändern kann (`/usr/local/lib/whisptastic/keyservice.py`), nicht aus deinem
    Home-Ordner.
- **Relay.** Die `*-voice`-Starter starten den Agenten auf einem privaten Pseudo-Terminal. Das Relay sieht
  jede Taste, die du dort tippst, wie jedes Terminal und jeder Multiplexer. Es speichert nichts Getipptes, schreibt nichts davon
  auf die Platte und reagiert nur auf die Diktiertasten (<kbd>Strg+Leertaste</kbd> als Voreinstellung oder deine gewählte Zusatztaste, <kbd>Strg+Alt+V</kbd> als Reserve sowie – in
  Terminals mit bestätigtem Kitty-Tastaturprotokoll bei eingeschaltetem Diktieren mit rechter Strg – <kbd>Rechte Strg</kbd>
  allein). Solange ein vom Agenten geöffneter Editor läuft, geht die Zusatztaste an diesen Editor und <kbd>Strg+Alt+V</kbd> öffnet weiter Whisptastic. Für <kbd>Rechte Strg</kbd> allein bittet das Relay das Terminal vorübergehend zusätzlich zu den Flags des Agenten um
  die Kitty-Tastatur-Flags 2, 8 und 16, übersetzt jede andere Taste zurück in das, was der Agent erbeten hat, und gibt
  beim Beenden, bei <kbd>Strg+Z</kbd> oder beim Abschalten die Flags des Agenten zurück. Solange es auf die rechte <kbd>Strg</kbd> hört, schaltet
  es in diesen Terminals und in denen, die der Dienst für die rechte Strg bedient, außerdem Fokusmeldungen ein (beim
  Beenden wieder aus). Meldet eine solche, dass der Fokus innerhalb von 0,1 s nach dem Verlust zurück ist, egal ob das
  Relay oder der Agent die Meldungen eingeschaltet hat, und ist `DISPLAY` außerhalb von SSH gesetzt, fragt das Relay
  diesen X-Server, ob er XWayland ist, und wenn ja, welches Fenster die Tastatur hat, und sonst nichts. Die einzige
  Taste, die es selbst erzeugt, ist die Editor-Taste des Agenten, und nur nach einem fertigen Diktat. Solange dein eigener Editor aus dieser Taste offen ist, meldet er das dem
  Diktierdienst, und das Relay wartet mit seiner Taste, bis dieser Editor zu ist. So landet
  die Taste nie in nano oder vim. Bei Aider wartet es außerdem, solange Aider antwortet (sein Terminal ist im
  Zeilenmodus), ein Programm ausführt (`/run`, `/test`, ein Lint) oder eine Ja/Nein-Frage stellt (die zuletzt
  ausgegebene Zeile enthält `(Y)es/(N)o`). So landet die Taste nie in diesem Programm oder in der Antwort. Der Editor
  füllt nur eine Datei, deren Name zum Entwurf des Agenten passt (`<13 Ziffern>.md` bei OpenCode, `tmpXXXXXXXX.md` bei
  Aider, `antigravity-prompt-<Ziffern>.txt` oder `jetski-prompt-<Ziffern>.txt` bei Antigravity CLI,
  `pi-editor-XXXXXX/prompt.md` bei Pi, `omp-editor-<16 Hex-Ziffern>.omp.md` oder `.md` bei OMP, `grok-prompt-<UUID>.md` bei Grok Build), im privaten Ordner der Sitzung. Jede andere Datei öffnet er unverändert in
  deinem normalen Editor. Eine Einfüge-Startmarke zählt nur, solange der Agent Bracketed Paste eingeschaltet hat,
  eingefügter Text kann den Tastenfilter also nicht abschalten. Eine Grenze bleibt: Über SSH oder in tmux kann <kbd>Esc</kbd> mit
  sofort folgendem <kbd>Strg+V</kbd> dieselben Bytes ergeben wie <kbd>Strg+Alt+V</kbd> und Whisptastic öffnen.
- **Tastenhinweis** (`~/.local/state/whisptastic/key-notice`, `0600`, Ordner 0700, folgt keinem symbolischen Link): eine
  Zeile pro Terminalart, die den Hinweis schon bekam, dass sie die Zusatztaste nicht senden kann, höchstens 64 Zeilen.
  Darin stehen Terminalnamen wie `vte+tmux`, nichts Getipptes. `whisptastic --key-test` zeigt vom Angekommenen nur
  druckbare Zeichen, Escape-Sequenzen erreichen deinen Bildschirm nie.
- `whisptastic-agent claude`, `opencode-voice`, `aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` und `grok-voice` setzen `TMPDIR` auf einen privaten Ordner im selben Speicher,
  weil der Agent dort seine Entwurfsdatei ablegt. Programme, die der Agent startet, erben ihn. Für das zusätzliche Editor-Kürzel braucht OpenCode eine ergänzbare `OPENCODE_CLI_CONFIG_CONTENT`. `opencode-voice` startet
  OpenCode normalerweise mit einem privaten Server (`--standalone`), der mit der Sitzung endet, außer wenn bereits ein Server vorgegeben ist. Im Standalone-Modus behält OpenCodes Hintergrunddienst
  weder diesen Ordner noch die Umgebung des Relays. `$XDG_RUNTIME_DIR` ist klein (meist 10 % des RAM), ein Build mit
  sehr großen temporären Dateien kann ihn füllen. Für so einen Auftrag `TMPDIR=/tmp` vor den Befehl setzen.
- **Wörterbuch** (`~/.config/whisptastic/dictionary.txt`, `0600`, atomar geschrieben). Gelesen wird nur eine normale
  Datei bis 64 KiB, ohne symbolischen Links zu folgen, und Zeilen mit Steuer- oder unsichtbaren Formatzeichen werden
  ignoriert. Ersetzungen laufen vor der Prüfung, die ein führendes `/`, `!` oder `#` zu reinem Diktattext macht, ein
  Eintrag kann den Agenten also nie einen Befehl ausführen lassen. Der Whisper-Hinweis geht in einer namenlosen Datei in
  die Erkennungs-Sandbox, ohne Shell. Er steht in keiner Befehlszeile, andere Nutzer desselben Rechners sehen ihn also
  nicht in der Prozessliste (`/proc/<pid>/cmdline`). Keine Geheimnisse ins Wörterbuch.
- **Desktop-Prüfung** in den Einstellungen: Um vor einer belegten Taste zu warnen, fragt Whisptastic KDE (`gdbus`,
  kglobalaccel) oder GNOME (`gsettings`), welches Kürzel sie nutzt. Nur lesend, höchstens 2 s, nichts wird geändert.
- Das Diktierfenster und das Relay markieren sich als „not dumpable“ und schalten Core-Dumps ab. Andere Programme
  können ihren Speicher und ihre Dateien nicht über `/proc` lesen, und ein Absturz schreibt keinen Prozessspeicher auf
  die Platte. Das Relay tut dies erst nach dem Start des Agenten, sodass der Agent selbst unberührt bleibt. Auch über
  Aufnahme und Erkennung in ihrer Sandbox schreibt das System keinen Absturzbericht. Bei einem harten Core-Dump-Limit
  von 0 lässt sich das nicht einstellen: Das System-Journal kann dann Befehlszeilen, Umgebung, offene Dateinamen und
  Einhängepunkte erfassen. Darin stehen weder Wörter aus dem Wörterbuch noch gesprochener Text.
- Der Live-Pegel nutzt die laufende Aufnahme. Der getrennte Mikrofontest startet eine eigene Aufnahme.
- **Fensterzustand** (whisptastic-agent claude, codex-voice, opencode-voice, aider-voice, agy-voice, pi-voice, omp-voice, grok-voice): Das Relay meldet dem Fenster, wenn ein
  letztes Diktat bereitliegt (`{"state":"again"}`), reicht vor der Übergabe Terminal-Ereignisse für die rechte <kbd>Strg</kbd> und
  <kbd>Esc</kbd> weiter (`rctrl_tap`, `rctrl_release`, `rctrl_pause`) und meldet nach der Textzeile, wie die Übergabe läuft, als JSON-Zeilen auf
  dessen stdin (`{"state":"late"}`). Endet der Agent, meldet das Relay das (`{"state":"agent_gone"}`). Das Fenster nimmt nur zwölf bekannte Zustände und zwei Gründe an, höchstens
  256 Byte pro Zeile und 4 KiB pro Lesen; alles andere wird verworfen, Terminal-Tastenzeilen werden nach der Übergabe
  und Übergabezustände davor ignoriert.
  Den Agentennamen, den es zeigt, kennt es aus seinem eigenen `--host`, nie aus diesen Zeilen. Das Relay schreibt, ohne
  zu blockieren: Ein Fenster, das nicht liest, gilt als geschlossen, dann übernimmt eine Desktop-Meldung. Das Fenster
  läuft in eigener Sitzung, <kbd>Strg+Z</kbd> im Agenten kann es also nicht mit gehaltener Mikrofon-Sperre anhalten; Sperre und
  Mikrofon gibt es ab, sobald der Text draußen ist. Bevor das Relay anhält (<kbd>Strg+Z</kbd>) oder endet, schließt es das
  Fenster, wartet, bis es weg ist, und beendet eines, das 1,2 s lang hängt, hart. Ein Fenster, das offen bleibt, weil der Agent
  beendet ist, lässt es stehen. Ein Fenster, das hängt, während das Relay
  weiterläuft, kann bis dahin weiter aufnehmen, ebenso eines, dessen Relay in diesem Moment hart beendet wird, aber
  höchstens etwa 15 Minuten lang. Ein hart beendetes oder abgestürztes Relay zählt wie ein beendeter Agent: Das Fenster
  bleibt, wenn es eine Aufnahme oder einen Text hat, und eine Aufnahme im Freihandbetrieb läuft mit offenem Mikrofon
  weiter, bis du sie beendest oder verwirfst, höchstens etwa 15 Minuten lang.
- **Bereites Fenster:** Nach einem Diktat startet das Relay einen Fensterprozess für das nächste (`voice.py --spare`). Bis
  zur Diktiertaste zeigt er nichts auf dem Bildschirm, öffnet kein Mikrofon und hält keine Sperre, kein Audio und keinen
  Text. Der Tastendruck schickt ihm eine Zeile (`open`, `tap` oder `hold`), er antwortet mit einem Byte, bevor er die
  Diktat-Sperre nimmt. Haben sich seit seinem Start eine Programmdatei, die Einstellungen oder eine Datei in
  `~/.config/gtk-4.0` (außer in verlinkten Unterordnern) geändert, beendet ihn das Relay hart, ohne ihm die Zeile zu
  schicken. Hat sich die Sprache des Desktops geändert, endet er von selbst ohne Antwort. In beiden Fällen, und wenn innerhalb von 0,2 s keine Antwort kommt,
  ist er weg, bevor das Relay ein neues Fenster startet. Er dient einem Diktat und endet mit dem Relay (auch wenn dieses
  hart beendet wird) oder nach 10 Minuten.
- **Fehlerton:** Unter Linux spielt `/usr/bin/pw-play` eine von drei mitgelieferten `.oga`-Dateien, außerhalb von bubblewrap. Es
  bekommt einen festen Pfad, gebildet nur aus den drei bekannten Auswahlen (nie aus Text in `settings.json`), keine
  Shell, `/` als Arbeitsordner, aus der Umgebung nur `XDG_RUNTIME_DIR` und `PIPEWIRE_RUNTIME_DIR` und keine
  Nutzerdaten. Der Prozess ist nicht vom Netzwerk abgeschottet. Unter macOS spielt `/usr/bin/afplay` über dieselbe feste
  Tabelle die Systemtöne von macOS (`Tink.aiff`, `Basso.aiff`, `Sosumi.aiff`).
- **Übergabe** an den Agenten über eine private Pipe als JSON `{"version":1,"text":"…"}` (oder
  `{"version":1,"again":true}`, um das letzte Diktat des Relays erneut anzufordern). Pi und OMP fügen sie mit
  `ctx.ui.setEditorText()` ein. Bei den Terminal-Agenten reicht der Diktat-Dienst sie über seinen
  privaten Socket weiter in ihre Datei für den externen Editor. Abschicken ist immer deine Taste.
- Während des Diktats und der aktiven Übergabe filtert das Relay <kbd>Enter</kbd> außerhalb eingefügter Blöcke. Beim Warten auf Aider oder deinen eigenen Editor reicht es <kbd>Enter</kbd> durch. Andere Tasten kommen wie gewohnt an. `agent-editor`, `codex-editor` und `draft-editor` verwerfen zusätzlich Tasten, die während der
  Übergabe selbst ankommen (`tcflush`).
- **Lokale Daten:** Einstellungen (bei beschädigten Einstellungen auch eine Sicherung), die Antwort zur Shell-Integration, Startdateipfade und Installationsprotokolle bleiben auf der Platte.
- Gerätenamen erscheinen ohne Steuer- und Bidi-Zeichen. Ein Gerätename kann also keinen Text umsortieren oder
  verstecken. Ähnlich aussehende Namen sind weiter möglich.
- Herdrs `agent.prompt` und `pane.send_text` schreiben Text **und <kbd>Enter</kbd>**, ohne den Sitzungszustand zu prüfen.
  Whisptastic nutzt sie nicht.
- Claude Codes eingebautes `/voice` lädt Audio hoch ([Anthropic-Doku](https://code.claude.com/docs/en/voice-dictation)).
  Whisptastic nutzt es nicht.

## Akzeptierte Restrisiken

- Das Diktatfenster schreibt seine Textzeile blockierend ans Relay. Ein Text über dem Pipe-Puffer (64 KiB), während das
  Relay von außen angehalten ist (SIGSTOP, nicht <kbd>Strg+Z</kbd>, das schließt das Fenster vorher), friert das Fenster ein, bis
  das Relay weiterläuft; dann reagiert auch × wieder.
- Über den PipeWire-Socket erreicht die Aufnahme das ganze Audiosystem. PipeWire läuft im Legacy-Zugriffsmodus, und das
  einzuschränken würde jedes Programm treffen.
- Programme desselben Benutzers liegen innerhalb der Vertrauensgrenze. Helferprozesse sind nach `exec` wieder
  „dumpable“. Ihre Audio-Dateideskriptoren wären für solche Programme über `/proc/<pid>/fd` lesbar.
- **Claude Code, OpenCode, Aider, Antigravity, Grok Build, `pi-voice` und `omp-voice`** nutzen eine Entwurfsdatei mit Namen. Sie liegt in einem privaten Ordner (0700)
  im Arbeitsspeicher und wird beim Schließen gelöscht. Solange ein weiterlaufendes Programm des Agenten noch die Sperre
  des Ordners hält (`flock`), bleiben der Ordner und der Text darin liegen. Solche Ordner und die einer abgestürzten
  Sitzung räumen die Starter bei einem späteren Start weg, sobald kein Prozess mehr die Sperre hält. OpenCode benennt die Datei nach der Uhrzeit, das ist
  vorhersagbar, aber nur du kannst in den Ordner schreiben.
- **Aider:** Zwischen der Prüfung des Relays, ob Aider an seiner Eingabezeile wartet, und der Editor-Taste vergehen
  wenige Millisekunden. Startet Aider genau dann ein Programm oder stellt eine Frage, erreicht die Taste diese. In einem
  Programm tut sie, was <kbd>Strg+X</kbd> <kbd>Strg+E</kbd> dort tut (bash öffnet deinen normalen Editor für die aktuelle Zeile), der diktierte
  Text landet nie in einer anderen Datei. Aiders Ja/Nein-Fragen erkennt das Relay an ihrem Text `(Y)es/(N)o`: Eine Frage
  in anderer Form, etwa aus einer späteren Aider-Version, bekäme den Text als Antwort. Abgeschickt wird nichts, <kbd>Enter</kbd>
  bleibt deine Taste.
- **Codex** bestimmt den Ort seiner Entwurfsdatei selbst: `$CODEX_HOME/editor/.tmpXXXXXX.md` (codex-cli 0.165.x; standardmäßig `~/.codex/editor/`) oder
  `<Projekt>/.codex/editor/.tmpXXXXXX.md` (codex-cli 0.177.x), Projektordner von `codex-editor` auf 0700 verengt (nie einer, zu dem ein Link im Projekt führt), Datei 0600,
  **auf der Festplatte**. Der Starter kann den Home-Entwurfsordner anlegen oder seine Rechte auf 0700 setzen. Sie enthält deinen bisherigen Entwurf und den diktierten Text nur für den Moment der Übergabe,
  oder solange dein eigener Editor nach deinem eigenen <kbd>Strg+G</kbd> offen ist. Danach löscht Codex die Datei. Stürzt Codex ab, kann
  sie liegen bleiben. Auf Copy-on-Write- oder Journaling-Dateisystemen können gelöschte Daten auf der Platte
  bleiben, bis sie überschrieben werden. Wenn dir das wichtig ist: Festplattenverschlüsselung. Audio landet nie dort,
  nur der Text.
- Grafikzugriff vergrößert die Angriffsfläche um den amdgpu-Kerneltreiber. Kernel und Mesa aktuell halten.
- Endet der Agent während des Diktats, kann das aktive Fenster nach der Erkennung automatisch kopieren. Ohne Fokus oder bei bereits wartendem Text nutze **Alles kopieren**. Den kopierten Text stellt Whisptastic selbst bereit, deshalb kann er beim Prozessende verschwinden. Die Hinweise unter „Ohne Agent“ gelten auch für dieses Fenster.
- Ohne Agent: Text in der Vorschau markieren setzt die Wayland-Primärauswahl. Der Zwischenablage-Verlauf von Plasma
  speichert sie nur, wenn das in seinen Einstellungen an ist, ab Werk ist es aus. In Plasma 6.8 heißt die Einstellung
  **Im Verlauf speichern: Mit dem Mauszeiger oder der Tastatur ausgewählter Text**, in Versionen wie 6.2 auf Englisch
  **Text selection: Always save in history**. Ist sie an, nimm den Kopieren-Knopf, ohne etwas zu markieren.
- Ohne Agent: Eine Kopie bleibt in der Zwischenablage, bis etwas anderes kopiert wird oder du dich abmeldest, auch nachdem
  sich das Fenster geschlossen hat. So lange kann jedes Programm sie lesen, das die Zwischenablage lesen kann, und der
  Text bleibt im Arbeitsspeicher von Whisptastic, das dafür ohne Fenster, Mikrofon und Sperre weiterläuft.
- Ohne Agent: Der Zwischenablage-Verlauf von Plasma (Klipper) überspringt eine Kopie aus Whisptastic ab Plasma 6.2, der
  Text kommt also weder in den Verlauf noch in dessen Datei auf der Festplatte. Getestet ist das mit Plasma 6.8.4, für die
  anderen Versionen folgt es aus ihrem Quellcode. Es läuft über eine Markierung, die Klipper für seine eigenen Kopien
  nutzt, ein späteres Plasma könnte das ändern.
- Ohne Agent: Plasma vor 6.2 (etwa 5.27 in Ubuntu 24.04) und andere Zwischenablage-Manager können den kopierten Text in
  ihrem Verlauf und auf der Festplatte behalten, auch nachdem du etwas anderes kopiert hast. Dasselbe gilt auf jedem
  Plasma für Texte, die du mit Whisptastic 1.17.0 oder älter kopiert hast. Der Passwort-Hinweis von KDE hilft dort nicht,
  weil GTK ihn leer übergibt. So entfernst du einen solchen Text unter Plasma: Öffne den Zwischenablage-Verlauf (<kbd>Meta+V</kbd>
  oder das Symbol in der Leiste), leere den ganzen Verlauf und melde dich ab. Bis dahin kann der Text noch in
  `~/.local/share/klipper/` liegen. Einträge mit Stern bleiben beim Leeren stehen, entferne sie vorher einzeln.
- Ohne Agent: Ein fertiger Text bleibt im Arbeitsspeicher des Vorschaufensters, bis du es schließt. Whisptastic selbst
  schreibt ihn nie auf die Festplatte, aber wie jeder Speicher kann er im Swap oder im Speicherabbild des Ruhezustands
  landen, und nach dem Kopieren kann ihn ein Zwischenablage-Manager auf die Festplatte schreiben. Nach 5 Minuten ohne
  Kopieren verdeckt das Fenster den Text und hebt die Markierung auf, ein Mittelklick fügt dann nichts mehr ein. Beim
  Schließen hebt es die Markierung ebenfalls auf. Das Verdecken schützt vor einem Blick auf den unbeaufsichtigten
  Bildschirm, nicht vor jemandem, der den entsperrten Rechner benutzt: Ein Klick zeigt den Text wieder.
- Die App prüft bei jedem Start die Größe eines Modells. Die SHA256 prüft nur `install.sh` (400 MB bei jedem Diktat zu
  hashen wäre langsam). Wer in `~/.local/share/whisptastic/models/` (oder das frühere `~/.local/src/whisper.cpp/models/`)
  schreiben kann, könnte eine gleich große Datei unterschieben. Der Ordner gehört nur deinem Benutzer.
- **Installation des Dienstes für die rechte <kbd>Strg</kbd> (`sudo`).** `sudo … right-ctrl-service install` (auch wenn `status`
  zu einem Update auffordert) kopiert `keyservice.py` und `whisptastic-keys.service` aus deinem für deinen Benutzer
  beschreibbaren Whisptastic-Ordner in Systemordner von root (`/usr/local/lib/whisptastic/` und
  `/etc/systemd/system/`) und startet die Unit neu. Ein schädliches Programm, das bereits als dein Benutzer läuft
  (was innerhalb der Vertrauensgrenze liegt und `sudo` auch auf anderen Wegen ausnutzen könnte), könnte diese
  Quelldateien vorher verändern, sodass dein `sudo`-Aufruf sie in root-eigene Dateien übernimmt. Ein
  Distributionspaket würde kein Kopieren aus einem Benutzerordner brauchen, bedeutet aber deutlich mehr
  Paketierungsarbeit; prüfe die Dateien in diesem Ordner vor einem `sudo`-Aufruf, wenn du Manipulationen vermutest.
