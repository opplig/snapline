#!/bin/sh
# Installiert Snapline fuer den aktuellen Benutzer (Ubuntu/GNOME).
set -e
DIR=$(cd "$(dirname "$0")" && pwd)

if ! python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); gi.require_foreign('cairo'); import PIL" 2>/dev/null; then
    echo "Fehlende Pakete werden installiert (sudo noetig) ..."
    sudo apt install -y python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0 python3-pil webp-pixbuf-loader
fi

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
printf '#!/bin/sh\nexec python3 "%s/snapline.py" "$@"\n' "$DIR" > "$HOME/.local/bin/snapline"
chmod +x "$HOME/.local/bin/snapline"

cat > "$HOME/.local/share/applications/dev.snapline.Snapline.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Snapline
Comment=Screenshot-Tool mit Editor
Exec=$HOME/.local/bin/snapline --tray %f
MimeType=application/x-snapline;
Icon=applets-screenshooter
Terminal=false
Categories=Utility;Graphics;
StartupNotify=false
Actions=Area;Full;

[Desktop Action Area]
Name=Ausschnitt aufnehmen
Exec=$HOME/.local/bin/snapline --area

[Desktop Action Full]
Name=Ganzen Bildschirm aufnehmen
Exec=$HOME/.local/bin/snapline --full
EOF

mkdir -p "$HOME/.local/share/mime/packages"
cat > "$HOME/.local/share/mime/packages/snapline.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-snapline">
    <comment>Snapline-Projekt</comment>
    <glob pattern="*.snapline" weight="80"/>
  </mime-type>
</mime-info>
EOF
update-mime-database "$HOME/.local/share/mime" 2>/dev/null || true
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

echo "Fertig. Panel-Symbol starten: snapline --tray   (oder \"Snapline\" in der Übersicht öffnen)"
echo "Direkt aufnehmen: snapline   (Bereich)  /  snapline --full   (ganzer Bildschirm)"
echo "Tipp: In den GNOME-Einstellungen unter Tastatur > Tastenkuerzel ein eigenes Kuerzel"
echo "      mit dem Befehl '$HOME/.local/bin/snapline --area' anlegen, z.B. Super+Umschalt+S."
echo "Falls ~/.local/bin nicht im PATH ist: einmal ab- und wieder anmelden."
