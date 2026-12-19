# Snapline

Schlankes Screenshot-Tool mit Editor für GNOME unter Wayland (GTK4 + libadwaita), inspiriert von Shottr.

## Funktionen
- Bereich aufziehen (`snapline`) oder ganzen Bildschirm (`snapline --full`)
- Editor: Pfeil, Rechteck, Ellipse, Linie, Stift, Text, Nummern, Textmarker, Verpixeln
- Farbpipette für den Bildschirm, Strichstärke, Rückgängig/Wiederholen
- Symbol im Panel oben rechts mit Menü (Ausschnitt, ganzer Bildschirm, Einstellungen, Beim Anmelden starten, Beenden), gestartet mit `snapline --tray`
- Nach dem Screenshot einstellbar: Editor öffnen, in die Zwischenablage kopieren, speichern (beliebig kombinierbar)
- Lupe beim Aufziehen des Bereichs (mit Koordinaten und Farbwert)
- Speichern als PNG oder JPG, Dateiname per Vorlage (z. B. `Screenshot_%Y-%m-%d_%H-%M-%S`)
- Einstellungen in Reitern (Allgemein, Speichern, Kürzel): Blitz, Strg+C-Verhalten, Standardfarbe/-stärke, Blockgröße, Speicherordner; Tastenkürzel direkt in Snapline ändern
- Kopieren in die Zwischenablage (Strg+C, Enter kopiert und schließt), Speichern (Strg+S), Bild per Drag & Drop in andere Apps ziehen (Fenster schließt sich danach, abschaltbar)

## Installation (Ubuntu mit GNOME)
Das Repository ist privat. Voraussetzung ist eine Einladung als Collaborator und die GitHub-CLI:

```
sudo apt install gh
gh auth login        # GitHub.com -> HTTPS -> im Browser anmelden
gh repo clone opplig/snapline
cd snapline
./install.sh
```
Danach in den GNOME-Einstellungen unter Tastatur → Tastenkürzel ein eigenes Kürzel mit dem Befehl `~/.local/bin/snapline --area` anlegen (z. B. Super+Umschalt+S).

Das Panel-Symbol braucht die GNOME-Erweiterung "AppIndicator" (bei Ubuntu vorinstalliert und aktiv). Starte es mit `snapline --tray` oder über "Snapline" in der Übersicht. Im Menü kann man "Beim Anmelden starten" anhaken.
Nach einem Update der Dateien den Dienst beenden (Menü → Beenden) und neu starten, sonst läuft noch die alte Version.

## Kürzel im Editor
A Pfeil · R Rechteck · O Ellipse · L Linie · P Stift · T Text · N Nummer · H Marker · B Verpixeln · I Pipette
Strg+Z / Strg+Umschalt+Z Rückgängig/Wiederholen · Umschalt beim Malen = gerade Linie

## Hinweise
- Der Aufnahmeblitz von GNOME wird unterdrückt, indem die GNOME-Animationen nur für die Dauer der Aufnahme kurz ausgeschaltet werden.
- Nach dem Kopieren bleibt der Prozess im Hintergrund, bis eine andere App etwas in die Zwischenablage kopiert.
