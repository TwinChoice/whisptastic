# Einrichtung

[README](../../README.de.md) · **Einrichtung** · [Bedienung](bedienung.md) · [Modelle](modelle.md) · [Sicherheit](sicherheit.md) · [Fehlerhilfe](fehlerhilfe.md) · [Entwicklung](entwicklung.md)

## Voraussetzungen und getestete Plattformen

| Bereich | Stand |
| --- | --- |
| **Architektur & Basis** | Linux `x86_64`, System-Python ab 3.12 (Debian 12 und Ubuntu 22.04 sind zu alt), Wayland-Sitzung, PipeWire, GTK 4, privates tmpfs-`$XDG_RUNTIME_DIR`, unprivilegiertes Bubblewrap. |
| **Fedora 44 (KDE Plasma 6, PipeWire 1.6)** | Auf echtem Desktop getestet, mit echtem Mikrofon und AMD-Grafikkarte (Mesa RADV, Vulkan). |
| **Debian 13, Ubuntu 24.04, Arch Linux** | Im Container getestet (Installer, Unit-Tests, Spracherkennung auf der CPU) und mit Diktaten in einer vollständigen Desktop-Sitzung in einer virtuellen Maschine mit virtuellem Mikrofon: Debian 13 und Ubuntu 24.04 mit GNOME, Arch Linux mit KDE Plasma und Sway. Noch nicht auf einem echten PC geprüft. |
| **Windows (WSL2)** | Experimentell, noch nicht auf einem echten Windows-PC getestet (nur in einer virtualisierten Windows-11-WSL2-Probe geprüft). Erst nach einem Test auf echter Hardware als unterstützt bezeichnet. |
| **macOS (Apple Silicon)** | Experimentell (M1 oder neuer; Intel-Macs werden nicht unterstützt). Nur auf GitHubs gehosteten Macs (macOS 26) geprüft, noch nie auf einem echten Mac. Siehe [macOS](#macos) und [mac/README.md](../../mac/README.md) (englisch). |
| **Andere `x86_64`-Distributionen** | Ungetestet. Linux auf ARM und X11 werden nicht unterstützt. |
| **Desktop-Overlay** | Schwebende Ebene (`gtk4-layer-shell`) auf **KDE Plasma 6** getestet, in einer virtuellen Maschine auch auf **Sway 1.12**; dort nehmen andere Fenster keine Tasten an, solange es offen ist. Unter **GNOME** öffnet es als normales Fenster. **Hyprland** ist ungetestet. |
| **GPU-Beschleunigung** | Optional. Genutzt werden nur **AMD**-Karten (Mesa RADV, Vulkan). Alles andere rechnet auf dem Prozessor. |

## Pakete

Fehlt ein Paket, zeigt der Installer den passenden Befehl für deine Distribution. Dieselben Listen hier:

**Fedora**

```sh
sudo dnf install python3-gobject gobject-introspection gtk4 gtk4-layer-shell bubblewrap pipewire-utils util-linux curl git cmake make gcc-c++ libnotify
sudo dnf install vulkan-headers vulkan-loader-devel glslc spirv-headers-devel mesa-vulkan-drivers  # AMD-Grafik, optional
```

**Debian, Ubuntu**

```sh
sudo apt update
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 bubblewrap pipewire-bin util-linux curl git cmake make g++ libnotify-bin
sudo apt install libgtk4-layer-shell0 gir1.2-gtk4layershell-1.0  # schwebende Ebene, ab Debian 13, nicht in Ubuntu 24.04
sudo apt install libvulkan-dev glslc spirv-headers mesa-vulkan-drivers  # AMD-Grafik, optional
```

**Arch Linux**

```sh
sudo pacman -S --needed python-gobject python-cairo gtk4 gtk4-layer-shell bubblewrap pipewire pipewire-audio util-linux curl git cmake make gcc libnotify
sudo pacman -S --needed vulkan-headers vulkan-icd-loader shaderc spirv-headers vulkan-radeon  # AMD-Grafik, optional
```

Nur für die Integrationstests: `espeak-ng` und `ffmpeg`.

Andere Distributionen sind ungetestet. `install.sh` prüft Befehle und Dateien statt Paketnamen, daher können
entsprechende Bibliotheken dort funktionieren.

**Datenschutz:** Whisptastic nimmt lokal auf und sendet den Entwurf nicht ab. Das Zielprogramm kann ihn speichern oder
verarbeiten. Details dazu, was im Speicher bleibt, was auf Platte landet und was die Zielprogramme behalten, stehen in
[Sicherheit und Datenschutz](sicherheit.md).

## Windows (WSL2)

Whisptastic lässt sich in **WSL2** unter Windows 11 mit dem Linux-Installer und der Bubblewrap-Sandbox betreiben, gilt aber **noch nicht als für Windows unterstützt**: Es wurde bislang nur in einer virtualisierten Windows-11-WSL2-Umgebung erprobt, noch nie auf einem echten Windows-PC.

**Voraussetzungen**

- Windows 11 mit aktuellem WSL2 und WSLg (`wsl --update`).
- Eine WSL2-Linux-Distribution mit Python ab 3.12 (z. B. Ubuntu 24.04 oder neuer) und aktiviertem systemd in `/etc/wsl.conf`.
- **Windows Terminal 1.25 oder neuer** für <kbd>Rechte Strg</kbd>. In älteren Versionen (einschließlich dem mitgelieferten 1.18) löst <kbd>Rechte Strg</kbd> nichts aus; <kbd>Strg+Alt+V</kbd> öffnet das Fenster auch dort.

**Einrichtung**

Führe den [einen Befehl](#ein-befehl) oder `./install.sh` aus einem Quellcode-Klon in deiner WSL2-Distribution aus. Der Installer erkennt WSL2, bietet nach deiner Bestätigung an, `~/.config/pipewire/pipewire.conf.d/60-wslg-microphone.conf` anzulegen (verbindet WSLgs `/mnt/wslg/PulseServer` als `wslg_microphone` mit PipeWire), startet PipeWire und WirePlumber neu und prüft, ob ein Mikrofon in PipeWire ankommt.

**Grenzen**

- **Nur Agenten innerhalb von WSL2** werden erreicht. Native Windows-Agenten außerhalb von WSL2 gehören nicht dazu.
- **Geschwindigkeit und Darstellung:** Unter WSL2 setzt Whisptastic standardmäßig `GSK_RENDERER=cairo` und `OMP_WAIT_POLICY=passive`, um Software-GL- und Spin-Wait-Last zu verringern. Die Erkennung läuft auf dem Prozessor.
- **Sandbox:** Zusätzlich zu den Bubblewrap-Namespaces laden beide Sandboxen (unter Linux wie unter WSL2) einen seccomp-Filter, der die Schlüsselaufrufe des Kernels (`add_key`, `request_key`, `keyctl`), `socket(AF_ALG, ...)`, `socket(AF_VSOCK, ...)`, `io_uring_setup`, x32-Syscalls (auf x86_64) und nicht-native ABIs mit `EPERM` ablehnt, um den Zugriff auf die Schlüssel deiner Anmeldung und den Hyper-V-vsock-Zugriff auf den Windows-Host zu blockieren.
- **Erstes Halten nach Kaltstart:** In der virtualisierten WSL2-Probe öffnete das erste Halten von <kbd>Rechte Strg</kbd> nach einem Kaltstart das Fenster früher pausiert und nahm nichts auf. Windows meldete einen Druck auf <kbd>Linke Strg</kbd>, den niemand gemacht hatte; Whisptastic beachtet ihn dort jetzt nicht mehr. Nach diesem ersten Diktat kann Windows <kbd>Linke Strg</kbd> noch für gehalten halten, sodass Buchstaben als Tastenkürzel wirken: <kbd>Linke Strg</kbd> einmal antippen.

**Noch nicht auf einem echten Windows-PC getestet**

- Echte Mikrofone (eingebaut, USB, Bluetooth) und die Windows-Mikrofonfreigabe.
- Echte Erkennungsgeschwindigkeit auf echter Hardware und Grafikkarten-Beschleunigung.
- Echte Tastaturen, deutsches Layout und <kbd>AltGr</kbd>.
- Ob Windows auch dort beim ersten Halten von <kbd>Rechte Strg</kbd> nach einem Kaltstart einen Druck auf <kbd>Linke Strg</kbd> erfindet wie in der virtualisierten Probe und die Taste danach für gehalten hält.
- Windows Home, verwaltete Firmenrechner, mehrere Monitore, skalierte Bildschirme, Ruhezustand und Zuklappen.

## macOS

Für **Apple-Silicon-Macs (M1 oder neuer)** gibt es einen experimentellen macOS-Installer, der bislang nur auf GitHubs gehosteten Macs (macOS 26) geprüft wurde und noch nie auf einem echten Mac. Intel-Macs werden nicht unterstützt (`install-macos.sh` bricht vor Homebrew ab, weil Homebrew für Intel keine vorgefertigten GTK-4-Pakete mehr anbietet).

Voraussetzungen sind [Homebrew](https://brew.sh) und die Xcode Command Line Tools (`xcode-select --install`). Installation aus einem Klon des Repositories:

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install-macos.sh
```

`./install-macos.sh --check` meldet, was fehlt, ohne etwas zu ändern; `./install-macos.sh --uninstall` entfernt Programmdateien, Starter, Erweiterungen, Engine und Modelle (die Einstellungen in `~/.config/whisptastic` bleiben liegen).

Bei der ersten Aufnahme fragt macOS, ob dein Terminal das Mikrofon nutzen darf. Die Diktiertaste ist <kbd>Control</kbd>+<kbd>Option</kbd>+<kbd>V</kbd> (in Terminal unter Einstellungen › Profile › Tastatur „Wahltaste als Meta-Taste verwenden“ einschalten). Die Erkennung läuft ohne Metal auf dem Prozessor, und Sandbox, temporäre Ablage sowie Zwischenablage (`sandbox-exec`, privater temporärer Ordner auf Platte, einfaches `pbcopy`) sind schwächer als unter Linux; rechte <kbd>Strg</kbd> allein und Shell-Integration gibt es dort nicht. Alle Details stehen in [mac/README.md](../../mac/README.md) (englisch).

## Ein Befehl

Für Linux und WSL2 (unter macOS [`./install-macos.sh`](#macos) nutzen):

```sh
curl -fsSL https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh | bash
```

`get-whisptastic.sh` gehört zu einem Release: Es nennt dessen Version, Größe und SHA-256, verweigert root und eine
neuere installierte Version, entpackt in einen privaten Ordner unter `~/.cache/whisptastic`, den es danach entfernt,
schaut nie in den Ordner, in dem du den Befehl getippt hast, und startet `install.sh`. Ein halb abgebrochener Download
führt nichts aus. Optionen von `install.sh` gibst du hinter `bash -s --` an, zum Beispiel
`... | bash -s -- --shell-integration`. Herkunft prüfen und vorher lesen (die Prüfung braucht die GitHub-CLI `gh`):

```sh
curl -fsSLO https://github.com/TwinChoice/whisptastic/releases/latest/download/get-whisptastic.sh &&
gh attestation verify get-whisptastic.sh --repo TwinChoice/whisptastic &&
less get-whisptastic.sh &&
bash get-whisptastic.sh
```

`whisptastic --version` zeigt die installierte Version und den Commit.

## Aus dem Quellcode

Braucht `git`. Aktualisiert wird im selben Ordner mit `git pull && ./install.sh`, `./install.sh --self-test` startet die Unit-Tests.

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

## install.sh

Voraussetzungen für die Erstinstallation: `git`, System-Python ab 3.12 (`/usr/bin/python3`; Debian 12 und Ubuntu 22.04
sind zu alt), C++-Build-Werkzeuge, Internetzugang für den Erstbezug, der Kompilier-Schritt für `whisper.cpp` **v1.9.5** und ca. **416 MB** für das
Standardmodell (`parakeet-compact`).

Das Dateisystem für `~/.local/share/whisptastic/models` muss Linux Read Leases unterstützen. Damit verhindert das
Installationsprogramm, dass andere Programme das Modell während der Prüfung und Installation verändern. Falls das
nicht möglich ist, verwende ein lokales Dateisystem mit aktivierten Leases und starte die Installation erneut.

```sh
git clone https://github.com/TwinChoice/whisptastic.git &&
cd whisptastic &&
./install.sh
```

Das ist die ganze Installation. `./install.sh` repariert sie auch und darf beliebig oft laufen; bei Konflikten, oder
wenn sich das Fenster nicht öffnet, ist der Exit-Code nicht 0. Die folgenden Befehle sind für einzelne Aufgaben, führe
also nur den aus, den du brauchst. Beide Installationswege legen eine Kopie des Installers unter
`~/.local/share/whisptastic/install.sh` ab. Nur `--self-test` braucht den geklonten Ordner:

```sh
./install.sh --self-test                                        # Unit-Tests dieses Ordners, installiert nichts
~/.local/share/whisptastic/install.sh --check                   # nur prüfen, ändert nichts (unterscheidet Erstinstallation von unvollständig/defekt; Exit-Code 1 bis fertig)
~/.local/share/whisptastic/install.sh --list-models             # Modellkatalog und was installiert ist
~/.local/share/whisptastic/install.sh --model whisper-turbo     # weiteres Katalogmodell laden
~/.local/share/whisptastic/install.sh --shell-integration       # optional: einfaches claude, codex, ... startet mit Diktat (siehe Shell-Integration)
~/.local/share/whisptastic/install.sh --no-shell-integration    # nimmt das wieder heraus
```

Was es macht:

1. Prüft die Pflichtpakete (im Terminal zeigt es den Installationsbefehl und führt ihn nach deinem Ja aus) und diagnostiziert Wayland, PipeWire, Bubblewrap-Benutzer-Namespaces (mit denselben Sandbox-Optionen wie Whisptastic; unter Ubuntu 24.04 weist es bei einer AppArmor-Sperre, solange `/etc/apparmor.d/bwrap-userns-restrict` fehlt, darauf hin, dass das Profil für alle `/usr/bin/bwrap`-Aufrufe gilt, bietet an, eine lokale Kopie mit ergänztem `mediate_deleted` zu installieren, damit Flatpak-Apps weiter Dateien und Einstellungen speichern können (LP #2072811; die Kopie erhält Ubuntus Updates nicht automatisch), zeigt die Installations- und Ladebefehle samt Rücknahmebefehl `sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict && sudo rm /etc/apparmor.d/bwrap-userns-restrict` und führt sie erst nach deinem Ja aus, ohne den Schutz systemweit abzuschalten; existiert die Datei bereits, lässt es sie unverändert, bietet nur das erneute Laden an und warnt, falls `mediate_deleted` fehlt; neuere Versionen wie Ubuntu 26.04 liefern das Profil bereits in `/etc/apparmor.d/` mit) sowie ob `~/.local/bin`
   im `PATH` liegt (zeigt sonst den Starter-Pfad). Optionale Pakete erscheinen als `info`.
2. Prüft den freien Speicherplatz für die benötigten Modelle und prüft vor dem Kopieren alle Zielpfade und
   Dateikonflikte (eine Sperre auf dem Home-Ordner verhindert, dass sich zwei parallele Läufe stören). Symlinks und
   fremde Dateien, deren Herkunft nicht als Whisptastic-eigen belegt ist (über
   `~/.local/share/whisptastic/.install-manifest.sha256` oder bekannte ausgelieferte Versionen), werden nie gelöscht
   oder überschrieben.
3. Klont whisper.cpp **v1.9.5** in Whisptastics eigenes versioniertes Engine-Verzeichnis
   (`~/.local/share/whisptastic/engine/whisper.cpp-v1.9.5-d1be6fde11ac`, mit Wiederholung bei kurzzeitigen Netzabbrüchen
   und Zeitlimit gegen hängende Verbindungen), prüft Commit und sauberen Arbeitsbaum, baut CPU (`build/`) und optional
   AMD-Vulkan (`build-vulkan/`), speichert Binär-Prüfsummen und schaltet `~/.local/share/whisptastic/engine/current`
   erst nach erfolgreichem Build um. `~/.local/src/whisper.cpp` wird nie verändert oder gelöscht.
4. Lädt das Standardmodell in einen leeren Ordner unter `~/.local/share/whisptastic/models/` (mit Zeitlimit gegen
   hängende Verbindungen, automatischen Wiederholungen und Fortsetzen per Byte-Range), prüft genaue Größe und SHA256
   gegen `models.json` und verschiebt es erst dann schreibgeschützt an seinen Platz (eine bereits vorhandene
   SHA256-geprüfte Kopie unter `~/.local/src/whisper.cpp/models/` wird unverändert übernommen). Eine falsche Prüfsumme
   verwirft den Download und bricht ab. Muss die Engine gebaut werden, beginnt dieser Download schon in Schritt 3,
   sobald der Commit geprüft ist, und Schritt 4 wartet auf den Rest. Bricht die Verbindung ab, scheitert der Build,
   drückst du <kbd>Strg+C</kbd> oder wird der Installer hart beendet, startet der nächste Lauf dort, wo der Download
   aufgehört hat. Die Daten liegen unter `~/.local/state/whisptastic/partial/` oder bei einem separaten Laufwerk für
   die Modelle in `models/.partial/`. Nach einem erzwungenen Abbruch oder geänderten Zugriffsrechten können sie noch
   in `models/.download.*` liegen. Meldet der Installer fehlende Schreibrechte, stell sie für den genannten Ordner
   wieder her und starte den Installer erneut. Stimmt die Prüfsumme nach dem Fortsetzen nicht, lädt der Installer
   das Modell einmal von vorn.
5. Schreibt das Programm nach `~/.local/share/whisptastic/releases/<Version>/`, übersetzt die Python-Module dort, damit
   das nicht jeder Start tun muss, und stellt erst dann `~/.local/share/whisptastic/current` in einem Schritt auf diesen
   Ordner um. Die gewohnten Pfade in `~/.local/share/whisptastic/` sind Links über `current` (`VERSION` bleibt eine normale
   Datei). Ein Update ändert nie einen Release-Ordner an Ort und Stelle; die Version vor der aktuellen bleibt erhalten,
   ältere werden entfernt. Eine frühere Installation mit den Dateien direkt im Programmordner wechselt beim nächsten
   Update auf diesen Aufbau (abweichende Dateien einer Installation ohne Manifest werden vorher nach
   `~/.local/share/whisptastic/.bak.<Zeitstempel>/` gesichert). Dieser erste Umzug geschieht nicht in einem Schritt: Wird
   er abgebrochen oder fällt der Strom aus, den Installationsbefehl aus einer frischen Kopie erneut ausführen.
   Einstellungen und Wörterbuch bleiben in `~/.config/whisptastic/`, getrennt davon. Python gleicht jede übersetzte Datei
   mit ihrer Quelle ab. Nach einem Upgrade des System-Pythons den Installationsbefehl erneut ausführen; bis dahin
   übersetzt jeder Start selbst.
6. Legt `whisptastic`, `whisptastic-agent`, `codex-voice`, `opencode-voice`, `aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` und `grok-voice` in
   `~/.local/bin/` ab, dazu Icon und Menüeintrag, und entfernt alte `herdr-voice`-Dateien nur, wenn sie
   nachweislich von Whisptastic stammen.
7. Schreibt die Pi- und OMP-Erweiterung, wenn `~/.pi/agent` oder `~/.omp/agent` schon existiert. Wenn du Pi oder OMP
   erst später installierst oder startest, `~/.local/share/whisptastic/install.sh` danach erneut ausführen, dann in Pi `/reload` bzw. OMP neu
   starten. Mit `--shell-integration` bindet es Whisptastic auch in deine Shells ein, siehe
   [Shell-Integration](#shell-integration).
8. Öffnet das installierte Fenster mit dem Befehl des Menüeintrags und über das Terminal-Relay mit simulierter rechter
   Strg. Es öffnet kein Mikrofon und schreibt keinen Text. Öffnet es sich nicht, kommt jede in diesem Lauf ersetzte
   Datei Byte für Byte zurück, und der Lauf endet mit Exit-Code 1, Grund und Protokoll
   `~/.local/state/whisptastic/open.log`; <kbd>Strg+C</kbd> ab Stufe 5 tut dasselbe, solange sich das Fenster noch nicht geöffnet hat; danach bleibt die neue Version. Eine Erstinstallation behält ihre Dateien und
   sagt, dass sie nicht funktioniert. Über SSH oder ohne Desktop sagt es, dass nicht geöffnet wurde. Ein offenes
   Whisptastic-Fenster muss zuerst geschlossen werden, außer einem Fenster mit fertigem Text, etwa der Vorschau: Es
   bleibt offen und läuft mit der alten Version weiter.
   Im Terminal bittet es danach, <kbd>Rechte Strg</kbd>, dann <kbd>Strg+Leertaste</kbd> (oder deine eingestellte Zusatztaste) und dann <kbd>Strg+Alt+V</kbd> zu drücken (<kbd>Enter</kbd> überspringt). Kommt eine Taste nicht an, bleibt die neue Version, und die letzte Zeile nennt die erste Taste, die ankam. Bei einem Update ohne gespeicherte Taste nennt eine Zeile <kbd>Strg+Leertaste</kbd> und sagt, dass **Einstellungen › Diktiertaste** <kbd>Meta+Leertaste</kbd> zurückbringt. Der Installer gibt eine Zeile je bestandener Stufe aus (die volle Ausgabe und Zusammenfassung erscheinen bei einem Fehler, einem offenen Schritt oder mit `--check`) und hebt Tasten fett invertiert hervor (ohne Farbe in `[eckigen Klammern]`). Einmal fragt es, ob auch einfaches `claude` und `codex` mit Diktat starten sollen ([Shell-Integration](#shell-integration)); auch `--no-shell-integration` beantwortet diese Frage.

Die letzten Zeilen nennen Version und Commit, sagen, was belegt ist, führen entfernte Befehle mit Ersatz auf und
erinnern daran: Laufende Agenten behalten die alte Version, bis du sie beendest, ein neues Terminal oder einen neuen
Herdr-Bereich öffnest (oder in einer alten bash `exec bash` tippst) und sie neu startest.

Ohne Coding-Tool: `whisptastic` (oder `~/.local/bin/whisptastic`, falls `~/.local/bin` nicht im `PATH` steht) bzw.
**Whisptastic** im Anwendungsmenü starten, diktieren und auf **Alles kopieren** klicken.

Die Konfiguration deines Agenten oder Terminals ändert es nie, die Startdateien deiner Shell nur, wenn du es mit
`--shell-integration` verlangst. Einzige Ausnahme: Es entfernt die Herdr-Tastenbelegung, die Versionen vor 1.10.0
eingetragen haben, mit Sicherung neben der Konfiguration. Optionale Extras zeigt es als `info`, sie
lassen die Installation nie scheitern.

Modelle nicht von einem anderen Rechner kopieren. `install.sh` lädt und prüft sie selbst. Details zu Sandboxen und
Speicherorten stehen in [Sicherheit](sicherheit.md).

## Je Agent

<table>
  <tr>
    <td width="50%" align="center">
      <img alt="Claude-Code-Integration: whisptastic-agent claude in Konsole mit diktiertem Entwurf im Eingabefeld" src="../assets/integrations/claude-code-de.png" width="100%"><br>
      <b>Claude Code</b><br><sub><code>whisptastic-agent claude</code> · Strg+G externer Editor</sub>
    </td>
    <td width="50%" align="center">
      <img alt="Codex-Integration: codex-voice mit Whisptastic-Übergabe-Overlay und synthetischem Entwurf im Eingabefeld" src="../assets/integrations/codex-de.png" width="100%"><br>
      <b>Codex</b><br><sub><code>codex-voice</code> · Strg+G externer Editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img alt="OpenCode-Integration: opencode-voice mit lokalem Ollama-Modell, Whisptastic-Overlay und synthetischem Entwurf" src="../assets/integrations/opencode-de.png" width="100%"><br>
      <b>OpenCode</b><br><sub><code>opencode-voice</code> · Strg+Alt+G externer Editor</sub>
    </td>
    <td width="50%" align="center">
      <img alt="Aider-Integration: aider-voice mit Whisptastic-Übergabe-Overlay und synthetischem Entwurf im Eingabefeld" src="../assets/integrations/aider-de.png" width="100%"><br>
      <b>Aider</b><br><sub><code>aider-voice</code> · Strg+X Strg+E externer Editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img alt="Pi-Integration: /voice-Erweiterung fügt synthetischen Entwurf über setEditorText ein, mit Whisptastic-Mini-Overlay" src="../assets/integrations/pi-de.png" width="100%"><br>
      <b>Pi</b><br><sub><code>/voice</code> oder Kürzel · <code>setEditorText()</code></sub>
    </td>
    <td width="50%" align="center">
      <img alt="OMP-Integration: /voice-local-Erweiterung fügt synthetischen Entwurf über setEditorText ein, mit Whisptastic-Mini-Overlay" src="../assets/integrations/omp-de.png" width="100%"><br>
      <b>OMP</b><br><sub><code>/voice-local</code> oder Kürzel · <code>setEditorText()</code></sub>
    </td>
  </tr>
</table>

<p align="center">
  <sub>Echte Whisptastic-GTK-4-Overlays über illustrierten Terminalsitzungen mit synthetischen Entwürfen, die vor <kbd>Enter</kbd> anhalten. Dokumentierte getestete Versionen: Claude Code 2.1.341, codex-cli 0.177.3, OpenCode 2.4.0, aider 0.86.2, Pi 1.8.0, OMP 19.1.1.</sub>
</p>

### Shell-Integration

Optional. Damit starten einfaches `claude`, `codex`, `opencode`, `aider` und `agy` mit Diktat, so wie
`whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `aider-voice` und `agy-voice`. Pi und OMP brauchen sie
nicht: Ihre Erweiterungen bringen das Diktat schon mit. Einfaches `grok` bleibt ohne Diktat, weil `grok-voice` es in
einem anderen Bildschirmmodus startet (siehe [Grok Build](#grok-build)).

```sh
~/.local/share/whisptastic/install.sh --shell-integration     # an, in Shells, die ab jetzt aufgehen
~/.local/share/whisptastic/install.sh --no-shell-integration  # wieder aus
```

`--shell-integration` hängt einen markierten Block (von `# >>> whisptastic >>>` bis `# <<< whisptastic <<<`) an das
Ende von `~/.bashrc` und `~/.zshrc` (`$ZDOTDIR/.zshrc`, wenn gesetzt), wenn die Datei existiert oder zu deiner
Login-Shell gehört, und schreibt `~/.config/fish/conf.d/whisptastic.fish`, wenn fish installiert oder eingerichtet ist.
Bevor es eine Startdatei ändert, legt es eine Kopie daneben (`~/.bashrc.before-whisptastic.<Zeitstempel>`), und außerhalb
des Blocks ändert sich nichts. Der Block lädt `~/.local/share/whisptastic/shell-init.sh` (fish: `shell-init.fish`), das
die fünf Befehle in interaktiven Shells zu Shell-Funktionen macht. Die Programme selbst, in `~/.local/bin` oder
anderswo, bleiben, wie sie sind. Spätere Läufe des Installers behalten die Integration und frischen sie auf,
`~/.local/share/whisptastic/install.sh --check` meldet sie. `--no-shell-integration` nimmt Block und fish-Datei wieder heraus. Eine fish-Datei,
die du geändert hast, bleibt mit einem Hinweis liegen.

Sie wirkt in Terminals und Herdr-Bereichen, die danach aufgehen. In einer schon offenen Shell `exec bash`, `exec zsh`
oder `exec fish` ausführen.

Ein Befehl geht ohne Diktat direkt an das Programm, wenn

- seine Ein- oder Ausgabe kein Terminal ist (`claude -p "..." | less`, Skripte, Programme, die selbst einen Agenten
  starten),
- er `--version`, `-v`, `--help`, `-h`, `-p` oder `--print` enthält (vor einem `--`),
- sein erstes Argument `exec`, `update`, `login`, `logout`, `mcp`, `plugin`, `plugins`, `acp`, `server`, `usage`,
  `features`, `models`, `conversations`, `run` oder `serve` ist,
- `WHISPTASTIC_NO_RELAY=1` gesetzt ist oder die Shell schon in einer Diktat-Sitzung läuft.

`command claude` umgeht die Funktion einmal, `export WHISPTASTIC_NO_RELAY=1` für die ganze Shell. Die Schalter gelten für
jeden Agenten, daher starten `codex -p <profil>` und `aider -v` ohne Diktat: Dafür `codex-voice -p <profil>` und
`aider-voice -v` nehmen. Eine eigene Shell-Funktion mit einem der fünf Namen bleibt und wird nicht umhüllt.

Kann ein Starter das Relay nicht betreiben, meldet er in einer Zeile den Grund und startet das Programm ohne Diktat:
wenn `$XDG_RUNTIME_DIR` kein privater (0700) tmpfs-Ordner von dir ist oder, bei `opencode`, `aider` und `agy`, wenn der
Pfad deines Home-Ordners Zeichen enthält, die ein Editor-Befehl in Anführungszeichen setzen müsste, etwa ein
Leerzeichen. Buchstaben ohne Umlaute und Akzente, Ziffern und `. _ / + - @ : ,` sind in Ordnung. `codex-voice` prüft
nur, ob in `$XDG_RUNTIME_DIR` ein absoluter Pfad steht. Bei `opencode` startet OpenCode 1.x ebenfalls ohne Diktat
mit dem kurzen Hinweis, dass Version 2 nötig ist.

Auch einfaches `herdr` wird zur Funktion: Ein Aufruf, der Herdr in diesem Terminal zeigt (ohne Argumente, `--session`,
`--remote`, `--remote-keybindings`, `--handoff`, `session attach`), startet wie `whisptastic-agent herdr`, damit die
[rechte <kbd>Strg</kbd>](#rechte-strg-im-terminal) seine Bereiche erreicht. Die übrigen Befehle gehen direkt an Herdr, mit
`WHISPTASTIC_NO_RELAY=1` jeder Aufruf.

Herdr erkennt den Agenten in seinem Bereich weiterhin, und `herdr agent start` funktioniert: Die Funktion nennt Herdr den
Agenten (`HERDR_AGENT`), da es sonst nur das Relay davor sieht. Aider kennt Herdr nicht.

### Claude Code

Der Starter hieß früher `claude-voice`. `install.sh` entfernt ein altes `claude-voice` aus `~/.local/bin`, wenn es
Whisptastics eigene Datei ist (Install-Manifest oder bekannte Prüfsumme). Eine von dir geänderte Datei bleibt mit einem
Hinweis liegen. Sitzungen, die noch mit `claude-voice` gestartet wurden, laufen bis zum Neustart weiter: Ein altes
`claude-editor` in `~/.local/share/whisptastic/` wird zur Weiterleitung auf `agent-editor`, wenn es Whisptastics eigenes
ist. Ein von dir geändertes bleibt unverändert mit einem Hinweis liegen.

Claude mit `whisptastic-agent claude` statt `claude` starten, oder mit der [Shell-Integration](#shell-integration)
einfach `claude`. Alle Argumente gehen durch (`whisptastic-agent claude --resume`). Dann im
Eingabefeld <kbd>Strg+Leertaste</kbd> drücken (Reserve <kbd>Strg+Alt+V</kbd>; mit `whisptastic --key-test` prüfen,
siehe [Diktiertaste](#diktiertaste)). Das Gespräch bleibt beim Diktieren sichtbar, im
klassischen und im Vollbildmodus (`"tui"`), auch in tmux, zellij, screen oder Herdr.

So funktioniert es: `whisptastic-agent claude` startet Claude hinter einem kleinen Terminal-Relay (`relay.py`). Jede Taste und jede
Ausgabe geht unverändert durch, nur die Diktiertasten werden herausgenommen. Ist der Text fertig, drückt das Relay <kbd>Strg+G</kbd>, Claudes
eigene Taste für den externen Editor, und Whisptastics Editor (`$VISUAL`) hängt den Text an deinen Entwurf an. Es tippt
nie Text und drückt nie <kbd>Enter</kbd>.

<kbd>Strg+G</kbd> behält seine normale Bedeutung: Es öffnet den Editor, der vorher in `$VISUAL` oder `$EDITOR` stand (`nano`,
wenn keiner gesetzt war). <kbd>Strg+Z</kbd>, Größenänderung und der Exit-Status funktionieren wie ohne Relay.

### Codex

Codex mit `codex-voice` statt `codex` starten (oder einfach `codex` mit der [Shell-Integration](#shell-integration)).
Alle Argumente gehen durch. Im Eingabefeld <kbd>Strg+Leertaste</kbd> (Reserve <kbd>Strg+Alt+V</kbd>) drücken. Es
funktioniert wie bei Claude Code (Relay, <kbd>Strg+G</kbd> bleibt Codex' normale Editor-Taste). Getestet mit codex-cli 0.177.3.
Codex legt seine Entwurfsdatei in `<Projekt>/.codex/editor/` auf der Festplatte ab; 0.165.x nutzt `$CODEX_HOME/editor/` (standardmäßig `~/.codex/editor/`). Bei einem Absturz kann sie liegen bleiben; siehe [sicherheit.md](sicherheit.md).

### OpenCode

OpenCode mit `opencode-voice` statt `opencode` starten (oder einfach `opencode` mit der
[Shell-Integration](#shell-integration)). Alle Argumente gehen durch. Im Eingabefeld <kbd>Strg+Leertaste</kbd>
(Reserve <kbd>Strg+Alt+V</kbd>) drücken. Voraussetzung ist OpenCode 2 oder neuer (getestet mit OpenCode 2.4.0);
OpenCode 1.x startet ohne Diktat mit dem kurzen Hinweis, dass Version 2 nötig ist (auch mit der optionalen Shell-Integration).

Nur für diese Sitzung ergänzt `opencode-voice` eine Taste für OpenCodes externen Editor, <kbd>Strg+Alt+G</kbd>, neben deiner
(Standard <kbd>Strg+X</kbd> <kbd>E</kbd>). Es übergibt sie in `OPENCODE_CLI_CONFIG_CONTENT`, deine Konfigurationsdateien bleiben unverändert.
Das Relay drückt <kbd>Strg+Alt+G</kbd>, deine eigene Taste öffnet weiter den Editor aus `$VISUAL` oder `$EDITOR`.

OpenCode läuft mit einem privaten Server (`--standalone`), der mit der Sitzung endet. Sein Hintergrunddienst würde die
Sitzung überdauern und den privaten Ordner und das Relay der Sitzung behalten. Wer sich selbst mit einem Server verbinden
will, gibt `--server URL` an.

Solange ein Dialog offen ist (Befehlsliste, Rechte-Abfrage, Modellwahl), ignoriert OpenCode die Editor-Taste. Du bekommst
eine Meldung, der Text wartet, und die nächste Diktiertaste bietet ihn erneut an, statt eine neue Aufnahme zu starten.

### Aider

Aider mit `aider-voice` statt `aider` starten (oder einfach `aider` mit der [Shell-Integration](#shell-integration)).
Alle Argumente gehen durch (`aider-voice --model <modell>`).
Im Eingabefeld <kbd>Strg+Leertaste</kbd> (Reserve <kbd>Strg+Alt+V</kbd>) drücken. Getestet mit aider 0.86.2.

Das Relay drückt <kbd>Strg+X</kbd> <kbd>Strg+E</kbd>, Aiders eigene Taste für den externen Editor. Dieselbe Taste öffnet, von dir gedrückt,
den Editor aus `$VISUAL` oder `$EDITOR`. Solange Aider antwortet, einen Befehl ausführt (`/run`, `/test`, ein Lint) oder
eine Ja/Nein-Frage stellt, wartet der Text und kommt in den Entwurf, sobald Aider wieder seine Eingabezeile zeigt.
Nach 10 Minuten hört das Warten auf, die nächste Diktiertaste bietet den Text erneut an.

Hinter dem Relay öffnet <kbd>Strg+Leertaste</kbd> Whisptastic, statt in Aider ein einfaches Leerzeichen zu tippen. Aider schaltet das Kitty-Tastaturprotokoll nicht ein, daher kommt eine Taste wie <kbd>Meta+Leertaste</kbd> dort nur in Konsole an. Mit `whisptastic --key-test` prüfen; <kbd>Strg+Alt+V</kbd> ist die Reserve (`xterm` braucht `metaSendsEscape: true`).

### Antigravity CLI

Antigravity CLI mit `agy-voice` statt `agy` starten (oder einfach `agy` mit der
[Shell-Integration](#shell-integration)). Alle Argumente gehen durch. Im Eingabefeld <kbd>Strg+Leertaste</kbd>
(Reserve <kbd>Strg+Alt+V</kbd>) drücken. Das Relay drückt <kbd>Strg+G</kbd>, Antigravitys eigene Taste für den externen Editor
(`$VISUAL`), und `draft-editor` hängt das Diktat an die Entwurfsdatei im privaten `$TMPDIR` der Sitzung an. <kbd>Strg+G</kbd>
von dir gedrückt öffnet weiter deinen normalen Editor.

### Grok Build

Grok Build mit `grok-voice` statt `grok` starten. Alle Argumente gehen durch. Im Eingabefeld <kbd>Strg+Leertaste</kbd>
(Reserve <kbd>Strg+Alt+V</kbd>) drücken. Das Relay drückt <kbd>Strg+G</kbd>, Groks eigene Taste für den externen Editor, und
`draft-editor` hängt das Diktat an den Entwurf an. <kbd>Strg+G</kbd> von dir gedrückt öffnet weiter deinen normalen Editor.

Diese Taste hat Grok nur im Minimalmodus, darum ergänzt `grok-voice` die Option `--minimal`: Das Gespräch läuft im
normalen Terminalfenster statt in Groks Vollbild. Das gilt nur für diese Sitzung, ein einfaches `grok` öffnet sich wie
bisher. Mit `--fullscreen` meldet `grok-voice` das und startet Grok ohne Diktat. Getestet mit Grok Build 2.0.31 unter
Linux.

Grok Build löst auch die Cursor CLI ab. Die ältere Cursor CLI selbst (`cursor-agent`) wird noch nicht unterstützt: Sie
zeigt ihr Eingabefeld erst nach einer Anmeldung, ein Diktat dort ist deshalb nicht getestet.

OpenCode, Aider, Antigravity CLI, Grok Build, Pi (über `pi-voice`) und OMP (über `omp-voice`) schreiben ihren Entwurf nach `$TMPDIR`. `opencode-voice`,
`aider-voice`, `agy-voice`, `pi-voice`, `omp-voice` und `grok-voice` setzen das auf einen privaten Ordner im Arbeitsspeicher (`$XDG_RUNTIME_DIR`,
0700), der am Ende der Sitzung gelöscht wird. Programme, die der Agent startet, nutzen ihn ebenfalls. Läuft eines davon
weiter und hält die Sperre des Ordners, bleibt der Ordner liegen, und ein späterer Start desselben Agenten löscht ihn.

### Lokale Modelle

Whisptastic schreibt nur den Entwurf. Welches Modell antwortet, stellst du im Agenten ein. OpenCode und Aider können
auch mit einem Modell auf deinem eigenen Rechner arbeiten, zum Beispiel über [Ollama](https://ollama.com), dann bleibt
auch der Text lokal. Wie das geht, steht in der Doku des Agenten ([OpenCode](https://opencode.ai/docs/models/),
[Aider](https://aider.chat/docs/llms/ollama.html)). Whisptastic testet lokale Modelle nicht regelmäßig: Sie brauchen
starke Hardware, und Tempo und Qualität hängen davon ab. Prüf im Agenten vor dem Abschicken, welches Modell aktiv ist,
ein Cloud-Modell schickt deinen Text nach draußen. Die Agenten selbst gehen unter Umständen trotzdem ins Netz, zum
Beispiel für Update-Prüfungen.

### Pi und OMP

`install.sh` schreibt `~/.pi/agent/extensions/whisptastic.ts` und `~/.omp/agent/extensions/whisptastic.ts`, wenn
`~/.pi/agent` oder `~/.omp/agent` schon existiert. Wenn du Pi oder OMP erst danach zum ersten Mal startest,
`~/.local/share/whisptastic/install.sh` erneut ausführen. Danach in Pi `/reload` tippen oder OMP neu starten.

- Pi: `/voice` in einem freien Chat, oder eine der Diktiertasten. Wenn Pi ohne Erweiterung läuft (zum Beispiel mit
  `--no-extensions`), starte es mit `pi-voice` statt `pi`: Das Terminal-Relay übergibt Diktate dann über Pis eigenen
  externen Editor (<kbd>Strg+G</kbd>, getestet mit Pi 1.8.0).
- OMP: `/voice-local` in einem freien Chat, oder eine der Diktiertasten. Mit `omp-voice` statt `omp` gestartet, geht auch
  die <kbd>Rechte Strg</kbd> allein: Das Terminal-Relay übergibt Diktate dann über OMPs eigenen externen Editor
  (<kbd>Strg+G</kbd>, getestet mit OMP 19.1.1).

Nach dem Diktat schließt das Whisptastic-Fenster sofort; die Erweiterung prüft dann, ob Sitzung und Eingabefeld
unverändert sind (andernfalls behält sie den Text, und die nächste Diktat-Nutzung fügt ihn ein), fügt den Entwurf ohne
Abschicken ein und zeigt eine Bestätigung im Chat.

Pi und OMP lesen die Tasten beim Start: Nach einer Tastenänderung in den Einstellungen Pi mit `/reload` neu laden und OMP
neu starten. <kbd>Strg+Leertaste</kbd> und <kbd>Strg+Alt+V</kbd> sehen sie überall, <kbd>Meta+Leertaste</kbd> nur in Terminals mit Kitty-Tastaturprotokoll (Konsole hat es, getestet mit Pi
1.8.0. WezTerm braucht `config.enable_kitty_keyboard = true` in `wezterm.lua`).

Beide Befehle nehmen optional eine Sprache für Whisper-Modelle: `/voice de`, `/voice en` oder `/voice auto`. Ohne Angabe
erkennt Whisper die Sprache selbst, überall (die Terminal-Agenten, die Taste und das eigene Fenster). Parakeet erkennt sie
immer selbst.

### Ohne Agent

Anwendungsmenü › **Whisptastic**, oder `whisptastic` im Terminal. Der Text erscheint in einer Vorschau. Der
Kopieren-Knopf legt ihn in die Zwischenablage, 45 s später schließt sich das Fenster. <kbd>Strg+C</kbd> kopiert die Auswahl, ohne
Auswahl den ganzen Text. Nach einem kopierten Teil bleibt das Fenster mit dem ganzen Text offen. Wurde alles kopiert,
schließt es sich wie beim Knopf.

Die Kopie bleibt in der Zwischenablage, bis du etwas anderes kopierst oder dich abmeldest, auch wenn du das Fenster selbst
schließt. Dafür läuft Whisptastic ohne Fenster und ohne Mikrofon weiter und beendet sich von selbst, sobald etwas anderes
kopiert wird. Hast du es im Terminal gestartet, endet der Befehl erst dann. <kbd>Strg+C</kbd> dort oder das Schließen des Terminals
entfernt die Kopie. Plasma vor 6.2 und andere Zwischenablage-Manager können den Text trotzdem in ihrem Verlauf und auf der
Festplatte behalten. Wie du ihn entfernst, steht in den [Sicherheitshinweisen](sicherheit.md#akzeptierte-restrisiken).

Nach 5 Minuten ohne Kopieren verdeckt das Fenster den Text, falls niemand am Bildschirm ist. **Text zeigen** holt ihn
zurück. Der Text liegt nur im Arbeitsspeicher und ist weg, wenn du das Fenster schließt (<kbd>Esc</kbd> oder ×) oder dich
abmeldest. Während eine Vorschau offen ist, kannst du das nächste Diktat starten.

## Diktiertaste

Drei Tasten öffnen Whisptastic:

- <kbd>Strg+Leertaste</kbd> (voreingestellte Zusatztaste, zwei benachbarte Tasten; mit `whisptastic --key-test` prüfen). Sie funktioniert direkt in GNOME Terminal, Konsole, WezTerm, unkonfiguriertem `xterm`, `tmux` und Herdr sowie über SSH. Solange ein vom Agenten geöffneter Editor läuft, geht <kbd>Strg+Leertaste</kbd> an diesen Editor und <kbd>Strg+Alt+V</kbd> öffnet weiter Whisptastic. Ändern unter **Einstellungen › Diktiertaste**: klicken und neue Taste drücken, <kbd>Rücktaste</kbd> für keine, <kbd>Esc</kbd> bricht ab. Dort kannst du auch <kbd>Meta+Leertaste</kbd> oder eine andere Taste wählen; Agenten, die mit einem `*-voice`-Starter laufen, nutzen eine neue Taste sofort.
- <kbd>Strg+Alt+V</kbd> (Reservekürzel). Sie hat keine Standardbedeutung in GNOME, KDE
  Plasma (Klipper nutzt <kbd>Meta+V</kbd>), Xfce, Cinnamon, den üblichen Terminals oder in tmux, screen und zellij und geht auch über
  SSH (`xterm` braucht `metaSendsEscape: true`; über SSH oder in `tmux` kann <kbd>Esc</kbd> direkt gefolgt von <kbd>Strg+V</kbd> dieselben Bytes senden).
- <kbd>Rechte Strg</kbd> allein, in Terminals mit Kitty-Tastaturprotokoll und, mit dem [Dienst für die rechte
  Strg](#dienst-für-die-rechte-strg), in den anderen: Tippen nimmt freihändig auf, Halten nimmt bis zum Loslassen auf.
  Siehe [Rechte Strg im Terminal](#rechte-strg-im-terminal).

Wählst du in den Einstellungen eine Taste wie <kbd>Meta+Leertaste</kbd>, kommt sie nur beim Agenten an, wenn der Desktop sie nicht belegt und das Terminal sie meldet. Die
Einstellungen warnen, wenn der Desktop eine Taste schon nutzt (GNOME wechselt mit <kbd>Super+Leertaste</kbd> die Eingabequelle,
KDE öffnet mit <kbd>Alt+Leertaste</kbd> KRunner oder mit <kbd>Meta+Leertaste</kbd> unter Umständen seine Suche). Konsole meldet <kbd>Meta+Leertaste</kbd> als `C-x @ s` und Leertaste, Terminals mit
Kitty-Tastaturprotokoll als `CSI 32;9u`, sobald der Agent das Protokoll einschaltet; das Relay versteht beides.

**Eigenes Terminal prüfen:** `whisptastic --key-test` in dem Terminal starten, in dem du diktierst, und die Taste
drücken. Er prüft zuerst die eingestellte Zusatztaste und danach <kbd>Rechte Strg</kbd> allein samt Loslassen, hebt Tasten fett invertiert hervor (ohne Farbe in `[eckigen Klammern]`) und nennt, falls bei <kbd>Strg+Leertaste</kbd> nichts ankommt, eine Eingabemethode wie Fcitx 5 als mögliche Ursache. Die `*-voice`-Starter schicken außerdem einmal pro Terminal eine Desktop-Meldung, wenn eine eingestellte Taste das Kitty-Tastaturprotokoll braucht und das Terminal dem Agenten ohne antwortet. In Multiplexern, die selbst antworten (Herdr, zellij), und in Konsole
mit im Profil abgeschaltetem Protokoll sieht diese Meldung das Terminal darum herum nicht, der Tastentest schon.
Der Tastentest sieht nur die Shell, in der er läuft: Ob ein anderer Bereich mit einem Starter geöffnet wurde, kann er
nicht erkennen.

| <kbd>Strg+Leertaste</kbd> | Terminals und Multiplexer |
| --- | --- |
| getestet und funktioniert | GNOME Terminal, Konsole, WezTerm, unkonfiguriertes xterm, tmux, Herdr |
| standardmäßig belegt, wenn aktiv | Fcitx 5 (nutzt <kbd>Strg+Leertaste</kbd> für die Eingabemethode; <kbd>Strg+Alt+V</kbd> nehmen oder in den Einstellungen eine andere Taste wählen) |

Tasten, die das Terminal selbst braucht, werden in den Einstellungen abgelehnt: Tasten ohne <kbd>Strg</kbd>, <kbd>Alt</kbd> oder <kbd>Meta</kbd>, <kbd>Strg+C</kbd>, <kbd>Strg+D</kbd>, <kbd>Strg+Z</kbd>, <kbd>Strg+X</kbd>,
<kbd>Strg+S</kbd>, <kbd>Strg+Q</kbd>, <kbd>Strg+G</kbd> sowie <kbd>Strg+I</kbd>, <kbd>Strg+J</kbd>, <kbd>Strg+M</kbd>, <kbd>Strg+H</kbd> (dieselben Bytes wie <kbd>Tab</kbd>, <kbd>Enter</kbd> und <kbd>Rücktaste</kbd>). Dazu Tasten,
die alte Terminals als eine davon schicken: <kbd>Strg+Shift</kbd> mit diesen Buchstaben (<kbd>Strg+Shift+D</kbd> kommt als <kbd>Strg+D</kbd> an), <kbd>Strg+Alt</kbd>
mit ihnen (über SSH dieselben Bytes wie <kbd>Esc</kbd> und dann die Taste) und <kbd>Strg+Alt+I</kbd>, <kbd>J</kbd>, <kbd>M</kbd>, <kbd>H</kbd> (<kbd>Alt+Tab</kbd>, <kbd>Alt+Enter</kbd>, <kbd>Alt+Rücktaste</kbd>).

### Rechte Strg im Terminal

In einem Agenten, der mit einem Starter läuft (`whisptastic-agent claude`, `codex-voice`, `opencode-voice`, `agy-voice`,
`pi-voice`, `omp-voice`, `grok-voice`, mit dem Dienst auch `aider-voice`), startet <kbd>Rechte Strg</kbd> allein ein Diktat, wie im Whisptastic-Fenster:

- **Tippen** (kürzer als 250 ms): Whisptastic öffnet und nimmt sofort freihändig auf. Der nächste Tipp auf die rechte <kbd>Strg</kbd>
  beendet und erkennt, im Fenster oder, solange das Terminal noch die Tastatur hat, im Terminal. Doppeltippen zählt
  als ein Tippen.
- **Halten** (250 ms oder länger): Whisptastic nimmt bis zum Loslassen auf und erkennt dann einmal.
- <kbd>Rechte Strg</kbd> zusammen mit einer anderen Taste (<kbd>Rechte Strg+C</kbd>, <kbd>Rechte Strg+R</kbd>) bleibt ein Kürzel und kommt
  unverändert beim Agenten an.
- <kbd>Esc</kbd>, eine andere Taste beim Halten oder ein Wechsel weg vom Fenster pausiert, ohne zu erkennen, damit das Mikrofon
  nicht unbemerkt offen bleibt. Der Text kommt als Entwurf an, wie bei den anderen Tasten; nichts wird von selbst
  abgeschickt.
- Einstellungen › Diktieren mit rechter Strg schaltet es im Fenster und im Terminal ab. Laufende Agenten folgen der
  Einstellung sofort.

Eine einzelne Modifikatortaste kommt nur bei Programmen an, wenn das Terminal sie meldet. Terminals mit
Kitty-Tastaturprotokoll tun das auf Anfrage. Sobald das Terminal die Protokollfrage des Agenten beantwortet hat, bittet
das Relay das Terminal zusätzlich zu den Flags des Agenten um Tastenereignisse, alle Tasten als Escape-Codes und deren
Text (Protokoll-Flags 2, 8 und 16) und übersetzt jede andere Taste zurück in das, was der Agent erbeten hat. Tippen,
Umlaute, Kürzel, <kbd>Enter</kbd> und Einfügen kommen beim Agenten an wie bisher. Beim Beenden und bei <kbd>Strg+Z</kbd> bekommt das Terminal
die Flags des Agenten zurück.

| <kbd>Rechte Strg</kbd> allein | Terminals und Multiplexer |
| --- | --- |
| meldet sie selbst | Konsole 26.12, WezTerm (mit `config.enable_kitty_keyboard = true`), kitty 0.47.1 und 0.32.2, foot 1.27.0, Ghostty 1.4.0, VS Code 1.151.1 integriertes Terminal; Herdr 0.9.5, wenn Whisptastic Herdr startet (unten) |
| braucht den [Dienst für die rechte Strg](#dienst-für-die-rechte-strg) | GNOME Terminal 3.60, Ptyxis 50.1, GNOME Console 50.0, Xfce-Terminal 1.2.0, Tilix 1.9.6, Terminator 2.1.5, Alacritty 0.17.0 (braucht einen Tastendruck oder Fokuswechsel vor dem ersten Druck auf <kbd>Rechte Strg</kbd>), COSMIC Terminal 1.12.0 (braucht einen Tastendruck oder Fokuswechsel vor dem ersten Druck auf <kbd>Rechte Strg</kbd>), xterm 411, tmux 3.8 (`set -g focus-events on` in `~/.tmux.conf`) und Aider in jedem Terminal, weil es nie nach dem Protokoll fragt |
| unterstützt sie nicht | GNU screen 5.0.1, zellij 0.46.1 (Fokusmeldungen sind unzuverlässig, der Dienst bleibt dort aus), Herdr 0.9.5 für sich allein gestartet sowie die Terminals mit Dienst über SSH — dort <kbd>Strg+Leertaste</kbd> oder <kbd>Strg+Alt+V</kbd> nutzen |

**In Herdr** lässt du Whisptastic Herdr starten: `herdr` mit der [Shell-Integration](#shell-integration) oder
`whisptastic-agent herdr` (Argumente werden durchgereicht). Ein kleines Relay um Herdr macht aus der rechten <kbd>Strg</kbd> F25,
das Herdr weiterreicht, und das Diktat-Relay des Agenten im Bereich liest es als rechte <kbd>Strg</kbd>. F25 geht erst hinaus, wenn
die rechte <kbd>Strg</kbd> getippt oder 250 ms gehalten wurde; mit einer anderen Taste zusammen kommt bei Herdr nur diese an. Alle
anderen Bytes gehen unverändert durch. Ein schon offenes Herdr-Fenster verwirft die Taste weiter: schließen und `herdr`
neu starten, die Bereiche und ihre Programme laufen weiter. Agenten in den Bereichen brauchen wie überall ihr eigenes
Relay, ohne gestartete also neu starten. Ein Programm in einem Bereich ohne Relay bekommt für ein Tippen oder Halten der
rechten <kbd>Strg</kbd> F25; eine Shell zeigt es als `;5~`.

#### Dienst für die rechte Strg

GNOME Terminal und viele andere melden eine einzeln gedrückte Modifikatortaste nie, und keine Einstellung ändert das. Für
sie gibt es einen optionalen Systemdienst, der die Taste direkt von der Tastatur liest:

```sh
sudo ~/.local/share/whisptastic/right-ctrl-service install   # bringt ihn auch auf den neuen Stand
~/.local/share/whisptastic/right-ctrl-service status
sudo ~/.local/share/whisptastic/right-ctrl-service remove
```

Er braucht Administratorrechte, weil Linux die Tastaturen für normale Programme sperrt. `install.sh` installiert ihn nie
und sagt nur, ob er da und auf dem neuen Stand ist. Danach gestartete Agenten benutzen ihn.

- Er sagt dem Relay drei Dinge: Die rechte <kbd>Strg</kbd> wurde allein gedrückt, eine andere Taste folgte, während sie gehalten
  wurde (nicht welche), und sie wurde losgelassen. Er hat kein Netzwerk, keinen Zugriff auf deinen Home-Ordner und
  schreibt keine Dateien; siehe [sicherheit.md](sicherheit.md#was-wo-bleibt).
- Das Relay verbindet sich normalerweise für ein Terminal mit Fokus und nur für den aktiven lokalen Benutzer. Beim Halten kann es nach einem Fokuswechsel verbunden bleiben. Auch eine Statusprüfung kann die Tastaturen öffnen; zwei Sekunden nach der letzten Trennung schließt der Dienst sie.
- Ein Agent, der die rechte <kbd>Strg</kbd> von seinem Terminal hört (Konsole, WezTerm), tut das weiter und benutzt den Dienst nie.
- tmux sagt nur mit dieser Zeile in `~/.tmux.conf`, welches Fenster den Fokus hat: `set -g focus-events on`. In tmux und
  in einem Terminal, das nur Wechsel des Fokus meldet, geht die rechte <kbd>Strg</kbd> ab der ersten Taste, die du im Agenten
  getippt hast.
- Er sieht die gedrückte Taste, nicht das, was dein Desktop daraus macht: Eine rechte <kbd>Strg</kbd>, die du als Compose benutzt,
  zählt weiter als rechte <kbd>Strg</kbd>, eine andere, auf die rechte <kbd>Strg</kbd> umgelegte Taste nicht.
- Über SSH wird er nicht benutzt: Er würde die Tastatur des anderen Rechners lesen.

Wo beides nicht geht, gehen <kbd>Strg+Leertaste</kbd> und <kbd>Strg+Alt+V</kbd> wie bisher. `whisptastic --key-test` prüft erst die
Zusatztaste und dann <kbd>Rechte Strg</kbd> allein samt Loslassen. Wird das Relay mit `kill -9` beendet, schickt das Terminal
jede Taste als Escape-Code, bis `reset` oder ein neues Fenster.

## Wörterbuch

<p align="center">
  <picture>
      <source media="(prefers-color-scheme: light)" srcset="../screenshots/dictionary-de-light.png">
      <img alt="Whisptastic-Wörterbuch mit eigenen Ersetzungen und Whisper-Hinweisen" src="../screenshots/dictionary-de-dark.png" width="430">
  </picture>
</p>

Einstellungen › Wörterbuch › Bearbeiten, oder die Datei `~/.config/whisptastic/dictionary.txt` in einem beliebigen
Editor. Ein Eintrag pro Zeile:

```text
# Kommentare beginnen mit #
Codex
Codecs -> Codex
open ai -> OpenAI
Klammeraffe -> @
```

- Ein Wort allein ist ein Schreibhinweis für Whisper-Modelle. Parakeet kennt keine Hinweise, es nutzt nur Ersetzungen.
- `Gehört -> Wort` ersetzt nach der Erkennung, was gehört wurde, bei jedem Modell. Nur ganze Wörter, Groß- und
  Kleinschreibung egal (das Wort wird genau wie eingetragen geschrieben), längere Wendungen zuerst, und ein Ergebnis wird nie noch einmal ersetzt.
- Gesprochene Zeichen sind eingebaut, wie beim Diktat in macOS und Dragon: „Schrägstrich“, „slash“ oder „forward
  slash“ schreiben `/`, „umgekehrter Schrägstrich“ oder „backslash“ schreiben `\`, „Prozentzeichen“ oder „percent
  sign“ schreiben `%`. „Prozent“ allein bleibt ein Wort. Einstellungen › Gesprochene Zeichen schaltet sie ab; ein
  eigener Eintrag für dieselben Wörter geht vor. Sie wirken bei jedem Modell.
- Die geschriebene Seite darf sich nur in der Groß- und Kleinschreibung unterscheiden (`opencode -> OpenCode`) oder
  nur aus Zeichen bestehen (`Klammeraffe -> @`). Ein Schrägstrich verbindet die Wörter daneben wie in einem Pfad:
  „src Schrägstrich main“ wird `src/main`. Andere Zeichen behalten ihre Leerzeichen, ebenso ein Schrägstrich neben
  einem Komma oder anderem Satzzeichen. Text, der mit `/`, `!` oder `#` anfängt, bekommt weiter `Diktat: ` davor,
  siehe [Bedienung](bedienung.md). Ein Wort allein braucht einen Buchstaben oder eine Ziffer.
- Höchstens 500 Einträge, 100 Zeichen je Seite, 64 KiB. Zeilen, die nicht passen, werden ignoriert und in den
  Einstellungen angezeigt.
- Der Hinweis wird auf 500 Zeichen gekürzt, mehr beachtet Whisper nicht. Eine fast stille Aufnahme bekommt keinen
  Hinweis, damit Whisper nicht die Wortliste statt deiner Worte schreibt.

## Update

Den Installationsbefehl erneut ausführen, oder aus dem Quellcode:

```sh
cd whisptastic &&
git pull &&
./install.sh
```

Wenn du das Repository vor der Umbenennung des Kontos geklont hast, stelle zuerst das Remote-Ziel um:
`git remote set-url origin https://github.com/TwinChoice/whisptastic.git`.

Danach in Pi `/reload`, OMP und die mit einem `*-voice`-Starter oder über die Shell-Integration gestarteten Agenten neu
starten. Eine eingeschaltete Shell-Integration bleibt an und wird aufgefrischt, Shells, die danach aufgehen, nutzen die
neue Version.

**Von einer Version vor 1.10.0**: Das Diktat in Claude und Codex liegt jetzt auf der Zusatztaste (jetzt <kbd>Strg+Leertaste</kbd>) und <kbd>Strg+Alt+V</kbd> statt <kbd>Strg+G</kbd>. Laufende
Sitzungen neu mit `whisptastic-agent claude` oder `codex-voice` starten. `install.sh` entfernt die Herdr-Tastenbelegung älterer
Versionen (Sicherung neben der Konfiguration), sie wird nicht mehr gebraucht. Der Eintrag
`"ctrl+alt+v": "chat:externalEditor"` in `~/.claude/keybindings.json` aus älteren Anleitungen kann ebenfalls weg.

**Von einer Version vor 1.7.0** (installiert unter dem alten Namen `herdr-voice`): `install.sh` verschiebt
`~/.config/herdr-voice/` nach `~/.config/whisptastic/`, entfernt den alten Starter und die alten Pi/OMP-Erweiterungen. Starter und Erweiterungen werden nur entfernt, wenn ihr
Inhalt zeigt, dass sie von Whisptastic sind. Im alten Programmordner werden Dateien nur entfernt oder der alte Editor
ersetzt, wenn Pfad und Inhalt zu einer bekannten Version vor 1.7 passen. Geänderte und unbekannte Dateien, Links und
Caches bleiben zur eigenen Prüfung erhalten. Ein Git-Checkout wird nicht bereinigt.

## Deinstallieren

Nur eindeutig eigene Whisptastic-Dateien entfernen (die genaue Liste der auf diesem Rechner installierten Dateien steht
in `~/.local/share/whisptastic/.install-manifest.sha256`):

1. Whisptastic schließen. Wenn du die [Shell-Integration](#shell-integration) eingeschaltet hast, zuerst
   `~/.local/share/whisptastic/install.sh --no-shell-integration` ausführen (oder in `~/.bashrc` und `~/.zshrc` die Zeilen von
   `# >>> whisptastic >>>` bis `# <<< whisptastic <<<` löschen, dazu `~/.config/fish/conf.d/whisptastic.fish`). Wenn du
   den [Dienst für die rechte Strg](#dienst-für-die-rechte-strg) installiert hast,
   `sudo ~/.local/share/whisptastic/right-ctrl-service remove` ausführen.
2. `~/.local/share/whisptastic/` (enthält das Programm, die eigene whisper.cpp-Engine unter `engine/` und die Modelle
   unter `models/`), `~/.config/whisptastic/` und `~/.local/state/whisptastic/` löschen.
3. Die eigenen installierten Starter und Einträge löschen: `~/.local/bin/whisptastic`, `~/.local/bin/whisptastic-agent`,
   `~/.local/bin/codex-voice`, `~/.local/bin/opencode-voice`, `~/.local/bin/aider-voice`, `~/.local/bin/agy-voice`, `~/.local/bin/pi-voice`, `~/.local/bin/omp-voice`, `~/.local/bin/grok-voice`,
   `~/.local/share/applications/whisptastic.desktop`, `~/.local/share/icons/hicolor/scalable/apps/whisptastic.svg`,
   `~/.pi/agent/extensions/whisptastic.ts`, `~/.omp/agent/extensions/whisptastic.ts`. Die Kopien, die vor der
   Shell-Integration angelegt wurden, bleiben als `~/.bashrc.before-whisptastic.*` und
   `~/.zshrc.before-whisptastic.*` liegen, eine eventuelle Sicherung einer Herdr-Tastenbelegung vor 1.10.0 als
   `~/.config/herdr/config.toml.before-whisptastic.*`; löschen, wenn du sie nicht mehr brauchst.
4. Falls früher eine ältere Version mit `~/.local/src/whisper.cpp/` genutzt wurde: vor dem Löschen prüfen, dass kein
   anderes Programm und keine eigenen Dateien oder Modelle darin liegen.
5. Falls für eine ältere Version eingetragen: den `ctrl+alt+v`-Eintrag in `~/.claude/keybindings.json` entfernen.
6. Ubuntu 24.04, nur wenn der Installer `/etc/apparmor.d/bwrap-userns-restrict` angelegt hat (dann hat er eine Zeile
   `Undo later` angezeigt): `sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict && sudo rm /etc/apparmor.d/bwrap-userns-restrict`.
   Hat er nur angeboten, eine schon vorhandene Datei neu zu laden, lass diese Datei liegen. Dann gibt es nichts
   rückgängig zu machen. Führe denselben Rücknahmebefehl aus, bevor du auf eine neuere Ubuntu-Version aktualisierst,
   auch wenn du Whisptastic behältst, denn neuere Versionen liefern unter diesem Pfad eine eigene Datei mit. Hat der
   Installer auch das Paket `apparmor-profiles` installiert (er hat den Befehl dann angezeigt), liegen dadurch weitere
   Profildateien in `/etc/apparmor.d/`. `sudo apt purge apparmor-profiles` entfernt sie, wenn nichts anderes das Paket
   braucht.
7. WSL2, nur wenn der Installer die PipeWire-Brücke angelegt hat:
   `rm ~/.config/pipewire/pipewire.conf.d/60-wslg-microphone.conf && systemctl --user restart pipewire wireplumber`.
8. In Pi `/reload`, OMP und die mit einem `*-voice`-Starter gestarteten Agenten neu starten.

Unter macOS `./install-macos.sh --uninstall` aus dem Klon ausführen (und bei Bedarf `~/.config/whisptastic/`
ebenfalls löschen).

Schon gesendete Nachrichten bleiben im normalen Verlauf der Agenten.
