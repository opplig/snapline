# Snapline

A lightweight screenshot tool with a built-in editor for GNOME on Wayland (GTK4 + libadwaita), inspired by Shottr.

> The app's interface is currently in German.

<p align="center">
  <img src="docs/screenshots/editor.png" alt="Snapline editor with arrow, ellipse, pen, text and numbered markers" width="760">
</p>

## Features
- Select an area (`snapline`) or capture the full screen (`snapline --full`)
- Editor: arrow, rectangle, ellipse, line, pen, text, numbered markers, highlighter, pixelate
- Screen color picker, stroke width, undo/redo
- Panel icon (top right) with a menu: capture area, capture full screen, settings, launch at login, quit. Start it with `snapline --tray`
- Configurable "after screenshot" actions: open editor, copy to clipboard, save (combine as you like)
- Magnifier while selecting an area (with coordinates and color value)
- Zoom (Ctrl+wheel, Ctrl+1 = pixel exact, Ctrl+0 = fit), adjustable text size
- Select tool (V): move, resize, recolor, edit and delete everything you added
- Editable project files (`.snapline`, Ctrl+Shift+S); pixelated areas are burned in there
- Secure redaction in several looks (Settings): mosaic, black mosaic, black bar, soft, erase, stripes. None contains information from the covered content
- Image resolution and file size shown in the editor, settings via Super+, or Ctrl+,
- Show the current screenshot in the file manager
- Offers to register Super+Shift+S on first start
- Save as PNG, lossless WebP, AVIF or JPG, file name from a template (e.g. `Screenshot_%Y-%m-%d_%H-%M-%S`)
- Settings in tabs (General, Save, Shortcuts): flash suppression, Ctrl+C behavior, default color/width, pixelate block size, save folder; global shortcuts can be changed inside Snapline
- Copy to clipboard (Ctrl+C; Enter copies and closes), save (Ctrl+S), drag and drop the image into other apps (the window closes afterwards, can be turned off)

## Installation (Ubuntu with GNOME)
```
git clone https://github.com/opplig/snapline.git
cd snapline
./install.sh
```
The installer installs missing packages (asks for sudo), creates the `snapline` command and the launcher entry.
Then create a custom shortcut in GNOME Settings under Keyboard → Keyboard Shortcuts with the command `~/.local/bin/snapline --area` (e.g. Super+Shift+S). You can also set it later in Snapline's settings (Shortcuts tab).

<img src="docs/screenshots/tray-menu.png" alt="Snapline panel menu: capture area, capture full screen, settings, launch at login, quit" width="231" align="right">

The panel icon requires the GNOME "AppIndicator" extension (preinstalled and enabled on Ubuntu). Start it with `snapline --tray` or by opening "Snapline" from the Activities overview. In its menu you can tick "Launch at login".
After updating the files (e.g. `git pull`), the background service restarts itself with the new version the next time you use Snapline (as long as it is idle). If you move the project folder, run `install.sh` again so the `snapline` launcher points to the new location.

<br clear="right">

## Editor shortcuts
V select · A arrow · R rectangle · O ellipse · L line · P pen · T text · N number · H highlighter · B pixelate · I color picker
Ctrl+Z / Ctrl+Shift+Z undo/redo · Hold Shift while drawing with pen/highlighter = straight line

## Notes
- GNOME's capture flash is suppressed by briefly turning off GNOME animations only for the duration of the capture.
- After copying, the process stays in the background until another app copies something to the clipboard, so the image stays pasteable.
- Wayland restrictions: pinning screenshots on top and scrolling capture are not available yet.

## License
MIT
