#!/usr/bin/env python3
"""Snapline - schlankes Screenshot-Tool mit Editor fuer GNOME/Wayland (GTK4 + libadwaita)."""
import datetime
import io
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
            tw, th = max(1, rw // PIXEL), max(1, rh // PIXEL)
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
        self.fullscreen()

    def to_img(self, x, y):
        s, ox, oy = self.view
        return (min(max((x - ox) / s, 0), self.iw), min(max((y - oy) / s, 0), self.ih))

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
        Editor(self.app, crop(self.surf, x, y, w, h)).present()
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
        self.tool, self.width = "arrow", 4
        self.color = (0.93, 0.2, 0.2, 1.0)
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
        src.connect("drag-begin", lambda s, d: s.set_icon(self.drag_thumb, 8, 8) if self.drag_thumb else None)
        grip.add_controller(src)
        self.drag_thumb = None
        save = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Speichern (Strg+S)")
        save.connect("clicked", lambda *_: self.save())
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(ICON_DIR)
        pick = Gtk.Button(icon_name="snapline-eyedropper-symbolic", tooltip_text="Farbe vom Bildschirm wählen (I)")
        pick.connect("clicked", lambda *_: self.pick_color())
        header.set_title_widget(grip)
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
            self.copy()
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
        tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(surface_to_png(self.final())))
        cb = self.get_display().get_clipboard()
        cb.set_content(Gdk.ContentProvider.new_for_value(tex))
        self.app.keep_alive_for_clipboard(cb)
        self.toast("Kopiert")

    def copy_and_close(self):
        self.copy()
        self.close()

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

    def save(self):
        os.makedirs(SAVE_DIR, exist_ok=True)
        name = datetime.datetime.now().strftime("Snapline_%Y-%m-%d_%H-%M-%S.png")
        path = os.path.join(SAVE_DIR, name)
        self.final().write_to_png(path)
        self.toast("Gespeichert: " + name)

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
# App
# --------------------------------------------------------------------------
class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.clip_held = False
        self.busy = False

    def do_command_line(self, cl):
        args = cl.get_arguments()[1:]
        if "-h" in args or "--help" in args:
            cl.print_literal("snapline [--area | --full]\n  --area  Bereich aufziehen (Standard)\n  --full  ganzen Bildschirm im Editor öffnen\n")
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
                    Editor(self, surf).present()
                else:
                    Selector(self, surf).present()
            except Exception as e:  # noqa: BLE001
                print("Snapline: Fehler:", e, file=sys.stderr)
            finally:
                self.release()

        try:
            animations_restore()  # Reste eines frueheren Absturzes aufraeumen
            animations_off()
            portal_call("Screenshot", {"interactive": GLib.Variant("b", False)}, done)
        except Exception as e:  # noqa: BLE001
            print("Snapline: Portal-Fehler:", e, file=sys.stderr)
            animations_restore()
            self.busy = False
            self.release()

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
