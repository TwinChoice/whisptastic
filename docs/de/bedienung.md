# Bedienung

[README](../../README.de.md) · [Einrichtung](einrichtung.md) · **Bedienung** · [Modelle](modelle.md) · [Sicherheit](sicherheit.md) · [Fehlerhilfe](fehlerhilfe.md) · [Entwicklung](entwicklung.md)

## Ansichten

Whisptastic schwebt als Overlay-Ebene über dem Chat (`gtk4-layer-shell`, getestet unter KDE Plasma und Sway, andere Layer-Shell-Desktops
wie Hyprland ungetestet), ohne Eintrag in der Taskleiste. Sonst – etwa unter GNOME, unter WSL2 (WSLg,
standardmäßig mit `GSK_RENDERER=cairo`) und unter macOS – öffnet sich ein normales Fenster mit derselben Oberfläche.

- **Standard**: großer Timer, Live-Punkt, Welle, eine Zustandszeile, Fußzeile mit nur den Tasten, die gerade wirken, Aufnahme/Pause- und Fertig-Knopf.
- **Mini**: eine kompakte Leiste mit Timer, Welle, Aufnahme/Pause und Fertig.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="../screenshots/mini-de-light.png">
    <img alt="Whisptastic Mini-Ansicht" src="../screenshots/mini-de-dark.png" width="460">
  </picture>
</p>

Bei einem Fehler oder einer Warnung (stummes Mikro, Ersatz-Mikro, Zeit fast um, Rückfrage) wechselt Whisptastic von
selbst in die Standard-Ansicht. Hell und dunkel folgen dem System, auch während das Fenster offen ist (GTK 4.20 oder neuer).

**Verschieben:** irgendeine freie Stelle greifen und ziehen. Die Position wird gespeichert und bleibt zwischen den
Leisten.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="../screenshots/studio-de-light.png">
    <img alt="Whisptastic-Standardfenster während der Aufnahme mit Timer, Live-Wellenform, aktiven Tasten in der Fußzeile sowie Aufnahme- und Fertig-Knopf" src="../screenshots/studio-de-dark.png" width="480">
  </picture>
</p>

## Tasten

| Taste | Macht |
| --- | --- |
| <kbd>Space</kbd> | hängt vom Space-Modus ab (unten), reagiert beim Drücken |
| <kbd>Rechte Strg</kbd> | im bereiten Fenster ohne vorherige Abschnitte: kurzes Tippen (< 250 ms) startet freihändig, der nächste einzelne Tipp beendet und erkennt beim Loslassen; Kürzel wie <kbd>Strg+C</kbd> lassen die Aufnahme weiterlaufen; Halten ab 250 ms nimmt bis zum Loslassen auf und erkennt einmal lokal (in den Einstellungen abschaltbar). Im Terminal eines Agenten, der mit einem Starter läuft, öffnet die rechte <kbd>Strg</kbd> allein das Fenster und nimmt genauso auf, siehe [einrichtung.md](einrichtung.md#rechte-strg-im-terminal) |
| <kbd>Enter</kbd> | startet freihändig, oder beendet und erkennt den Text |
| <kbd>Rücktaste</kbd> | verwirft die Aufnahme, auch während der Erkennung. Ab 30 s Audio: zweimal innerhalb von 2,5 s drücken |
| <kbd>M</kbd> | nächster Space-Modus |
| <kbd>P</kbd> | Standard ↔ Mini (auch der Bild-im-Bild-Knopf, in Mini der Pfeile-Knopf) |
| <kbd>S</kbd> | Einstellungen (nur bei ausgeschaltetem Mikro) |
| <kbd>R</kbd> | letztes Diktat erneut einfügen (nur Terminal-Agenten, siehe unten) |
| <kbd>Esc</kbd> | schließen und verwerfen. Ab 30 s Audio, auch während der Erkennung und solange ein fertiger Text in der Vorschau nicht vollständig kopiert ist: zweimal innerhalb von 2,5 s drücken (bei <kbd>Esc</kbd> in einem Pi- oder OMP-Terminal, das kein Loslassen meldet, mindestens 1 s Abstand lassen). Der ×-Knopf fragt genauso |

Der Mikrofon-Chip oben öffnet ein Menü mit allen Mikrofonen. Umschalten geht zwischen zwei Aufnahmen.

### Space-Modi

In den Einstellungen (<kbd>S</kbd>) oder mit <kbd>M</kbd> gewählt und gespeichert. Die Fußzeile des Fensters nennt, was <kbd>Space</kbd> gerade tut; das
**i** neben der Space-Einstellung zeigt alle Tasten des Fensters.

- **Space pausiert** (Standard): <kbd>Space</kbd> startet, <kbd>Space</kbd> pausiert, <kbd>Space</kbd> macht weiter. Nur <kbd>Enter</kbd> erkennt den Text.
- **Space beendet**: <kbd>Space</kbd> startet, das zweite <kbd>Space</kbd> beendet und erkennt den Text.
- **Space halten**: sprechen, solange <kbd>Space</kbd> gedrückt ist, Loslassen pausiert, <kbd>Enter</kbd> erkennt den Text.

## Im Alltag

- Der Live-Punkt pulsiert, sobald wirklich Ton ankommt, etwa 0,2 s nach dem Start. Ab dann sprechen.
- 0,4 s nach dem Öffnen werden Tasten ignoriert, damit ein <kbd>Space</kbd>, das noch ins Terminal getippt wird, nicht das Mikro startet.
- Wechsel in ein anderes Fenster: Aufnahme und Erkennung laufen weiter, der Entwurf kommt trotzdem an. Im Modus
  **Space halten** sowie bei rechter <kbd>Strg</kbd> (Halten und Freihand) pausiert der Fensterwechsel ohne automatische Übergabe, damit das Mikrofon nicht unbemerkt offen bleibt.
- Höchstens **15 Minuten** pro Diktat. 1 Minute vorher kommt ein Hinweis. Bei 15:00 pausiert Whisptastic, <kbd>Enter</kbd> erkennt den
  Text. Pausierte Aufnahmen laufen nicht ab.
- Eine Aufnahme über etwa einer halben Minute wird Stück für Stück erkannt, an Sprechpausen geschnitten. Am Stück würde
  das Standardmodell bei langen Aufnahmen ganze Sätze auslassen und viel mehr Speicher brauchen. Auch so kann die
  Erkennung vereinzelt einen Satz überspringen: In einem Test über 15 Minuten mit Computerstimme fehlte 1 von 194
  Sätzen. Mit einem Whisper-Modell kann eine längere Pause mit lautem oder ungleichmäßigem Geräusch wie Tippen Wörter
  einfügen, die niemand gesagt hat, etwa „Thank you.“ Ein kaum hörbares kurzes letztes Stück kann übersprungen werden.
  Lies ein langes Diktat deshalb durch, bevor du es abschickst.
  Wird ein sehr leiser Teil übersprungen, sagt das Fenster Bescheid; geht der Text an einen Agenten, auch eine
  Desktop-Benachrichtigung.
- Mit den Parakeet-Modellen und mit Whisper-Modellen auf der Grafikkarte werden fertige Stücke schon während der Aufnahme
  erkannt, nach einer langen Aufnahme wartest du also nur noch auf das letzte. Ein Stück, das beim Stopp gerade erkannt
  wird, wird erst fertig erkannt; scheitert das oder dauert es zu lange, wird es noch einmal erkannt. Zu lange heißt mit
  Parakeet mehr als 15 Sekunden auf der Grafikkarte oder eine Minute auf dem Prozessor, und länger als jedes frühere
  Stück. Mit Whisper heißt es mehr als 2 Minuten ab dem Beginn des Stücks; den Rest übernimmt dann der Prozessor.
  Scheitert mit Parakeet ein Stück während der Aufnahme oder ändern sich inzwischen Einstellungen, wird die ganze
  Aufnahme ohne Meldung nach dem Stopp erkannt; kommt es nicht nach, nur der Rest.
- Auf dem Prozessor beginnen Whisper-Modelle erst nach dem Stopp, weil sie langsamer sein können, als du sprichst. Auf der
  Grafikkarte belegen Whisper Small und Turbo beim Erkennen 850 bis 1000 MB Grafikspeicher, den eine integrierte Grafik
  vom selben Arbeitsspeicher nimmt. Sind weniger als 2 GB Arbeitsspeicher verfügbar, beginnt kein Stück vorzeitig; unter
  1 GB endet ein laufendes Stück und der Rest dieses Durchgangs wartet auf den Stopp. Nach einer Pause können wieder
  Stücke vorzeitig beginnen, sobald wieder mindestens 2 GB verfügbar sind. Sobald ein Stück scheitert oder mehr als
  2 Minuten dauert, beginnt in dieser Aufnahme kein weiteres vorzeitig; bereits vorher fertige Stücke zählen weiter,
  außer das Ergebnis selbst war ungültig oder Einstellungen ändern sich.
- Mit einem Parakeet-Modell auf der Grafikkarte lädt eine Erkennung schon beim Start der Aufnahme und wartet auf den
  Stopp, kurze Diktate sind dadurch schneller fertig. Sie belegt etwa 120 MB Arbeitsspeicher und 500 bis 900 MB
  Grafikspeicher, den eine integrierte Grafik vom selben Arbeitsspeicher nimmt. Sie endet nach einer Minute Pause,
  startet nicht, wenn weniger als 2 GB Arbeitsspeicher verfügbar sind, und endet unter 1 GB. Ist sie nicht bereit oder
  scheitert sie, startet nach dem Stopp eine neue; antwortet sie eine Minute lang nicht, übernimmt der Prozessor. Beides
  ohne Meldung.
- Fällt das Mikrofon aus (Gerät abgezogen, PipeWire neu gestartet, Signal weg), schlägt die Erkennung fehl oder geht
  sonst etwas schief, während Audio da ist, pausiert das Fenster und behält das Aufgenommene. <kbd>Enter</kbd> verarbeitet es, nach einem Fehlschlag auch erneut; <kbd>Esc</kbd> oder
  <kbd>⌫</kbd> verwirft es.
- Nach 2 s fast ohne Signal (unter −72 dBFS) sagt Whisptastic Bescheid: „Kein Signal · Mikrofon stumm?“ (stumm oder Verstärkung auf null).
- Doppeltippen oder Doppelklicken startet eine Aufnahme: Ein Stopp binnen 0,4 s nach einem freihändigen Start (rechte
  <kbd>Strg</kbd>, <kbd>Space</kbd>, <kbd>Enter</kbd> oder Aufnahmeknopf) zählt nicht. Eine gehaltene Taste loszulassen beendet die Aufnahme immer.
- Antwortet PipeWire nicht sofort, steht im Fenster „Warte auf das Mikrofon“, und die Aufnahme beginnt mit der Antwort.
  Eine gehaltene Taste loslassen, irgendeine Taste oder den Aufnahmeknopf drücken oder das Fenster wechseln bricht den
  wartenden Start ab; binnen 0,4 s nach einem freihändigen Start tun das nur <kbd>Esc</kbd> und <kbd>⌫</kbd>, andere
  Tasten und der Knopf zählen dann nicht. Ohne Antwort endet er nach etwa 3 s mit „Kein Mikrofon gefunden“.
- Der Entwurf wird an Text angehängt, der schon im Eingabefeld steht, mit genau einer Leerzeile dazwischen.
- Endet oder stürzt ein Agent hinter einem Terminal-Starter ab, während du diktierst, bleibt das Fenster offen.
  <kbd>Enter</kbd> erkennt den Text und kopiert ihn in die Zwischenablage; hat das Fenster den Fokus nicht, drücke
  **Alles kopieren**. <kbd>Esc</kbd> verwirft wie gewohnt. Endet der Agent, nachdem du fertig warst und während das Fenster
  noch auf die Übernahme wartet, zeigt das Fenster den Text mit **Alles kopieren**. Nach einem Signal, das den Agenten
  beenden soll, wartet ein noch nicht angeforderter Text bis zu 10 s darauf, bevor ein weiterlaufender Agent ihn bekommt.
  Ein Fenster ohne Aufnahme schließt sich. Dasselbe gilt, wenn der Terminal-Starter selbst beendet wird oder abstürzt.
- Text, der mit `/`, `!` oder `#` anfangen würde, bekommt `Diktat: ` davor. So wird Diktiertes nie als Befehl ausgeführt.
- In `whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` und `grok-voice` bleibt das Fenster nach <kbd>Enter</kbd> offen, bis der
  Editor die Entwurfsdatei geschrieben hat (die sichtbare Anzeige im Zielprogramm hängt davon ab, dass das Ziel sie
  einliest): „Wird eingefügt …“ (meist Sekundenbruchteile), „Wartet auf <Agent>“, solange der Agent beschäftigt oder
  dein eigener Editor offen ist, nach 2 s ein neutraler Hinweis und nach 6 s ein rotes **Text nicht übernommen** mit dem
  Ausweg. Die Tastatur ist sofort wieder im Terminal, <kbd>Esc</kbd> erreicht das Fenster dann nicht mehr: mit × schließen (der Text
  kommt trotzdem). Bei einem roten Fehler schließt ein <kbd>Esc</kbd> den offenen Dialog im Agenten (etwa die Befehlsliste in
  OpenCode) und das Fenster; eingefügt wird nichts, die im Fehler genannte Diktiertaste fügt den Text ein. Ein Fehler
  schließt nach 30 s. In Aider öffnet <kbd>Strg+Leertaste</kbd> Whisptastic, statt ein einfaches Leerzeichen zu tippen; solange ein vom Agenten geöffneter Editor läuft, geht <kbd>Strg+Leertaste</kbd> an diesen Editor und <kbd>Strg+Alt+V</kbd> öffnet weiter Whisptastic.
- In Pi und OMP schließt das Fenster nach <kbd>Enter</kbd> sofort; die Erweiterung wartet dann das Prozessende ab, prüft, ob
  Sitzung und Eingabefeld unverändert sind (andernfalls behält sie den Text, und die
  nächste Diktat-Nutzung fügt ihn ein), fügt den Entwurf ohne Abschicken ein und bestätigt das Einfügen im Chat. <kbd>Esc</kbd> im Terminal tut, was <kbd>Esc</kbd> im Fenster tut, eine lange Aufnahme
  verlangt also einen zweiten Druck. Eine Ausnahme: Ein <kbd>Esc</kbd> in einem Pi- oder OMP-Terminal, das kein Loslassen
  meldet, zählt erst nach einer Sekunde ohne weiteres <kbd>Esc</kbd>, zwischen den beiden Drücken also mindestens 1 s
  Abstand lassen. <kbd>Strg+Z</kbd> im Agenten schließt das Fenster; eine noch laufende Aufnahme wird verworfen,
  ein fertiger Text kommt mit der nächsten Diktiertaste erneut.
- **Letztes Diktat erneut.** Das Relay der Terminal-Agenten hält den zuletzt diktierten Text in seinem Arbeitsspeicher
  (siehe [sicherheit.md](sicherheit.md)). Ging ein Diktat im Agenten schief (Entwurf verworfen, falsche Eingabe), das
  Fenster mit der Diktiertaste öffnen und vor jeder Aufnahme <kbd>R</kbd> drücken (oder den Pfeil-Knopf oben in der Standard-Ansicht): Derselbe Text
  kommt wieder in den Entwurf des Agenten, mit allen üblichen Warteregeln. Mit dem Ende der Sitzung ist er weg. Ohne die
  schwebende Ebene bietet das Fenster es nicht an.

## Einstellungen

Öffnen mit <kbd>S</kbd> oder dem Zahnrad. Änderungen gelten sofort und landen in `~/.config/whisptastic/settings.json`
(Rechte 600). Ungültige Werte werden ignoriert, dann gilt der Standard. Lässt sich die Datei selbst nicht lesen, etwa
nach einem Tippfehler von Hand, gelten die Standardwerte. Die nächste Änderung in der App hebt deine Datei daneben als
`settings.json.broken` auf und beginnt eine neue. Zeilen zeigen nur dann eine zweite Zeile, wenn es etwas zu sagen gibt, und **i** öffnet kurze Hilfekarten (darunter **Tasten im Fenster**).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="../screenshots/settings-de-light.png">
    <img alt="Whisptastic-Einstellungen" src="../screenshots/settings-de-dark.png" width="460">
  </picture>
</p>

| Feld | Werte | Standard |
| --- | --- | --- |
| `microphone` | `"auto"` oder ein PipeWire-Knotenname | `"auto"`, das Standard-Mikrofon des Systems |
| `model` | Dateiname aus dem Katalog, siehe [modelle.md](modelle.md) | `ggml-parakeet-tdt-0.6b-v3-q4_k.bin` |
| `gpu` | `true`, `false` | `true`, ohne passende Karte Rückfall auf den Prozessor |
| `threads` | 1 bis 64, begrenzt auf die nutzbaren physischen Kerne (ab 4 Einzelkern-Threads bleibt einer frei; 2 bei 1 Kern / 2 Threads, 3 bei 2 Kernen / 4 Threads) | `4`, auf dieselbe Grenze gekappt, nur ohne Grafikkarte genutzt |
| `space_mode` | `"pause"`, `"tap"`, `"hold"` | `"pause"` |
| `dictation_key` | Tastenname (`"ctrl+space"`, `"super+space"`, …) oder `""` für keine | `"ctrl+space"` (<kbd>Strg+Leertaste</kbd>, <kbd>Strg+Alt+V</kbd> geht immer) |
| `right_ctrl_dictation` | `true`, `false` | `true`, rechte <kbd>Strg</kbd> allein im aktiven Diktierfenster und im Terminal eines Agenten, der mit einem Starter läuft (Tippen oder Halten ab 250 ms) |
| `spoken_symbols` | `true`, `false` | `true`, wandelt gesprochene Zeichenwörter wie „Schrägstrich“ in `/` um |
| `start_view` | `"studio"` (Standard), `"pill"` (Mini) | `"studio"` |
| `placement` | `"top"`, `"center"`, `"bottom"`, `"last"` | `"last"`, wo du es zuletzt hingezogen hast |
| `position` | 0 bis 1, waagerechte Mitte als Anteil der Bildschirmbreite | `0.5` |
| `lift` | 0 bis 1, Abstand unten als Anteil der freien Höhe | 28 px über der Leiste |
| `ui_language` | `"auto"`, `"en"`, `"de"` | `"auto"`, folgt dem System |
| `error_sound` | `"off"`, `"bell"`, `"error"`, `"serious"` | `"serious"` (Fehler deutlich) |

Im Einstellungsfenster gibt es außerdem einen **Mikrotest**: eine Pegelanzeige in Ampelfarben. Grün passt, Gelb ist zu
leise, Rot heißt kein Signal oder Übersteuerung (ab −0,5 dBFS). Er endet nach 30 s oder beim Schließen. Nichts wird
gespeichert. Auf die Antwort von PipeWire wartet er höchstens 3 s, dann endet er mit „Kein Mikrofon gefunden“.
Das **i** neben der Modellliste erklärt jedes Modell. **Fehlerton** hat einen Abspielknopf. Er kommt nur, wenn etwas
schiefgeht: bei einer gescheiterten Aufnahme oder einem gescheiterten Diktat und wenn der Agent den Text nach einigen
Sekunden nicht übernommen hat (Quelle und Lizenz in [THIRD_PARTY.md](../../THIRD_PARTY.md)). Das Wörterbuch erklärt
sich mit dem **i** in seinem eigenen Fenster.

**Hardware** ist beim Öffnen zugeklappt; die Zeile zeigt die gewählte Hardware, Grafikkarte oder Prozessor.
Aufgeklappt schaltest du dort die Grafikkarte an oder aus und stellst die Prozessor-Threads ein. Die Liste
scrollt, so bleibt das Fenster kompakt.

## Mikrofone und Bluetooth

- Die Geräteliste kommt bei jedem Start frisch von PipeWire, in den Einstellungen alle 2 s. Gelesen werden nur
  Metadaten (`pw-dump`), kein Ton. Solange PipeWire nicht antwortet, zeigen Menü und Einstellungen die zuletzt
  genannten Mikrofone; eine Aufnahme verlässt sich nie darauf.
- Namen erscheinen wie in den Audioeinstellungen des Systems, mit Anschlussart, zum Beispiel `USB Microphone Analoges Stereo · USB`.
- **Automatisch** folgt dem Systemstandard (`default.audio.source`). Gibt es keinen, gewinnt das Gerät mit der höchsten
  Priorität.
- Fehlt ein fest gewähltes Gerät, nimmt Whisptastic den Systemstandard und sagt das neben dem Timer.
- **Bluetooth-Headsets** erscheinen, sobald sie ein Mikro anbieten (Profil Headset/HFP). Läuft nur das Musikprofil
  (A2DP), zeigen die Einstellungen, wie man umschaltet. Sperrt eine WirePlumber-Regel das Headset-Profil absichtlich,
  meldet Whisptastic „Mikrofon im System ausgeschaltet“ und nimmt ein anderes Mikro. Getestet mit einem Bluetooth-Headset.
