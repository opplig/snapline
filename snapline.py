#!/usr/bin/env python3
"""Snapline - schlankes Screenshot-Tool mit Editor fuer GNOME/Wayland (GTK4 + libadwaita)."""
import datetime
import io
import json
import math
import os
import random
import sys

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

APP_ID = "dev.snapline.Snapline"
ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
SAVE_DIR = os.path.expanduser("~/Pictures/Screenshots")
PIXEL = 10  # Blockgroesse fuer Verpixeln
DRAG_DIR = os.path.expanduser("~/.cache/snapline/drag")
CONFIG = os.path.expanduser("~/.config/snapline/settings.json")
DEFAULTS = {"save_dir": SAVE_DIR, "color": "#ed3333", "width": 4, "pixel": 10,
            "suppress_flash": True, "ctrl_c_closes": False,
            "close_after_drag": True, "after_show": True, "after_copy": False, "after_save": False, "save_on_copy": False,
            "magnifier": True, "format": "png", "filename": "Snapline_%Y-%m-%d_%H-%M-%S"}
S = dict(DEFAULTS)


def load_settings():
    try:
        with open(CONFIG) as fh:
            data = json.load(fh)
        for k in DEFAULTS:
            if k in data and isinstance(data[k], type(DEFAULTS[k])):
                S[k] = data[k]
        # Migration der frueheren Einstellung "auto_save"
        old = data.get("auto_save")
        if old == "capture" and "after_save" not in data:
            S["after_save"] = True
        elif old == "copy" and "save_on_copy" not in data:
            S["save_on_copy"] = True
    except (OSError, ValueError):
        pass


def save_settings():
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG, "w") as fh:
        json.dump(S, fh, indent=2)


load_settings()


# --------------------------------------------------------------------------
# Rendering (reines cairo, ohne GTK -> testbar)
# --------------------------------------------------------------------------
def _rect(a):
    p0, p1 = a["pts"][0], a["pts"][-1]
    x, y = min(p0[0], p1[0]), min(p0[1], p1[1])
    return x, y, abs(p1[0] - p0[0]), abs(p1[1] - p0[1])


def _arrow(c, p0, p1, w):
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1:
        return
    ang = math.atan2(dy, dx)
    hl = min(max(14, w * 4.5), length * 0.9)
    hw = hl * 0.55
    bx, by = p1[0] - hl * math.cos(ang), p1[1] - hl * math.sin(ang)
    c.set_line_width(w)
    c.move_to(*p0)
    c.line_to(bx, by)
    c.stroke()
    c.move_to(*p1)
    c.line_to(bx + hw * math.sin(ang), by - hw * math.cos(ang))
    c.line_to(bx - hw * math.sin(ang), by + hw * math.cos(ang))
    c.close_path()
    c.fill()


def draw_annotation(c, a, base):
    t, w = a["type"], a["width"]
    r, g, b, al = a["color"]
    c.save()
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    c.set_line_join(cairo.LINE_JOIN_ROUND)
    c.set_source_rgba(r, g, b, al)
    if t == "arrow":
        _arrow(c, a["pts"][0], a["pts"][-1], w)
    elif t == "line":
        c.set_line_width(w)
        c.move_to(*a["pts"][0])
        c.line_to(*a["pts"][-1])
        c.stroke()
    elif t == "rect":
        x, y, rw, rh = _rect(a)
        c.set_line_width(w)
        c.rectangle(x, y, rw, rh)
        c.stroke()
    elif t == "ellipse":
        x, y, rw, rh = _rect(a)
        if rw > 0 and rh > 0:
            c.save()
            c.translate(x + rw / 2, y + rh / 2)
            c.scale(rw / 2, rh / 2)
            c.arc(0, 0, 1, 0, 2 * math.pi)
            c.restore()
            c.set_line_width(w)
            c.stroke()
    elif t in ("pen", "highlight"):
        if t == "highlight":
            c.set_source_rgba(r, g, b, 0.4)
            c.set_line_cap(cairo.LINE_CAP_SQUARE)
            c.set_line_width(w * 3 + 10)
        else:
            c.set_line_width(w)
        pts = a["pts"]
        c.move_to(*pts[0])
        for p in pts[1:]:
            c.line_to(*p)
        if len(pts) == 1:
            c.line_to(pts[0][0] + 0.1, pts[0][1])
        c.stroke()
    elif t == "text":
        size = 12 + w * 3
        c.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        c.set_font_size(size)
        x, y = a["pts"][0]
        c.move_to(x, y + size)
        c.show_text(a["text"])
    elif t == "number":
        rad = 8 + w * 3
        x, y = a["pts"][0]
        c.arc(x, y, rad, 0, 2 * math.pi)
        c.fill()
        # Heller Hintergrund -> schwarze Ziffer, dunkler Hintergrund -> weisse Ziffer
        bright = r * 0.299 + g * 0.587 + b * 0.114
        fg = 0.0 if bright >= 0.55 else 1.0
        c.set_source_rgba(fg, fg, fg, 1)
        c.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        c.set_font_size(rad * 1.15)
        txt = str(a["num"])
        ext = c.text_extents(txt)
        c.move_to(x - ext.width / 2 - ext.x_bearing, y - ext.height / 2 - ext.y_bearing)
        c.show_text(txt)
    elif t == "blur":
        x, y, rw, rh = _rect(a)
        x, y = int(x), int(y)
        rw, rh = int(rw), int(rh)
        if rw >= 2 and rh >= 2:
            tw, th = max(1, rw // S["pixel"]), max(1, rh // S["pixel"])
            tmp = cairo.ImageSurface(cairo.FORMAT_ARGB32, tw, th)
            tc = cairo.Context(tmp)
            tc.scale(tw / rw, th / rh)
            tc.set_source_surface(base, -x, -y)
            tc.paint()
            c.rectangle(x, y, rw, rh)
            c.clip()
            c.translate(x, y)
            c.scale(rw / tw, rh / th)
            c.set_source_surface(tmp, 0, 0)
            c.get_source().set_filter(cairo.FILTER_NEAREST)
            c.paint()
    c.restore()


def render(base, annots):
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, base.get_width(), base.get_height())
    c = cairo.Context(out)
    c.set_source_surface(base, 0, 0)
    c.paint()
    for a in annots:
        draw_annotation(c, a, base)
    return out


def surface_to_png(surf):
    buf = io.BytesIO()
    surf.write_to_png(buf)
    return buf.getvalue()


def pixbuf_to_surface(pb):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, pb.get_width(), pb.get_height())
    c = cairo.Context(s)
    Gdk.cairo_set_source_pixbuf(c, pb, 0, 0)
    c.paint()
    return s


def crop(surf, x, y, w, h):
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    c = cairo.Context(out)
    c.set_source_surface(surf, -x, -y)
    c.paint()
    return out


def fit(iw, ih, w, h, max_scale):
    s = max(0.01, min(max_scale, (w - 16) / max(iw, 1), (h - 16) / max(ih, 1)))
    return s, (w - iw * s) / 2, (h - ih * s) / 2

def unique_path(folder, stem, ext):
    path = os.path.join(folder, "%s.%s" % (stem, ext))
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, "%s_%d.%s" % (stem, n, ext))
        n += 1
    return path


def make_stem():
    now = datetime.datetime.now()
    try:
        stem = now.strftime(S["filename"].strip() or DEFAULTS["filename"])
    except ValueError:
        stem = now.strftime(DEFAULTS["filename"])
    stem = stem.replace("/", "_").replace("\0", "").strip()
    return stem or now.strftime(DEFAULTS["filename"])


def write_image(surf, path):
    if path.lower().endswith((".jpg", ".jpeg")):
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(surface_to_png(surf)))
        pb = GdkPixbuf.Pixbuf.new_from_stream(stream, None)
        pb.savev(path, "jpeg", ["quality"], ["92"])
    else:
        surf.write_to_png(path)


def save_surface(surf):
    os.makedirs(S["save_dir"], exist_ok=True)
    path = unique_path(S["save_dir"], make_stem(), "jpg" if S["format"] == "jpg" else "png")
    write_image(surf, path)
    return path


def copy_surface(display, surf):
    tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(surface_to_png(surf)))
    cb = display.get_clipboard()
    cb.set_content(Gdk.ContentProvider.new_for_value(tex))
    return cb


def draw_lens(cr, surf, view, mx, my, w, h):
    """Lupe neben dem Mauszeiger: 8-fach vergroessert, mit Koordinaten und Farbwert."""
    s, ox, oy = view
    iw, ih = surf.get_width(), surf.get_height()
    ix, iy = int((mx - ox) / s), int((my - oy) / s)
    if not (0 <= ix < iw and 0 <= iy < ih):
        return
    rad, zoom = 64, 8
    cx, cy = mx + 30 + rad, my + 30 + rad
    if cx + rad + 4 > w:
        cx = mx - 30 - rad
    if cy + rad + 40 > h:
        cy = my - 30 - rad - 24
    cr.save()
    cr.arc(cx, cy, rad, 0, 2 * math.pi)
    cr.clip()
    cr.set_source_rgb(0.1, 0.1, 0.1)
    cr.paint()
    cr.translate(cx, cy)
    cr.scale(zoom, zoom)
    cr.translate(-(ix + 0.5), -(iy + 0.5))
    cr.set_source_surface(surf, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_NEAREST)
    cr.paint()
    cr.restore()
    cr.set_line_width(1)
    cr.set_source_rgba(0, 0, 0, 0.9)
    cr.rectangle(cx - zoom / 2 - 0.5, cy - zoom / 2 - 0.5, zoom + 1, zoom + 1)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.95)
    cr.rectangle(cx - zoom / 2 + 0.5, cy - zoom / 2 + 0.5, zoom - 1, zoom - 1)
    cr.stroke()
    cr.arc(cx, cy, rad, 0, 2 * math.pi)
    cr.set_source_rgba(0, 0, 0, 0.75)
    cr.set_line_width(4)
    cr.stroke_preserve()
    cr.set_source_rgba(1, 1, 1, 1)
    cr.set_line_width(1.5)
    cr.stroke()
    surf.flush()
    data, stride = surf.get_data(), surf.get_stride()
    off = iy * stride + ix * 4
    label = "%d, %d   #%02X%02X%02X" % (ix, iy, data[off + 2], data[off + 1], data[off])
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(12)
    ext = cr.text_extents(label)
    lx, ly = cx - ext.width / 2, cy + rad + 20
    cr.set_source_rgba(0, 0, 0, 0.78)
    cr.rectangle(lx - 7, ly - ext.height - 5, ext.width + 14, ext.height + 11)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 1)
    cr.move_to(lx, ly)
    cr.show_text(label)


# --------------------------------------------------------------------------
# Portal (Screenshot, Farbwahl)
# --------------------------------------------------------------------------
def portal_call(method, options, on_result, parent=""):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    sender = bus.get_unique_name()[1:].replace(".", "_")
    token = "snapline%d" % random.randint(0, 10**9)
    path = "/org/freedesktop/portal/desktop/request/%s/%s" % (sender, token)
    state = {}

    def handler(_c, _s, _p, _i, _sig, params):
        bus.signal_unsubscribe(state["sub"])
        code, results = params.unpack()
        on_result(code, results)

    state["sub"] = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request", "Response",
        path, None, Gio.DBusSignalFlags.NONE, handler)
    options = dict(options)
    options["handle_token"] = GLib.Variant("s", token)
    bus.call(
        "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
        "org.freedesktop.portal.Screenshot", method,
        GLib.Variant("(sa{sv})", (parent, options)), None,
        Gio.DBusCallFlags.NONE, -1, None, None)


# --------------------------------------------------------------------------
# Blitz unterdruecken: GNOME-Animationen nur waehrend der Aufnahme aus
# --------------------------------------------------------------------------
MARKER = os.path.expanduser("~/.cache/snapline/animations-off")


def animations_restore():
    if os.path.exists(MARKER):
        Gio.Settings.new("org.gnome.desktop.interface").set_boolean("enable-animations", True)
        Gio.Settings.sync()
        try:
            os.remove(MARKER)
        except OSError:
            pass


def animations_off():
    st = Gio.Settings.new("org.gnome.desktop.interface")
    if st.get_boolean("enable-animations"):
        os.makedirs(os.path.dirname(MARKER), exist_ok=True)
        open(MARKER, "w").close()
        st.set_boolean("enable-animations", False)
        Gio.Settings.sync()


# --------------------------------------------------------------------------
# Bereichsauswahl
# --------------------------------------------------------------------------
class Selector(Gtk.Window):
    def __init__(self, app, surf):
        super().__init__(application=app)
        self.app, self.surf = app, surf
        self.iw, self.ih = surf.get_width(), surf.get_height()
        self.sel = None  # (x0, y0, x1, y1) in Bildkoordinaten
        self.view = (1, 0, 0)
        self.set_decorated(False)
        self.area = Gtk.DrawingArea()
        self.area.set_draw_func(self.on_draw)
        self.area.set_cursor(Gdk.Cursor.new_from_name("crosshair"))
        self.set_child(self.area)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self.on_begin)
        drag.connect("drag-update", self.on_update)
        drag.connect("drag-end", self.on_end)
        self.area.add_controller(drag)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.mouse = None
        mot = Gtk.EventControllerMotion()
        mot.connect("motion", self.on_motion)
        mot.connect("leave", lambda *_: (setattr(self, "mouse", None), self.area.queue_draw()))
        self.area.add_controller(mot)
        self.fullscreen()

    def to_img(self, x, y):
        s, ox, oy = self.view
        return (min(max((x - ox) / s, 0), self.iw), min(max((y - oy) / s, 0), self.ih))

    def on_motion(self, ctrl, x, y):
        self.mouse = (x, y)
        if S["magnifier"]:
            self.area.queue_draw()

    def on_begin(self, g, x, y):
        self.start = self.to_img(x, y)
        self.sel = (*self.start, *self.start)
        self.area.queue_draw()

    def on_update(self, g, dx, dy):
        ok, sx, sy = g.get_start_point()
        self.sel = (*self.start, *self.to_img(sx + dx, sy + dy))
        self.area.queue_draw()

    def on_end(self, g, dx, dy):
        ok, sx, sy = g.get_start_point()
        self.sel = (*self.start, *self.to_img(sx + dx, sy + dy))
        x0, y0, x1, y1 = self.sel
        w, h = int(abs(x1 - x0)), int(abs(y1 - y0))
        if w < 4 or h < 4:
            self.sel = None
            self.area.queue_draw()
            return
        self.finish(int(min(x0, x1)), int(min(y0, y1)), w, h)

    def on_key(self, ctrl, keyval, keycode, state):
        name = Gdk.keyval_name(keyval)
        if name == "Escape":
            self.close()
            return True
        if name in ("Return", "KP_Enter", "space"):
            self.finish(0, 0, self.iw, self.ih)
            return True
        return False

    def finish(self, x, y, w, h):
        self.app.process_capture(crop(self.surf, x, y, w, h))
        self.close()

    def on_draw(self, area, cr, w, h):
        s = min(w / self.iw, h / self.ih)
        self.view = (s, (w - self.iw * s) / 2, (h - self.ih * s) / 2)
        s, ox, oy = self.view
        cr.save()
        cr.translate(ox, oy)
        cr.scale(s, s)
        cr.set_source_surface(self.surf, 0, 0)
        cr.paint()
        cr.restore()
        if self.sel:
            x0, y0, x1, y1 = self.sel
            x, y = min(x0, x1), min(y0, y1)
            rw, rh = abs(x1 - x0), abs(y1 - y0)
            cr.save()
            cr.translate(ox, oy)
            cr.scale(s, s)
            cr.rectangle(x, y, rw, rh)
            cr.clip()
            cr.set_source_surface(self.surf, 0, 0)
            cr.paint()
            cr.restore()
            cr.rectangle(ox + x * s, oy + y * s, rw * s, rh * s)
            cr.set_source_rgba(0, 0, 0, 0.6)
            cr.set_line_width(3.5)
            cr.stroke_preserve()
            cr.set_source_rgba(1, 1, 1, 1)
            cr.set_line_width(1.5)
            cr.stroke()
            label = "%d x %d" % (rw, rh)
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(13)
            ext = cr.text_extents(label)
            lx = ox + x * s
            ly = max(oy + y * s - 8, 20)
            cr.set_source_rgba(0, 0, 0, 0.75)
            cr.rectangle(lx, ly - ext.height - 6, ext.width + 12, ext.height + 10)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 1)
            cr.move_to(lx + 6, ly)
            cr.show_text(label)
        if S["magnifier"] and self.mouse:
            draw_lens(cr, self.surf, self.view, self.mouse[0], self.mouse[1], w, h)


# --------------------------------------------------------------------------
# Editor
# --------------------------------------------------------------------------
TOOLS = [
    ("arrow", "↗", "Pfeil (A)", "a"),
    ("rect", "▭", "Rechteck (R)", "r"),
    ("ellipse", "◯", "Ellipse (O)", "o"),
    ("line", "╱", "Linie (L)", "l"),
    ("pen", "✎", "Stift (P)", "p"),
    ("text", "T", "Text (T)", "t"),
    ("number", "①", "Nummer (N)", "n"),
    ("highlight", "▮", "Markieren (H)", "h"),
    ("blur", "▦", "Verpixeln (B)", "b"),
]


class Editor(Adw.ApplicationWindow):
    def __init__(self, app, base):
        super().__init__(application=app)
        self.app, self.base = app, base
        self.iw, self.ih = base.get_width(), base.get_height()
        self.annots, self.redo_stack, self.cur = [], [], None
        self.tool, self.width = "arrow", S["width"]
        _c = Gdk.RGBA()
        _c.parse(S["color"])
        self.color = (_c.red, _c.green, _c.blue, 1.0)
        self.view = (1, 0, 0)
        mon = Gdk.Display.get_default().get_monitors().get_item(0)
        self.sf = max(1, mon.get_scale_factor() if mon else 1)
        self.set_title("Snapline")
        self.set_default_size(
            int(min(max(self.iw / self.sf + 60, 760), 1500)),
            int(min(max(self.ih / self.sf + 150, 460), 950)))

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        undo = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Rückgängig (Strg+Z)")
        undo.connect("clicked", lambda *_: self.undo())
        redo = Gtk.Button(icon_name="edit-redo-symbolic", tooltip_text="Wiederholen (Strg+Umschalt+Z)")
        redo.connect("clicked", lambda *_: self.redo())
        header.pack_start(undo)
        header.pack_start(redo)
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Kopieren und schließen (Enter)")
        copy.add_css_class("suggested-action")
        copy.connect("clicked", lambda *_: self.copy_and_close())
        grip = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                       tooltip_text="Bild in eine andere App ziehen")
        grip.set_size_request(320, 34)
        grip.add_css_class("snapline-drag")
        grip.set_halign(Gtk.Align.CENTER)
        inner = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER, hexpand=True)
        inner.append(Gtk.Image(icon_name="list-drag-handle-symbolic", pixel_size=22))
        inner.append(Gtk.Label(label="Bild hier anfassen und ziehen"))
        grip.append(inner)
        grip.set_cursor(Gdk.Cursor.new_from_name("grab"))
        css = Gtk.CssProvider()
        css.load_from_string(
            ".snapline-drag { background: alpha(currentColor, 0.10); border-radius: 9px;"
            " border: 1px dashed alpha(currentColor, 0.35); padding: 2px 14px; }"
            ".snapline-drag:hover { background: alpha(currentColor, 0.18); }")
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        src = Gtk.DragSource()
        src.set_actions(Gdk.DragAction.COPY)
        src.connect("prepare", self.drag_prepare)
        src.connect("drag-begin", self.on_drag_begin)
        grip.add_controller(src)
        self.drag_thumb = None
        save = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Speichern (Strg+S)")
        save.connect("clicked", lambda *_: self.save())
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(ICON_DIR)
        pick = Gtk.Button(icon_name="snapline-eyedropper-symbolic", tooltip_text="Farbe vom Bildschirm wählen (I)")
        pick.connect("clicked", lambda *_: self.pick_color())
        header.set_title_widget(grip)
        menu = Gio.Menu()
        sec1 = Gio.Menu()
        sec1.append("Screenshot Ausschnitt", "win.new-area")
        sec1.append("Ganzer Bildschirm", "win.new-full")
        sec2 = Gio.Menu()
        sec2.append("Einstellungen", "win.prefs")
        menu.append_section(None, sec1)
        menu.append_section(None, sec2)
        for name, cb in (("new-area", lambda *_: self.new_capture("area")),
                         ("new-full", lambda *_: self.new_capture("full")),
                         ("prefs", lambda *_: self.open_prefs())):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menü"))
        header.pack_end(copy)
        header.pack_end(save)
        header.pack_end(pick)
        view.add_top_bar(header)

        bar = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, margin_top=4, margin_bottom=4)
        first = None
        self.tool_buttons = {}
        for tid, label, tip, _k in TOOLS:
            b = Gtk.ToggleButton(label=label, tooltip_text=tip)
            if first is None:
                first = b
                b.set_active(True)
            else:
                b.set_group(first)
            b.connect("toggled", self.on_tool, tid)
            self.tool_buttons[tid] = b
            bar.append(b)
        dlg = Gtk.ColorDialog()
        self.color_btn = Gtk.ColorDialogButton(dialog=dlg)
        rgba = Gdk.RGBA()
        rgba.red, rgba.green, rgba.blue, rgba.alpha = self.color
        self.color_btn.set_rgba(rgba)
        self.color_btn.connect("notify::rgba", self.on_color)
        bar.append(self.color_btn)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 20, 1)
        scale.set_value(self.width)
        scale.set_size_request(110, -1)
        scale.set_draw_value(False)
        scale.set_tooltip_text("Stärke")
        scale.connect("value-changed", lambda s: setattr(self, "width", s.get_value()))
        self.scale_w = scale
        bar.append(scale)
        view.add_top_bar(bar)

        self.area = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.area.set_draw_func(self.on_draw)
        self.area.set_cursor(Gdk.Cursor.new_from_name("crosshair"))
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self.on_begin)
        drag.connect("drag-update", self.on_update)
        drag.connect("drag-end", self.on_end)
        self.area.add_controller(drag)
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.area)
        view.set_content(self.toasts)
        self.set_content(view)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.saved_sig = None

    # --- Zustand ---
    def on_tool(self, btn, tid):
        if btn.get_active():
            self.tool = tid

    def on_color(self, btn, _p):
        c = btn.get_rgba()
        self.color = (c.red, c.green, c.blue, 1.0)

    def toast(self, msg):
        self.toasts.add_toast(Adw.Toast(title=msg, timeout=2))

    def undo(self):
        if self.annots:
            self.redo_stack.append(self.annots.pop())
            self.area.queue_draw()

    def redo(self):
        if self.redo_stack:
            self.annots.append(self.redo_stack.pop())
            self.area.queue_draw()

    def add(self, a):
        self.annots.append(a)
        self.redo_stack.clear()
        self.area.queue_draw()

    # --- Zeichnen ---
    def to_img(self, x, y):
        s, ox, oy = self.view
        return ((x - ox) / s, (y - oy) / s)

    def on_draw(self, area, cr, w, h):
        self.view = fit(self.iw, self.ih, w, h, 1.0 / self.sf)
        s, ox, oy = self.view
        cr.translate(ox, oy)
        cr.scale(s, s)
        cr.set_source_surface(self.base, 0, 0)
        cr.paint()
        for a in self.annots + ([self.cur] if self.cur else []):
            draw_annotation(cr, a, self.base)

    # --- Maus ---
    def new_annot(self, t, p):
        return {"type": t, "pts": [p, p], "color": self.color, "width": self.width}

    def on_begin(self, g, x, y):
        p = self.to_img(x, y)
        self.start_widget = (x, y)
        if self.tool in ("text", "number"):
            return
        a = self.new_annot(self.tool, p)
        if self.tool in ("pen", "highlight"):
            a["pts"] = [p]
        self.cur = a

    def on_update(self, g, dx, dy):
        if not self.cur:
            return
        p = self.to_img(self.start_widget[0] + dx, self.start_widget[1] + dy)
        if self.cur["type"] in ("pen", "highlight"):
            if g.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK:
                self.cur["pts"] = [self.cur["pts"][0], p]  # Umschalt = gerade Linie
            else:
                self.cur["pts"].append(p)
        else:
            self.cur["pts"][1] = p
        self.area.queue_draw()

    def on_end(self, g, dx, dy):
        if self.tool == "number":
            n = sum(1 for a in self.annots if a["type"] == "number") + 1
            a = self.new_annot("number", self.to_img(*self.start_widget))
            a["num"] = n
            self.add(a)
            return
        if self.tool == "text":
            self.ask_text(*self.start_widget)
            return
        a, self.cur = self.cur, None
        if a:
            if a["type"] not in ("pen", "highlight") and math.hypot(dx, dy) < 3:
                self.area.queue_draw()
                return
            self.add(a)

    def ask_text(self, x, y):
        pop = Gtk.Popover()
        pop.set_parent(self.area)
        r = Gdk.Rectangle()
        r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
        pop.set_pointing_to(r)
        entry = Gtk.Entry(placeholder_text="Text eingeben, Enter")
        pop.set_child(entry)
        pt = self.to_img(x, y)

        def done(*_):
            txt = entry.get_text().strip()
            pop.popdown()
            if txt:
                a = self.new_annot("text", pt)
                a["text"] = txt
                self.add(a)

        entry.connect("activate", done)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()
        entry.grab_focus()

    # --- Tastatur ---
    def on_key(self, ctrl, keyval, keycode, state):
        name = (Gdk.keyval_name(keyval) or "").lower()
        ctrl_m = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if ctrl_m and name == "z":
            self.redo() if shift else self.undo()
        elif ctrl_m and name == "y":
            self.redo()
        elif ctrl_m and name == "s":
            self.save()
        elif ctrl_m and name == "c":
            self.copy_and_close() if S["ctrl_c_closes"] else self.copy()
        elif name in ("return", "kp_enter"):
            self.copy_and_close()
        elif name == "escape":
            self.close()
        elif name == "i" and not ctrl_m:
            self.pick_color()
        elif not ctrl_m:
            for tid, _l, _t, key in TOOLS:
                if name == key:
                    self.tool_buttons[tid].set_active(True)
                    return True
            return False
        else:
            return False
        return True

    # --- Ausgabe ---
    def final(self):
        return render(self.base, self.annots)

    def copy(self):
        """Fertiges Bild (mit Markierungen) in die Zwischenablage, Fenster bleibt offen."""
        cb = copy_surface(self.get_display(), self.final())
        self.app.keep_alive_for_clipboard(cb)
        self.toast("Kopiert")
        if S["save_on_copy"]:
            try:
                self.save(quiet=True)
            except OSError as err:
                print("Snapline: Speichern fehlgeschlagen:", err, file=sys.stderr)

    def copy_and_close(self):
        self.copy()
        self.close()

    def new_capture(self, mode):
        """Editor schliessen und neuen Screenshot starten (Editor soll nicht im Bild sein)."""
        app = self.app
        app.hold()
        self.close()

        def go():
            app.capture(mode)
            app.release()
            return False

        GLib.timeout_add(400, go)

    def set_pref(self, key, val):
        S[key] = val
        save_settings()
        if key == "width":
            self.width = val
            self.scale_w.set_value(val)
        elif key == "color":
            c = Gdk.RGBA()
            c.parse(val)
            self.color = (c.red, c.green, c.blue, 1.0)
            self.color_btn.set_rgba(c)

    def open_prefs(self):
        dlg = Adw.PreferencesDialog(title="Einstellungen")
        for page in build_prefs_pages(self, self.set_pref):
            dlg.add(page)
        dlg.present(self)

    def on_drag_begin(self, src, drag):
        if self.drag_thumb:
            src.set_icon(self.drag_thumb, 8, 8)
        # Erfolgreich abgelegt -> Fenster schliessen
        drag.connect("dnd-finished", lambda *_: S["close_after_drag"] and GLib.idle_add(lambda: (self.close(), False)[1]))

    def drag_prepare(self, src, x, y):
        surf = self.final()
        png = surface_to_png(surf)
        os.makedirs(DRAG_DIR, exist_ok=True)
        now = datetime.datetime.now()
        for old in os.listdir(DRAG_DIR):  # Aufraeumen: Dateien aelter als 1 Tag
            p = os.path.join(DRAG_DIR, old)
            try:
                if now.timestamp() - os.path.getmtime(p) > 86400:
                    os.remove(p)
            except OSError:
                pass
        path = os.path.join(DRAG_DIR, now.strftime("Snapline_%Y-%m-%d_%H-%M-%S.png"))
        with open(path, "wb") as fh:
            fh.write(png)
        # Vorschaubild unter dem Mauszeiger
        k = min(1.0, 180.0 / max(surf.get_width(), surf.get_height()))
        th = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, int(surf.get_width() * k)), max(1, int(surf.get_height() * k)))
        tc = cairo.Context(th)
        tc.scale(k, k)
        tc.set_source_surface(surf, 0, 0)
        tc.paint()
        self.drag_thumb = Gdk.Texture.new_from_bytes(GLib.Bytes.new(surface_to_png(th)))
        files = Gdk.FileList.new_from_array([Gio.File.new_for_path(path)])
        tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(files),
            Gdk.ContentProvider.new_for_value(tex)])

    def save(self, quiet=False, raw=False):
        """Bild speichern. raw=True: Original ohne Markierungen. quiet: keine Meldung."""
        sig = "raw" if raw else tuple(id(a) for a in self.annots)
        if quiet and sig == self.saved_sig:
            return  # genau dieser Stand ist schon gespeichert
        path = save_surface(self.base if raw else self.final())
        self.saved_sig = sig
        if not quiet:
            self.toast("Gespeichert: " + os.path.basename(path))

    def pick_color(self):
        def result(code, res):
            if code != 0 or "color" not in res:
                return
            r, g, b = res["color"]
            self.color = (r, g, b, 1.0)
            rgba = Gdk.RGBA()
            rgba.red, rgba.green, rgba.blue, rgba.alpha = self.color
            self.color_btn.set_rgba(rgba)
            hexv = "#%02X%02X%02X" % (round(r * 255), round(g * 255), round(b * 255))
            self.get_display().get_clipboard().set(hexv)
            self.toast("Farbe " + hexv + " kopiert")
        portal_call("PickColor", {}, result)


# --------------------------------------------------------------------------
# Einstellungen (Seite fuer Editor-Dialog und Panel-Fenster)
# --------------------------------------------------------------------------
def apply_pref(key, val):
    S[key] = val
    save_settings()


KB_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
KB_ITEM = KB_SCHEMA + ".custom-keybinding"
KB_BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
MODIFIER_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Super_L", "Super_R",
                 "Meta_L", "Meta_R", "Hyper_L", "Hyper_R", "ISO_Level3_Shift", "Caps_Lock", "Num_Lock"}


def kb_available():
    src = Gio.SettingsSchemaSource.get_default()
    return bool(src and src.lookup(KB_SCHEMA, True) and src.lookup(KB_ITEM, True))


def kb_find(arg):
    """Pfad des eigenen GNOME-Kuerzels, dessen Befehl auf 'snapline <arg>' endet."""
    for p in Gio.Settings.new(KB_SCHEMA).get_strv("custom-keybindings"):
        it = Gio.Settings.new_with_path(KB_ITEM, p)
        if it.get_string("command").strip().endswith("snapline " + arg):
            return p
    return None


def kb_get(arg):
    p = kb_find(arg)
    return Gio.Settings.new_with_path(KB_ITEM, p).get_string("binding") if p else ""


def kb_set(arg, name, binding):
    p = kb_find(arg)
    if not p:
        p = KB_BASE + "snapline-" + arg.strip("-") + "/"
        st = Gio.Settings.new(KB_SCHEMA)
        st.set_strv("custom-keybindings", list(st.get_strv("custom-keybindings")) + [p])
    it = Gio.Settings.new_with_path(KB_ITEM, p)
    it.set_string("name", name)
    it.set_string("command", LAUNCHER + " " + arg)
    it.set_string("binding", binding)
    Gio.Settings.sync()


def accel_label(binding):
    if not binding:
        return "nicht belegt"
    ok, key, mods = Gtk.accelerator_parse(binding)
    return Gtk.accelerator_get_label(key, mods) if ok else binding


def ask_shortcut(parent, title, on_done):
    dlg = Adw.AlertDialog(heading=title, body="Drücke die neue Tastenkombination.\nEsc bricht ab.")
    dlg.add_response("cancel", "Abbrechen")
    keys = Gtk.EventControllerKey()

    def pressed(ctrl, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            dlg.close()
            return True
        if (Gdk.keyval_name(keyval) or "") in MODIFIER_KEYS:
            return True
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if not mods:
            return True
        accel = Gtk.accelerator_name(Gdk.keyval_to_lower(keyval), mods)
        dlg.close()
        on_done(accel)
        return True

    keys.connect("key-pressed", pressed)
    dlg.add_controller(keys)
    dlg.present(parent)


def switch_row(title, subtitle, key, on_pref):
    r = Adw.SwitchRow(title=title, subtitle=subtitle)
    r.set_active(S[key])
    r.connect("notify::active", lambda w, _p: on_pref(key, w.get_active()))
    return r


def build_prefs_pages(parent, on_pref):
    # ---------------- Allgemein ----------------
    general = Adw.PreferencesPage(title="Allgemein", icon_name="preferences-system-symbolic")
    g = Adw.PreferencesGroup(title="Nach dem Screenshot", description="Was nach der Aufnahme automatisch passiert")
    g.add(switch_row("Editor öffnen", "", "after_show", on_pref))
    g.add(switch_row("In Zwischenablage kopieren", "", "after_copy", on_pref))
    g.add(switch_row("Speichern", "Das Original ohne Markierungen", "after_save", on_pref))
    general.add(g)

    g = Adw.PreferencesGroup(title="Aufnahme")
    g.add(switch_row("Aufnahmeblitz unterdrücken",
                     "Schaltet die GNOME-Animationen nur für die Dauer der Aufnahme kurz aus",
                     "suppress_flash", on_pref))
    g.add(switch_row("Lupe beim Aufziehen", "Vergrößerung mit Koordinaten und Farbwert am Mauszeiger",
                     "magnifier", on_pref))
    auto = Adw.SwitchRow(title="Beim Anmelden starten", subtitle="Startet das Panel-Symbol automatisch")
    auto.set_active(autostart_enabled())
    auto.connect("notify::active", lambda w, _p: set_autostart(w.get_active()))
    g.add(auto)
    general.add(g)

    g = Adw.PreferencesGroup(title="Editor")
    g.add(switch_row("Nach dem Ziehen schließen", "Das Fenster schließt sich, sobald das Bild in einer anderen App abgelegt wurde",
                     "close_after_drag", on_pref))
    g.add(switch_row("Strg+C schließt das Fenster", "Sonst kopiert Strg+C nur, und das Fenster bleibt offen",
                     "ctrl_c_closes", on_pref))
    colrow = Adw.ActionRow(title="Standardfarbe")
    cbtn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(), valign=Gtk.Align.CENTER)
    c0 = Gdk.RGBA()
    c0.parse(S["color"])
    cbtn.set_rgba(c0)

    def on_color(b, _p):
        c = b.get_rgba()
        on_pref("color", "#%02x%02x%02x" % (round(c.red * 255), round(c.green * 255), round(c.blue * 255)))

    cbtn.connect("notify::rgba", on_color)
    colrow.add_suffix(cbtn)
    g.add(colrow)
    wrow = Adw.SpinRow.new_with_range(1, 20, 1)
    wrow.set_title("Standard-Strichstärke")
    wrow.set_value(S["width"])
    wrow.connect("notify::value", lambda r, _p: on_pref("width", int(r.get_value())))
    g.add(wrow)
    prow = Adw.SpinRow.new_with_range(4, 40, 1)
    prow.set_title("Blockgröße beim Verpixeln")
    prow.set_value(S["pixel"])
    prow.connect("notify::value", lambda r, _p: on_pref("pixel", int(r.get_value())))
    g.add(prow)
    general.add(g)

    # ---------------- Speichern ----------------
    save = Adw.PreferencesPage(title="Speichern", icon_name="document-save-symbolic")
    g = Adw.PreferencesGroup(title="Ablage")
    frow = Adw.ActionRow(title="Speicherordner", subtitle=S["save_dir"])
    fbtn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Ordner wählen")

    def choose(*_):
        fd = Gtk.FileDialog(title="Speicherordner wählen")

        def done(d, res):
            try:
                folder = d.select_folder_finish(res)
            except GLib.Error:
                return
            if folder and folder.get_path():
                on_pref("save_dir", folder.get_path())
                frow.set_subtitle(folder.get_path())

        fd.select_folder(parent, None, done)

    fbtn.connect("clicked", choose)
    frow.add_suffix(fbtn)
    g.add(frow)
    fmt = Adw.ComboRow(title="Dateiformat")
    fmt.set_model(Gtk.StringList.new(["PNG", "JPG"]))
    fmt.set_selected(1 if S["format"] == "jpg" else 0)
    fmt.connect("notify::selected", lambda r, _p: on_pref("format", "jpg" if r.get_selected() == 1 else "png"))
    g.add(fmt)
    name = Adw.EntryRow(title="Dateiname (ohne Endung)")
    name.set_text(S["filename"])
    name.connect("changed", lambda r: on_pref("filename", r.get_text()))
    g.add(name)
    save.add(g)
    g = Adw.PreferencesGroup(title="Vorlage für den Dateinamen",
                             description="Datum und Uhrzeit mit %Y (Jahr), %m (Monat), %d (Tag), %H (Stunde), "
                                         "%M (Minute), %S (Sekunde). Beispiel: Screenshot_%Y-%m-%d_%H-%M-%S")
    g.add(switch_row("Beim Kopieren im Editor speichern", "Speichert das fertige Bild mit Markierungen",
                     "save_on_copy", on_pref))
    save.add(g)

    # ---------------- Kuerzel ----------------
    keys = Adw.PreferencesPage(title="Kürzel", icon_name="input-keyboard-symbolic")
    g = Adw.PreferencesGroup(title="Tastenkürzel",
                             description="Gelten systemweit und werden in den GNOME-Einstellungen eingetragen")
    if kb_available():
        for arg, title in (("--area", "Ausschnitt aufnehmen"), ("--full", "Ganzen Bildschirm aufnehmen")):
            row = Adw.ActionRow(title=title, subtitle=accel_label(kb_get(arg)))
            btn = Gtk.Button(label="Ändern", valign=Gtk.Align.CENTER)

            def change(_b, arg=arg, title=title, row=row):
                def done(accel):
                    kb_set(arg, "Snapline " + title, accel)
                    row.set_subtitle(accel_label(accel))
                ask_shortcut(parent, title, done)

            btn.connect("clicked", change)
            row.add_suffix(btn)
            g.add(row)
    else:
        g.add(Adw.ActionRow(title="Nicht verfügbar", subtitle="GNOME-Tastenkürzel wurden nicht gefunden"))
    keys.add(g)
    return [general, save, keys]


# --------------------------------------------------------------------------
# Panel-Symbol (StatusNotifierItem + dbusmenu, reines D-Bus ohne Zusatzpakete)
# --------------------------------------------------------------------------
AUTOSTART = os.path.expanduser("~/.config/autostart/dev.snapline.Snapline.desktop")
LAUNCHER = os.path.expanduser("~/.local/bin/snapline")

SNI_XML = """<node><interface name="org.kde.StatusNotifierItem">
<property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
<property name="WindowId" type="u" access="read"/><property name="IconName" type="s" access="read"/>
<property name="IconPixmap" type="a(iiay)" access="read"/><property name="OverlayIconName" type="s" access="read"/>
<property name="OverlayIconPixmap" type="a(iiay)" access="read"/><property name="AttentionIconName" type="s" access="read"/>
<property name="AttentionIconPixmap" type="a(iiay)" access="read"/><property name="AttentionMovieName" type="s" access="read"/>
<property name="ToolTip" type="(sa(iiay)ss)" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
<property name="Menu" type="o" access="read"/><property name="IconThemePath" type="s" access="read"/>
<method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
<signal name="NewIcon"/><signal name="NewStatus"><arg type="s"/></signal>
</interface></node>"""

MENU_XML = """<node><interface name="com.canonical.dbusmenu">
<property name="Version" type="u" access="read"/><property name="TextDirection" type="s" access="read"/>
<property name="Status" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
<method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
<arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>
<method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/>
<arg type="a(ia{sv})" direction="out"/></method>
<method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
<method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/>
<arg type="u" direction="in"/></method>
<method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
<method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
<method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/>
<arg type="ai" direction="out"/></method>
<signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})"/><arg type="a(ias)"/></signal>
<signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
<signal name="ItemActivationRequested"><arg type="i"/><arg type="u"/></signal>
</interface></node>"""

MENU_SIGS = {"label": "s", "type": "s", "enabled": "b", "visible": "b", "toggle-type": "s",
             "toggle-state": "i", "children-display": "s", "shortcut": "aas"}


def autostart_enabled():
    return os.path.exists(AUTOSTART)


def set_autostart(on):
    if on:
        os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
        with open(AUTOSTART, "w") as fh:
            fh.write("[Desktop Entry]\nType=Application\nName=Snapline\n"
                     "Exec=%s --tray\nX-GNOME-Autostart-enabled=true\nNoDisplay=true\n" % LAUNCHER)
    else:
        try:
            os.remove(AUTOSTART)
        except OSError:
            pass


def tray_pixmaps():
    """Weisses Auswahl-Symbol (gestrichelter Rahmen) in zwei Groessen als ARGB-Pixel."""
    out = []
    for size in (24, 48):
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        c = cairo.Context(surf)
        k = size / 24.0
        c.scale(k, k)
        c.set_source_rgba(1, 1, 1, 1)
        c.set_line_width(2)
        c.set_dash([3.2, 2.4])
        c.rectangle(3.5, 4.5, 17, 15)
        c.stroke()
        c.set_dash([])
        c.set_line_width(2.2)
        c.set_line_cap(cairo.LINE_CAP_ROUND)
        c.move_to(15, 15)
        c.line_to(20.5, 20.5)
        c.stroke()
        raw = bytes(surf.get_data())
        px = bytearray()
        for i in range(0, len(raw), 4):
            a = raw[i + 3]
            px += bytes((a, 255, 255, 255) if a else (0, 0, 0, 0))
        out.append((size, size, bytes(px)))
    return out


class Tray:
    ITEMS = [
        (1, {"label": "Ausschnitt aufnehmen", "shortcut": [["Super", "Shift", "s"]]}),
        (2, {"label": "Ganzen Bildschirm aufnehmen"}),
        (3, {"type": "separator"}),
        (4, {"label": "Einstellungen"}),
        (5, {"label": "Beim Anmelden starten", "toggle-type": "checkmark"}),
        (6, {"type": "separator"}),
        (7, {"label": "Beenden"}),
    ]

    def __init__(self, app):
        self.app = app
        self.revision = 1
        self.pixmaps = tray_pixmaps()
        self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.name = "org.freedesktop.StatusNotifierItem-%d-1" % os.getpid()
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self.conn.register_object("/StatusNotifierItem", sni, self.sni_call, self.sni_get, lambda *a: False)
        self.conn.register_object("/MenuBar", menu, self.menu_call, self.menu_get, lambda *a: False)
        Gio.bus_own_name_on_connection(self.conn, self.name, Gio.BusNameOwnerFlags.NONE, None, None)
        Gio.bus_watch_name_on_connection(self.conn, "org.kde.StatusNotifierWatcher",
                                         Gio.BusNameWatcherFlags.NONE, self.on_watcher, None)

    def on_watcher(self, conn, name, owner):
        conn.call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher", "org.kde.StatusNotifierWatcher",
                  "RegisterStatusNotifierItem", GLib.Variant("(s)", (self.name,)), None,
                  Gio.DBusCallFlags.NONE, -1, None, None)

    # --- StatusNotifierItem ---
    def sni_get(self, conn, sender, path, iface, prop):
        pix = GLib.Variant("a(iiay)", self.pixmaps)
        empty = GLib.Variant("a(iiay)", [])
        table = {
            "Category": GLib.Variant("s", "ApplicationStatus"), "Id": GLib.Variant("s", "snapline"),
            "Title": GLib.Variant("s", "Snapline"), "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("u", 0), "IconName": GLib.Variant("s", ""), "IconPixmap": pix,
            "OverlayIconName": GLib.Variant("s", ""), "OverlayIconPixmap": empty,
            "AttentionIconName": GLib.Variant("s", ""), "AttentionIconPixmap": empty,
            "AttentionMovieName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], "Snapline", "")),
            "ItemIsMenu": GLib.Variant("b", True), "Menu": GLib.Variant("o", "/MenuBar"),
            "IconThemePath": GLib.Variant("s", ""),
        }
        return table.get(prop)

    def sni_call(self, conn, sender, path, iface, method, params, inv):
        inv.return_value(None)

    # --- dbusmenu ---
    def props(self, item_id):
        if item_id == 0:
            raw = {"children-display": "submenu"}
        else:
            raw = dict(dict(self.ITEMS)[item_id])
            if item_id == 5:
                raw["toggle-state"] = 1 if autostart_enabled() else 0
        return {k: GLib.Variant(MENU_SIGS[k], v) for k, v in raw.items()}

    def layout(self, parent):
        if parent == 0:
            kids = [GLib.Variant("(ia{sv}av)", (i, self.props(i), [])) for i, _ in self.ITEMS]
            return (0, self.props(0), kids)
        return (parent, self.props(parent), [])

    def menu_get(self, conn, sender, path, iface, prop):
        return {"Version": GLib.Variant("u", 3), "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"), "IconThemePath": GLib.Variant("as", [])}.get(prop)

    def menu_call(self, conn, sender, path, iface, method, params, inv):
        if method == "GetLayout":
            parent = params.unpack()[0]
            inv.return_value(GLib.Variant("(u(ia{sv}av))", (self.revision, self.layout(parent))))
        elif method == "GetGroupProperties":
            ids = params.unpack()[0] or [i for i, _ in self.ITEMS]
            inv.return_value(GLib.Variant("(a(ia{sv}))", ([(i, self.props(i)) for i in ids],)))
        elif method == "GetProperty":
            item_id, name = params.unpack()
            inv.return_value(GLib.Variant("(v)", (self.props(item_id)[name],)))
        elif method == "Event":
            item_id, event, _data, _ts = params.unpack()
            if event == "clicked":
                self.activate(item_id)
            inv.return_value(None)
        elif method == "EventGroup":
            for item_id, event, _d, _t in params.unpack()[0]:
                if event == "clicked":
                    self.activate(item_id)
            inv.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            inv.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            inv.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            inv.return_value(None)

    def activate(self, item_id):
        # kurze Verzoegerung, damit das Panel-Menue nicht im Screenshot landet
        if item_id == 1:
            GLib.timeout_add(450, lambda: (self.app.capture("area"), False)[1])
        elif item_id == 2:
            GLib.timeout_add(450, lambda: (self.app.capture("full"), False)[1])
        elif item_id == 4:
            GLib.idle_add(lambda: (self.app.show_prefs(), False)[1])
        elif item_id == 5:
            set_autostart(not autostart_enabled())
            self.revision += 1
            self.conn.emit_signal(None, "/MenuBar", "com.canonical.dbusmenu", "LayoutUpdated",
                                  GLib.Variant("(ui)", (self.revision, 0)))
        elif item_id == 7:
            GLib.idle_add(lambda: (self.app.quit(), False)[1])


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------
class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.clip_held = False
        self.busy = False
        self.tray = None
        self.prefs_win = None
        self.restarting = False
        self.start_mtime = self.file_mtime()

    @staticmethod
    def file_mtime():
        try:
            return os.stat(os.path.abspath(__file__)).st_mtime
        except OSError:
            return None

    def maybe_restart(self, args, cl):
        """Wurde snapline.py seit dem Start geaendert (z.B. git pull), startet sich der Dienst
        neu und fuehrt den Aufruf im neuen Code aus. Nur im Leerlauf, sonst bleibt der alte Code."""
        now = self.file_mtime()
        if self.restarting or now is None or now == self.start_mtime:
            return False
        if self.busy or self.clip_held or self.get_windows():
            return False
        new = ["--tray"] if self.tray else []
        rest = [a for a in args if a != "--tray"]
        if "--tray" in args and not rest:
            pass
        elif "--full" in rest or "-f" in rest:
            new.append("--full")
        else:
            new.append("--area")
        self.restarting = True
        cl.set_exit_status(0)
        n_user = len(sys.argv) - 1
        base = sys.orig_argv[:len(sys.orig_argv) - n_user]

        def go():
            try:
                os.execv(sys.executable, [sys.executable] + base[1:] + new)
            except OSError as e:  # noqa: BLE001
                print("Snapline: Neustart fehlgeschlagen:", e, file=sys.stderr)
                self.restarting = False
            return False
        GLib.timeout_add(200, go)
        return True

    def start_tray(self):
        if self.tray is None:
            self.hold()  # Hintergrunddienst: Prozess bleibt am Leben
            self.tray = Tray(self)

    def show_prefs(self):
        if self.prefs_win is None:
            win = Adw.PreferencesWindow(application=self, title="Snapline – Einstellungen", default_width=560, default_height=620)
            for page in build_prefs_pages(win, apply_pref):
                win.add(page)
            win.connect("close-request", lambda *_: setattr(self, "prefs_win", None) or False)
            self.prefs_win = win
        self.prefs_win.present()

    def do_command_line(self, cl):
        args = cl.get_arguments()[1:]
        if not ("-h" in args or "--help" in args) and self.maybe_restart(args, cl):
            return 0
        if "--tray" in args:
            self.start_tray()
            if not ("--area" in args or "--full" in args):
                return 0
        if "-h" in args or "--help" in args:
            cl.print_literal("snapline [--area | --full | --tray]\n  --area  Bereich aufziehen (Standard)\n  --full  ganzen Bildschirm im Editor öffnen\n  --tray  Symbol im Panel (Hintergrunddienst)\n")
            return 0
        self.capture("full" if ("--full" in args or "-f" in args) else "area")
        return 0

    def capture(self, mode):
        if self.busy:
            return
        self.busy = True
        self.hold()

        def done(code, res):
            self.busy = False
            GLib.timeout_add(700, lambda: (animations_restore(), False)[1])
            try:
                if code != 0 or "uri" not in res:
                    return
                path = Gio.File.new_for_uri(res["uri"]).get_path()
                surf = pixbuf_to_surface(GdkPixbuf.Pixbuf.new_from_file(path))
                try:
                    os.remove(path)  # Zwischenaufnahme des Portals
                except OSError:
                    pass
                if mode == "full":
                    self.process_capture(surf)
                else:
                    Selector(self, surf).present()
            except Exception as e:  # noqa: BLE001
                print("Snapline: Fehler:", e, file=sys.stderr)
            finally:
                self.release()

        try:
            animations_restore()  # Reste eines frueheren Absturzes aufraeumen
            if S["suppress_flash"]:
                animations_off()
            portal_call("Screenshot", {"interactive": GLib.Variant("b", False)}, done)
        except Exception as e:  # noqa: BLE001
            print("Snapline: Portal-Fehler:", e, file=sys.stderr)
            animations_restore()
            self.busy = False
            self.release()

    def notify(self, text):
        try:
            n = Gio.Notification.new("Snapline")
            n.set_body(text)
            self.send_notification("snapline-capture", n)
        except Exception as err:  # noqa: BLE001
            print("Snapline: Benachrichtigung fehlgeschlagen:", err, file=sys.stderr)
        self.hold()  # Meldung noch zustellen lassen, dann beenden
        GLib.timeout_add(1500, lambda: (self.release(), False)[1])

    def process_capture(self, surf):
        """Nach der Aufnahme: je nach Einstellung kopieren, speichern, Editor zeigen."""
        msgs = []
        if S["after_copy"]:
            cb = copy_surface(Gdk.Display.get_default(), surf)
            self.keep_alive_for_clipboard(cb)
            msgs.append("In die Zwischenablage kopiert")
        if S["after_save"]:
            try:
                msgs.append("Gespeichert: " + os.path.basename(save_surface(surf)))
            except OSError as err:
                msgs.append("Speichern fehlgeschlagen: %s" % err)
        if S["after_show"] or not msgs:
            Editor(self, surf).present()
        else:
            self.notify(". ".join(msgs))

    def keep_alive_for_clipboard(self, cb):
        """Prozess am Leben halten, solange unser Bild in der Zwischenablage liegt."""
        if self.clip_held:
            return
        self.clip_held = True
        self.hold()

        def changed(c):
            if not c.is_local() and self.clip_held:
                self.clip_held = False
                self.release()

        cb.connect("changed", changed)


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
