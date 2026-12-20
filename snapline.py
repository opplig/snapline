#!/usr/bin/env python3
"""Snapline - schlankes Screenshot-Tool mit Editor fuer GNOME/Wayland (GTK4 + libadwaita)."""
import copy
import datetime
import functools
import importlib.util
import io
import json
import math
import os
import random
import sys
import threading
import zipfile

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Graphene, Gsk, Gtk  # noqa: E402

APP_ID = "dev.snapline.Snapline"
ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
SAVE_DIR = os.path.expanduser("~/Pictures/Screenshots")
PIXEL = 10  # Blockgroesse fuer Verpixeln
DRAG_DIR = os.path.expanduser("~/.cache/snapline/drag")
CONFIG = os.path.expanduser("~/.config/snapline/settings.json")
DEFAULTS = {"save_dir": SAVE_DIR, "color": "#ed3333", "width": 4, "pixel": 10,
            "suppress_flash": True, "ctrl_c_closes": False,
            "close_after_drag": True, "after_show": True, "after_copy": False, "after_save": False, "save_on_copy": False,
            "magnifier": True, "asked_shortcut": False, "text_size": 24, "redact_style": "mosaic", "format": "png", "filename": "Snapline_%Y-%m-%d_%H-%M-%S"}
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


@functools.lru_cache(maxsize=256)
def _ink_center(txt, size):
    """Waagrechter Schwerpunkt der Ziffernflaeche, relativ zum Schreibanfang."""
    dim = int(size * (len(txt) + 2)) + 4
    tmp = cairo.ImageSurface(cairo.FORMAT_A8, dim, dim)
    c = cairo.Context(tmp)
    c.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    c.set_font_size(size)
    c.move_to(size / 2, size * 1.5)
    c.show_text(txt)
    tmp.flush()
    data, stride = tmp.get_data().tobytes(), tmp.get_stride()
    total = weighted = 0
    for y in range(dim):
        for x, v in enumerate(data[y * stride:y * stride + dim]):
            total += v
            weighted += v * (x + 0.5)
    return weighted / total - size / 2 if total else 0.0


def text_size(a):
    return a.get("size", 12 + a["width"] * 3)


def draw_annotation(c, a, base, hidden=()):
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
        size = text_size(a)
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
        # Mitte zwischen Umriss und Schwerpunkt: sonst wirkt vor allem die "1" nach rechts gerutscht
        mid = (ext.x_bearing + ext.width / 2 + _ink_center(txt, rad * 1.15)) / 2
        c.move_to(x - mid, y - ext.height / 2 - ext.y_bearing)
        c.text_path(txt)  # als Pfad: kein Einrasten aufs Pixelraster
        c.fill()
    elif t == "blur":
        _redact(c, a, base, hidden)
    c.restore()


REDACT_STYLES = [
    ("mosaic", "Mosaik in Umgebungsfarbe"),
    ("mosaic_dark", "Mosaik schwarz"),
    ("black", "Schwarzer Balken"),
    ("soft", "Weichzeichner-Optik"),
    ("fill", "Ausradieren (Umgebungsfarbe)"),
    ("stripes", "Schraffur"),
]


@functools.lru_cache(maxsize=16)
def _pattern(nx, ny, seed, rgb, spread):
    """Zufallsmuster mit einem Pixel pro Block."""
    noise = random.Random(seed).randbytes(nx * ny)
    buf = bytearray(b"\xff") * (nx * ny * 4)
    for channel, v in enumerate(reversed(rgb)):  # Speicherfolge BGR
        table = bytes(int(min(1.0, max(0.0, v + (i / 127.5 - 1) * spread)) * 255) for i in range(256))
        buf[channel::4] = noise.translate(table)
    return cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, nx, ny, nx * 4)


def _redact_box(a, iw, ih):
    x, y, rw, rh = _rect(a)
    return (max(0, int(math.floor(x))), max(0, int(math.floor(y))),
            min(iw, int(math.ceil(x + rw))), min(ih, int(math.ceil(y + rh))))


def redacted_boxes(annots, base):
    return [_redact_box(a, base.get_width(), base.get_height()) for a in annots if a["type"] == "blur"]


def _redact(c, a, base, hidden=()):
    """Verdeckt einen Bereich OHNE Information aus dem verdeckten Inhalt: Farben stammen hoechstens
    vom Median eines Rings ausserhalb des Rechtecks, Muster sind Zufall. Nichts ist rekonstruierbar."""
    x0, y0, x1, y1 = _redact_box(a, base.get_width(), base.get_height())
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    style = a.get("style", "mosaic")
    c.save()
    c.set_antialias(cairo.ANTIALIAS_NONE)
    c.rectangle(x0, y0, x1 - x0, y1 - y0)
    c.clip()
    if style == "black":
        c.set_source_rgb(0, 0, 0)
        c.paint()
    elif style == "stripes":
        c.set_source_rgb(0.12, 0.12, 0.12)
        c.paint()
        c.set_source_rgb(0.32, 0.32, 0.32)
        c.set_line_width(7)
        for x in range(x0 - (y1 - y0), x1, 20):
            c.move_to(x, y1)
            c.line_to(x + (y1 - y0), y0)
        c.stroke()
    elif style == "fill":
        c.set_source_rgb(*_ring_color(base, x0, y0, x1, y1, hidden))
        c.paint()
    else:
        block = max(4, int(a.get("block", S["pixel"])))
        soft = style == "soft"
        if soft:
            block = int(block * 1.6)
        rgb = (0.09, 0.09, 0.09) if style == "mosaic_dark" else _ring_color(base, x0, y0, x1, y1, hidden)
        nx, ny = -(-(x1 - x0) // block), -(-(y1 - y0) // block)
        c.translate(x0, y0)
        c.scale(block, block)
        c.set_source_surface(_pattern(nx, ny, a.get("seed", 0), rgb, 0.22 if soft else 0.16), 0, 0)
        c.get_source().set_filter(cairo.FILTER_BILINEAR if soft else cairo.FILTER_NEAREST)
        c.get_source().set_extend(cairo.EXTEND_PAD)
        c.paint()
    c.restore()


def _ring_color(base, x0, y0, x1, y1, hidden):
    """hidden: alle verdeckten Rechtecke; deren Pixel zaehlen nie mit."""
    iw, ih = base.get_width(), base.get_height()
    base.flush()
    data, stride = base.get_data(), base.get_stride()
    ring = []
    for px in range(x0 - 3, x1 + 3, 3):
        ring += [(px, y0 - 3), (px, y1 + 2)]
    for py in range(y0, y1, 3):
        ring += [(x0 - 3, py), (x1 + 2, py)]
    cols = [data[qy * stride + qx * 4: qy * stride + qx * 4 + 3].tobytes()
            for qx, qy in ring if 0 <= qx < iw and 0 <= qy < ih
            and not any(l <= qx < r and t <= qy < b for l, t, r, b in hidden)]
    if not cols:
        return (0.5, 0.5, 0.5)
    mid = len(cols) // 2
    b, g, r = (sorted(col[i] for col in cols)[mid] / 255.0 for i in range(3))
    return (r, g, b)


def burn_redactions(base, annots):
    """Kopie des Originals, in der alle verpixelten Bereiche endgueltig ueberschrieben sind."""
    return render(base, [a for a in annots if a["type"] == "blur"])


# --------------------------------------------------------------------------
# Objekte: Umriss, Treffer, Verschieben
# --------------------------------------------------------------------------
BOXED = ("rect", "ellipse", "blur")


def bounds(a):
    t, w = a["type"], a["width"]
    if t == "text":
        size = text_size(a)
        c = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
        c.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        c.set_font_size(size)
        x, y = a["pts"][0]
        return x, y, c.text_extents(a["text"]).x_advance, size * 1.25
    if t == "number":
        rad = 8 + w * 3
        x, y = a["pts"][0]
        return x - rad, y - rad, 2 * rad, 2 * rad
    xs, ys = [p[0] for p in a["pts"]], [p[1] for p in a["pts"]]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    k = 0 if l2 == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - a[0] - k * dx, p[1] - a[1] - k * dy)


def hit_test(annots, p, tol):
    """Index des obersten getroffenen Objekts. Linien und Raender gehen vor Flaechen."""
    inside = None
    for i in range(len(annots) - 1, -1, -1):
        a = annots[i]
        t, pts = a["type"], a["pts"]
        x, y, w, h = bounds(a)
        in_box = x - tol <= p[0] <= x + w + tol and y - tol <= p[1] <= y + h + tol
        if t in ("arrow", "line", "pen", "highlight"):
            reach = tol + (a["width"] * 1.5 + 5 if t == "highlight" else a["width"] / 2)
            segs = list(zip(pts, pts[1:])) or [(pts[0], pts[0])]
            if any(_seg_dist(p, s0, s1) <= reach for s0, s1 in segs):
                return i
        elif in_box:
            if t in ("text", "number", "blur"):
                return i
            x2, y2 = x + w, y + h
            edges = (((x, y), (x2, y)), ((x2, y), (x2, y2)), ((x2, y2), (x, y2)), ((x, y2), (x, y)))
            if any(_seg_dist(p, s0, s1) <= tol + a["width"] / 2 for s0, s1 in edges):
                return i
            if inside is None:
                inside = i
    return inside


def handles(a):
    if a["type"] in ("arrow", "line"):
        return [tuple(a["pts"][0]), tuple(a["pts"][-1])]
    if a["type"] in BOXED:
        x, y, w, h = bounds(a)
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    return []


def moved(a, dx, dy):
    out = dict(a)
    out["pts"] = [(px + dx, py + dy) for px, py in a["pts"]]
    return out


def resized(a, idx, p):
    out = dict(a)
    if a["type"] in BOXED:
        out["pts"] = [handles(a)[(idx + 2) % 4], p]  # gegenueberliegende Ecke bleibt
    else:
        out["pts"] = [p, a["pts"][-1]] if idx == 0 else [a["pts"][0], p]
    return out


# --------------------------------------------------------------------------
# Bearbeitbare Projektdatei (.snapline = ZIP mit Bild und Objekten)
# --------------------------------------------------------------------------
TYPES = ("arrow", "rect", "ellipse", "line", "pen", "text", "number", "highlight", "blur")


def save_project(path, base, annots):
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr("base.png", surface_to_png(burn_redactions(base, annots)))
        z.writestr("annots.json", json.dumps(annots))
    os.replace(tmp, path)


def load_project(path):
    with zipfile.ZipFile(path) as z:
        png, annots = z.read("base.png"), json.loads(z.read("annots.json"))
    for a in annots:
        if a["type"] not in TYPES or not a["pts"] or len(a["color"]) != 4:
            raise ValueError("unbekanntes Objekt")
        a["width"] = float(a["width"])
        a["pts"] = [(float(x), float(y)) for x, y in a["pts"]]
        if a["type"] == "text":
            a["text"] = str(a["text"])
            a["size"] = float(text_size(a))
        if a["type"] == "number":
            a["num"] = int(a["num"])
    loader = GdkPixbuf.PixbufLoader()
    loader.write(png)
    loader.close()
    return pixbuf_to_surface(loader.get_pixbuf()), annots


def render(base, annots):
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, base.get_width(), base.get_height())
    c = cairo.Context(out)
    c.set_source_surface(base, 0, 0)
    c.paint()
    hidden = redacted_boxes(annots, base)
    for a in annots:
        draw_annotation(c, a, base, hidden)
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


PAD = 12  # Rand rund ums Bild im Editor


def fit(iw, ih, w, h, max_scale):
    s = max(0.01, min(max_scale, (w - 2 * PAD) / max(iw, 1), (h - 2 * PAD) / max(ih, 1)))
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


def _writable(name):
    return any(f.get_name() == name and f.is_writable() for f in GdkPixbuf.Pixbuf.get_formats())


@functools.lru_cache(maxsize=1)
def available_formats():
    out = [("png", "PNG (verlustfrei)")]
    # PIL erst laden, wenn es wirklich gebraucht wird (schnellerer Start)
    if importlib.util.find_spec("PIL") is not None:
        from PIL import features
        if features.check("webp"):
            out.append(("webp", "WebP (verlustfrei, kleiner als PNG)"))
    if _writable("avif"):
        out.append(("avif", "AVIF (mit Verlust)"))
    out.append(("jpg", "JPG (mit Verlust)"))
    return out


def current_format():
    return S["format"] if S["format"] in dict(available_formats()) else "png"


def pixels(surf):
    """Kopie der Bilddaten: (BGRA-Bytes, Breite, Hoehe). Gefahrlos an einen Thread uebergebbar."""
    surf.flush()
    return bytes(surf.get_data()), surf.get_width(), surf.get_height()


def encode(pix, ext):
    raw, w, h = pix
    if ext == "webp":
        from PIL import Image
        out = io.BytesIO()
        Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", w * 4, 1).save(
            out, "WEBP", lossless=True, quality=60, method=3)
        return out.getvalue()
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
    pb = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes(rgb)), GdkPixbuf.Colorspace.RGB,
                                         False, 8, w, h, w * 3)
    kind, key, val = {"png": ("png", "compression", "6"), "avif": ("avif", "quality", "80"),
                      "jpg": ("jpeg", "quality", "92")}[ext]
    ok, data = pb.save_to_bufferv(kind, [key], [val])
    return bytes(data)


def write_image(surf, path):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    data = encode(pixels(surf), "jpg" if ext == "jpeg" else ext)
    with open(path, "wb") as fh:
        fh.write(data)


def save_surface(surf, data=None):
    """data: bereits im aktuellen Format kodiertes Bild, spart das erneute Kodieren."""
    os.makedirs(S["save_dir"], exist_ok=True)
    ext = current_format()
    path = unique_path(S["save_dir"], make_stem(), ext)
    if data is None:
        write_image(surf, path)
    else:
        with open(path, "wb") as fh:
            fh.write(data)
    return path


def human_size(n):
    if n < 1024 * 1024:
        return "%d KB" % max(1, round(n / 1024))
    return ("%.1f MB" % (n / 1048576)).replace(".", ",")


def texture_of(surf):
    """Cairo-Flaeche ohne Umweg ueber PNG als GPU-Textur."""
    raw, w, h = pixels(surf)
    return Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, GLib.Bytes.new(raw), w * 4)


def draw_texture(snap, tex, x, y, iw, ih, s, ds):
    """Bild bei (x, y) im Massstab s zeichnen. ds = Bildschirmskalierung (z.B. 1.7).
    Gezeichnet wird in echten Bildschirmpixeln: mit Rechtecken in logischen Einheiten verstuemmelt
    GTK bei gebrochener Skalierung die Schrift."""
    z = s * ds  # Bildschirmpixel je Bildpixel
    snap.save()
    snap.translate(Graphene.Point().init(x, y))
    snap.scale(1 / ds, 1 / ds)
    rect = grect(0, 0, iw * z, ih * z)
    if z >= 2.999 or (z >= 1.999 and abs(z - round(z)) < 0.001):
        snap.append_scaled_texture(tex, Gsk.ScalingFilter.NEAREST, rect)  # harte Pixel beim Vergroessern
    elif z < 0.5:
        snap.append_scaled_texture(tex, Gsk.ScalingFilter.TRILINEAR, rect)
    else:
        snap.append_texture(tex, rect)
    snap.restore()


def grect(x, y, w, h):
    return Graphene.Rect().init(x, y, w, h)


class Canvas(Gtk.Widget):
    """Zeichenflaeche, die das Bild als Textur von der GPU skalieren laesst."""

    def __init__(self, paint, on_resize=None):
        super().__init__(hexpand=True, vexpand=True)
        self.paint, self.on_resize = paint, on_resize
        self.set_overflow(Gtk.Overflow.HIDDEN)

    def do_snapshot(self, snap):
        self.paint(snap, self.get_width(), self.get_height())

    def do_size_allocate(self, w, h, baseline):
        child = self.get_first_child()
        while child:  # Text-Popover mitfuehren
            if isinstance(child, Gtk.Popover):
                child.present()
            child = child.get_next_sibling()
        if self.on_resize:
            GLib.idle_add(lambda: (self.on_resize(), False)[1])


def copy_surface(display, surf):
    cb = display.get_clipboard()
    cb.set_content(Gdk.ContentProvider.new_for_value(texture_of(surf)))  # PNG erst beim Einfuegen
    return cb


def draw_lens(cr, surf, view, mx, my, w, h, rad=64, zoom=8, picker=False):
    """Lupe neben dem Mauszeiger, mit Koordinaten und Farbwert (picker: mit Farbfeld und RGB)."""
    s, ox, oy = view
    iw, ih = surf.get_width(), surf.get_height()
    ix, iy = int((mx - ox) / s), int((my - oy) / s)
    if not (0 <= ix < iw and 0 <= iy < ih):
        return
    cx, cy = mx + 30 + rad, my + 30 + rad
    if cx + rad + 4 > w:
        cx = mx - 30 - rad
    if cy + rad + (90 if picker else 40) > h:
        cy = my - 30 - rad - (74 if picker else 24)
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
    r, g, b = data[off + 2], data[off + 1], data[off]
    label = "%d, %d   #%02X%02X%02X" % (ix, iy, r, g, b)
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(12)
    if picker:
        lines = ["#%02X%02X%02X" % (r, g, b), "RGB %d, %d, %d" % (r, g, b)]
        bw, bx, by = 172, cx - 86, cy + rad + 10
        cr.set_source_rgba(0, 0, 0, 0.82)
        cr.rectangle(bx, by, bw, 48)
        cr.fill()
        cr.set_source_rgb(r / 255, g / 255, b / 255)
        cr.rectangle(bx + 6, by + 6, 36, 36)
        cr.fill_preserve()
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(1)
        cr.stroke()
        for n, line in enumerate(lines):
            cr.move_to(bx + 52, by + 20 + n * 19)
            cr.show_text(line)
        return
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
def _drop_screen(win):
    GLib.idle_add(lambda: (setattr(win, "surf", None), setattr(win, "tex", None), False)[2])


class Selector(Gtk.Window):
    def __init__(self, app, surf):
        super().__init__(application=app)
        self.app, self.surf = app, surf
        self.iw, self.ih = surf.get_width(), surf.get_height()
        self.sel = None  # (x0, y0, x1, y1) in Bildkoordinaten
        self.view = (1, 0, 0)
        self.set_decorated(False)
        self.tex = texture_of(surf)
        self.area = Canvas(self.on_draw)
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
        self.connect("unrealize", _drop_screen)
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

    def on_draw(self, snap, w, h):
        s = min(w / self.iw, h / self.ih)
        self.view = (s, (w - self.iw * s) / 2, (h - self.ih * s) / 2)
        s, ox, oy = self.view
        draw_texture(snap, self.tex, ox, oy, self.iw, self.ih, s, self.get_surface().get_scale())
        if self.sel:
            x0, y0, x1, y1 = self.sel
            x, y = min(x0, x1), min(y0, y1)
            rw, rh = abs(x1 - x0), abs(y1 - y0)
            px, py, pw, ph = ox + x * s, oy + y * s, rw * s, rh * s
            for color, grow, t in ((Gdk.RGBA(0, 0, 0, 0.6), 1.75, 3.5), (Gdk.RGBA(1, 1, 1, 1), 0.75, 1.5)):
                for r in ((px - grow, py - grow, pw + 2 * grow, t), (px - grow, py + ph + grow - t, pw + 2 * grow, t),
                          (px - grow, py - grow, t, ph + 2 * grow), (px + pw + grow - t, py - grow, t, ph + 2 * grow)):
                    snap.append_color(color, grect(*r))
            ly = max(py - 8, 20)
            cr = snap.append_cairo(grect(px, ly - 24, 160, 30))
            label = "%d x %d" % (rw, rh)
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(13)
            ext = cr.text_extents(label)
            cr.set_source_rgba(0, 0, 0, 0.75)
            cr.rectangle(px, ly - ext.height - 6, ext.width + 12, ext.height + 10)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 1)
            cr.move_to(px + 6, ly)
            cr.show_text(label)
        if S["magnifier"] and self.mouse:
            mx, my = self.mouse
            cr = snap.append_cairo(grect(mx - 220, my - 260, 440, 520))
            draw_lens(cr, self.surf, self.view, mx, my, w, h)


class Picker(Gtk.Window):
    """Pipette: eingefrorener Bildschirm im Vollbild, Lupe mit Farbangabe, Klick waehlt."""

    def __init__(self, app, surf, on_done):
        super().__init__(application=app)
        self.surf, self.on_done, self.mouse = surf, on_done, None
        self.view = (1, 0, 0)
        self.set_decorated(False)
        self.tex = texture_of(surf)
        self.area = Canvas(self.on_draw)
        self.area.set_cursor(Gdk.Cursor.new_from_name("crosshair"))
        self.set_child(self.area)
        mot = Gtk.EventControllerMotion()
        mot.connect("enter", self.on_motion)
        mot.connect("motion", self.on_motion)
        self.area.add_controller(mot)
        click = Gtk.GestureClick()
        click.connect("released", self.on_click)
        self.area.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.connect("close-request", self.on_close)
        self.result = None
        self.connect("unrealize", _drop_screen)
        self.fullscreen()

    def on_motion(self, ctrl, x, y):
        self.mouse = (x, y)
        self.area.queue_draw()

    def on_click(self, g, n, x, y):
        s, ox, oy = self.view
        ix, iy = int((x - ox) / s), int((y - oy) / s)
        if 0 <= ix < self.surf.get_width() and 0 <= iy < self.surf.get_height():
            self.surf.flush()
            off = iy * self.surf.get_stride() + ix * 4
            data = self.surf.get_data()
            self.result = (data[off + 2] / 255, data[off + 1] / 255, data[off] / 255)
            self.close()

    def on_key(self, ctrl, keyval, keycode, state):
        if Gdk.keyval_name(keyval) == "Escape":
            self.close()
            return True
        return False

    def on_close(self, *_):
        self.on_done(self.result)
        return False

    def on_draw(self, snap, w, h):
        iw, ih = self.surf.get_width(), self.surf.get_height()
        s = min(w / iw, h / ih)
        self.view = (s, (w - iw * s) / 2, (h - ih * s) / 2)
        draw_texture(snap, self.tex, self.view[1], self.view[2], iw, ih, s, self.get_surface().get_scale())
        if self.mouse:
            mx, my = self.mouse
            cr = snap.append_cairo(grect(mx - 270, my - 330, 540, 660))
            draw_lens(cr, self.surf, self.view, mx, my, w, h, rad=96, zoom=12, picker=True)


class ColorButton(Gtk.MenuButton):
    """Farbfeld mit Aufklappfenster: jede Wahl gilt sofort, ohne Bestaetigen."""

    def __init__(self, rgba, on_change, tooltip="Farbe"):
        super().__init__(tooltip_text=tooltip, valign=Gtk.Align.CENTER)
        self.on_change, self.syncing = on_change, False
        self.rgba = rgba
        self.swatch = Gtk.DrawingArea(content_width=28, content_height=18)
        self.swatch.set_draw_func(self.draw_swatch)
        self.set_child(self.swatch)
        self.chooser = Gtk.ColorChooserWidget(use_alpha=False, margin_top=8, margin_bottom=8,
                                              margin_start=8, margin_end=8)
        self.chooser.set_rgba(rgba)
        self.chooser.connect("notify::rgba", self.chosen)
        pop = Gtk.Popover()
        pop.set_child(self.chooser)
        pop.connect("closed", lambda *_: self.chooser.set_property("show-editor", False))
        self.set_popover(pop)

    def draw_swatch(self, area, cr, w, h):
        cr.set_source_rgb(self.rgba.red, self.rgba.green, self.rgba.blue)
        cr.rectangle(0, 0, w, h)
        cr.fill()

    def chosen(self, *_):
        c = self.chooser.get_rgba()
        if self.syncing or c.equal(self.rgba):  # GTK meldet jede Wahl doppelt
            return
        self.rgba = c
        self.swatch.queue_draw()
        self.on_change(self.rgba)
        if not self.chooser.get_property("show-editor"):
            self.popdown()

    def set_rgba(self, rgba):
        """Anzeige setzen, ohne on_change auszuloesen."""
        self.syncing = True
        self.rgba = rgba
        self.chooser.set_rgba(rgba)
        self.swatch.queue_draw()
        self.syncing = False


def rgba_of(color):
    c = Gdk.RGBA()
    c.red, c.green, c.blue, c.alpha = color
    return c


# --------------------------------------------------------------------------
# Editor
# --------------------------------------------------------------------------
TOOLS = [
    ("select", "✥", "Auswählen, verschieben, ändern (V)", "v"),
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
    def __init__(self, app, base, annots=None, saved_path=None, project_path=None):
        super().__init__(application=app)
        self.app, self.base = app, base
        self.iw, self.ih = base.get_width(), base.get_height()
        self.annots, self.cur = list(annots or []), None
        self.undo_stack, self.redo_stack, self.coalesce = [], [], None
        self.sel, self.drag_from, self.syncing = None, None, False
        self.zoom, self.text_size = None, S["text_size"]  # zoom None = einpassen
        self.tex = texture_of(base)
        self.encoded, self.info_timer, self.encoding = None, 0, False
        self.scroll_acc, self.closed = 0.0, False  # encoded = ((Stand, Format), Bytes)
        self.saved_path, self.project_path = saved_path, project_path
        self.tool, self.width = "arrow", S["width"]
        _c = Gdk.RGBA()
        _c.parse(S["color"])
        self.color = (_c.red, _c.green, _c.blue, 1.0)
        self.view = (1, 0, 0)
        mon = Gdk.Display.get_default().get_monitors().get_item(0)
        self.sf = max(1, mon.get_scale_factor() if mon else 1)
        self.set_title("Snapline")
        self.set_default_size(
            int(min(max(self.iw / self.sf + 60, 860), 1500)),
            int(min(max(self.ih / self.sf + 196, 500), 950)))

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
        src.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)  # vor dem Fenster-Verschieben der Kopfleiste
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
        sec0 = Gio.Menu()
        sec0.append("Bearbeitbar speichern (Strg+Umschalt+S)", "win.save-project")
        sec0.append("Projekt öffnen …", "win.open-project")
        sec2 = Gio.Menu()
        sec2.append("Einstellungen (Super+,)", "win.prefs")
        menu.append_section(None, sec0)
        menu.append_section(None, sec1)
        menu.append_section(None, sec2)
        for name, cb in (("new-area", lambda *_: self.new_capture("area")),
                         ("new-full", lambda *_: self.new_capture("full")),
                         ("save-project", lambda *_: self.save_project()),
                         ("open-project", lambda *_: self.open_project()),
                         ("prefs", lambda *_: self.open_prefs())):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menü"))
        header.pack_end(copy)
        header.pack_end(save)
        folder = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Im Ordner anzeigen")
        folder.connect("clicked", lambda *_: self.show_in_folder())
        header.pack_end(folder)
        header.pack_end(pick)
        view.add_top_bar(header)

        bar = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, margin_top=6, margin_bottom=10, margin_start=16, margin_end=16)
        first = None
        self.tool_buttons = {}
        for tid, label, tip, _k in TOOLS:
            b = Gtk.ToggleButton(tooltip_text=tip)
            if tid == "select":
                b.set_icon_name("snapline-hand-symbolic")
            else:
                b.set_label(label)
            if first is None:
                first = b
            else:
                b.set_group(first)
            if tid == self.tool:
                b.set_active(True)
            b.connect("toggled", self.on_tool, tid)
            self.tool_buttons[tid] = b
            bar.append(b)
        self.color_btn = ColorButton(rgba_of(self.color), self.on_color)
        bar.append(self.color_btn)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 20, 1)
        scale.set_value(self.width)
        scale.set_size_request(110, -1)
        scale.set_draw_value(False)
        scale.set_tooltip_text("Stärke")
        scale.connect("value-changed", self.on_width)
        self.scale_w = scale
        bar.append(scale)
        self.size_box = Gtk.Box(spacing=6, margin_start=6)
        self.size_box.append(Gtk.Label(label="Textgrösse"))
        self.size_spin = Gtk.SpinButton.new_with_range(8, 200, 2)
        self.size_spin.set_value(self.text_size)
        self.size_spin.connect("value-changed", self.on_text_size)
        self.size_box.append(self.size_spin)
        bar.append(self.size_box)
        view.add_top_bar(bar)

        self.area = Canvas(self.on_draw, self.update_scroll)
        self.area.set_cursor(Gdk.Cursor.new_from_name("crosshair"))
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self.on_begin)
        drag.connect("drag-update", self.on_update)
        drag.connect("drag-end", self.on_end)
        self.area.add_controller(drag)
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", self.on_press)
        self.area.add_controller(dbl)
        self.toasts = Adw.ToastOverlay()
        self.area.set_focusable(True)
        over = Gtk.Overlay(child=self.area)
        self.hadj, self.vadj = Gtk.Adjustment(), Gtk.Adjustment()
        self.hbar = Gtk.Scrollbar(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.hadj,
                                  valign=Gtk.Align.END, visible=False)
        self.vbar = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL, adjustment=self.vadj,
                                  halign=Gtk.Align.END, visible=False)
        for sb, adj in ((self.hbar, self.hadj), (self.vbar, self.vadj)):
            over.add_overlay(sb)
            adj.connect("value-changed", lambda *_: self.area.queue_draw())
        wheel = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
        wheel.connect("scroll", self.on_scroll)
        self.area.add_controller(wheel)
        mot = Gtk.EventControllerMotion()
        mot.connect("motion", lambda _c, x, y: setattr(self, "pointer", (x, y)))
        self.area.add_controller(mot)
        self.pointer = None
        pan = Gtk.GestureDrag(button=2)  # mittlere Maustaste verschiebt den Ausschnitt
        pan.connect("drag-begin", lambda *_: setattr(self, "pan_from", (self.hadj.get_value(), self.vadj.get_value())))
        pan.connect("drag-update", lambda _g, dx, dy: (self.hadj.set_value(self.pan_from[0] - dx),
                                                       self.vadj.set_value(self.pan_from[1] - dy)))
        self.area.add_controller(pan)
        self.toasts.set_child(over)
        view.set_content(self.toasts)
        zbar = Gtk.Box(spacing=6)
        self.zoom_label = Gtk.Label(width_chars=6)
        for child, tip, cb in (("−", "Verkleinern (Strg+−)", lambda: self.zoom_step(-1)),
                               (None, "", None),
                               ("+", "Vergrössern (Strg++)", lambda: self.zoom_step(1)),
                               ("1:1", "Pixelgenau (Strg+1)", lambda: self.set_zoom(1.0)),
                               ("Einpassen", "Ans Fenster anpassen (Strg+0)", lambda: self.set_zoom(None))):
            if child is None:
                zbar.append(self.zoom_label)
                continue
            b = Gtk.Button(label=child, tooltip_text=tip)
            b.connect("clicked", lambda _b, cb=cb: cb())
            zbar.append(b)
        self.info = Gtk.Label(xalign=0, ellipsize=3, css_classes=["dim-label", "numeric"])
        bottom = Gtk.CenterBox(margin_top=12, margin_bottom=16, margin_start=20, margin_end=20)
        bottom.set_start_widget(self.info)
        bottom.set_center_widget(zbar)
        view.add_bottom_bar(bottom)
        self.set_content(view)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.saved_sig = self.sig() if saved_path else None
        self.update_size_box()
        self.connect("unrealize", self.release_memory)

    # --- Zustand ---
    def on_tool(self, btn, tid):
        if btn.get_active():
            self.tool = tid
            if tid != "select" and self.sel is not None:
                self.sel = None
                self.area.queue_draw()
            self.update_size_box()

    def release_memory(self, *_):
        """Geschlossene Fenster bleiben wegen Signal-Zyklen als Objekt liegen: die Bilder freigeben."""
        self.closed = True
        if self.info_timer:
            GLib.source_remove(self.info_timer)
            self.info_timer = 0

        def drop():
            self.base = self.tex = self.encoded = self.drag_thumb = self.cur = self.sel = None
            self.annots, self.undo_stack, self.redo_stack = [], [], []
            return False

        GLib.idle_add(drop)

    def update_size_box(self):
        if not hasattr(self, "size_box"):
            return
        a = self.annots[self.sel] if self.sel is not None else None
        self.size_box.set_visible(self.tool == "text" or bool(a and a["type"] == "text"))
        if not (a and a["type"] == "text"):
            was, self.syncing = self.syncing, True
            self.size_spin.set_value(self.text_size)
            self.syncing = was

    def on_text_size(self, spin):
        if self.syncing:
            return
        self.text_size = int(spin.get_value())
        if self.sel is not None and self.annots[self.sel]["type"] == "text":
            self.change_selected("size", self.text_size)
        else:
            apply_pref("text_size", self.text_size)

    def push_undo(self, key=None):
        """Stand merken. Gleicher key hintereinander (Regler, Pfeiltasten) = ein Schritt."""
        if key is None or key != self.coalesce:
            self.undo_stack.append(copy.deepcopy(self.annots))
        self.coalesce = key
        self.redo_stack.clear()

    def change_selected(self, field, value):
        if self.sel is not None and not self.syncing:
            self.push_undo((field, self.sel))
            self.annots[self.sel][field] = value
            self.area.queue_draw()

    def on_color(self, c):
        self.color = (c.red, c.green, c.blue, 1.0)
        self.change_selected("color", self.color)

    def on_width(self, scale):
        self.width = scale.get_value()
        self.change_selected("width", self.width)

    def select(self, idx):
        self.sel, self.coalesce = idx, None
        if idx is not None:
            a = self.annots[idx]
            self.syncing = True
            self.color, self.width = tuple(a["color"]), a["width"]
            self.color_btn.set_rgba(rgba_of(self.color))
            self.scale_w.set_value(self.width)
            if a["type"] == "text":
                self.size_spin.set_value(text_size(a))
            self.syncing = False
        self.update_size_box()
        self.area.queue_draw()

    def delete_selected(self):
        if self.sel is not None:
            self.push_undo()
            del self.annots[self.sel]
            self.select(None)

    def toast(self, msg):
        self.toasts.add_toast(Adw.Toast(title=msg, timeout=2))

    def _step(self, source, target):
        if source:
            target.append(self.annots)
            self.annots = source.pop()
            self.sel, self.coalesce = None, None
            self.update_size_box()
            self.area.queue_draw()

    def undo(self):
        self._step(self.undo_stack, self.redo_stack)

    def redo(self):
        self._step(self.redo_stack, self.undo_stack)

    def add(self, a):
        self.push_undo()
        self.annots.append(a)
        self.area.queue_draw()

    # --- Zeichnen ---
    def to_img(self, x, y):
        s, ox, oy = self.view
        return ((x - ox) / s, (y - oy) / s)

    def device_scale(self):
        surf = self.get_surface()
        return surf.get_scale() if surf else self.sf

    def snap_to_device(self, x, y):
        """Punkt der Zeichenflaeche auf ein ganzes Bildschirmpixel legen. Gezaehlt wird ab der
        Fensterflaeche: bei 170 % liegt die Zeichenflaeche selbst meist zwischen zwei Pixeln."""
        ds = self.device_scale()
        bx = by = 0.0
        if self.get_surface():
            ok, pt = self.area.compute_point(self, Graphene.Point().init(0, 0))
            if ok:
                tx, ty = self.get_surface_transform()
                bx, by = tx + pt.x, ty + pt.y
        return round((bx + x) * ds) / ds - bx, round((by + y) * ds) / ds - by

    def layout_view(self, w, h):
        """(Massstab, x, y) des Bildes in der Zeichenflaeche."""
        ds = self.device_scale()
        if self.zoom is None:
            s, ox, oy = fit(self.iw, self.ih, w, h, 1.0 / ds)
        else:
            s = self.zoom / ds
            cw, ch = self.iw * s + 2 * PAD, self.ih * s + 2 * PAD
            ox = PAD - self.hadj.get_value() if cw > w else (w - self.iw * s) / 2
            oy = PAD - self.vadj.get_value() if ch > h else (h - self.ih * s) / 2
        return (s, *self.snap_to_device(ox, oy))

    def update_scroll(self):
        w, h = self.area.get_width(), self.area.get_height()
        s = 0 if self.zoom is None else self.zoom / self.device_scale()
        for adj, sb, total, page in ((self.hadj, self.hbar, self.iw * s + 2 * PAD, w),
                                     (self.vadj, self.vbar, self.ih * s + 2 * PAD, h)):
            need = self.zoom is not None and total > page
            upper = total if need else page
            value = min(adj.get_value(), max(0, upper - page)) if need else 0
            adj.configure(value, 0, upper, 40, page * 0.9, page)
            sb.set_visible(need)
        self.area.queue_draw()

    def set_zoom(self, zoom, anchor=None):
        """zoom: Bildpixel -> Bildschirmpixel (1.0 = pixelgenau), None = einpassen.
        anchor: Punkt der Zeichenflaeche, unter dem das Bild stehen bleibt."""
        w, h = self.area.get_width(), self.area.get_height()
        ax, ay = anchor or (w / 2, h / 2)
        px, py = self.to_img(ax, ay)
        self.zoom = None if zoom is None else min(16.0, max(0.1, zoom))
        self.update_scroll()
        if self.zoom is not None:
            s = self.zoom / self.device_scale()
            self.hadj.set_value(px * s + PAD - ax)
            self.vadj.set_value(py * s + PAD - ay)
        self.view = self.layout_view(w, h)
        self.area.queue_draw()

    def zoom_step(self, direction, anchor=None):
        steps = [0.1, 0.25, 0.33, 0.5, 0.67, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0]
        now = self.view[0] * self.device_scale()
        if direction > 0:
            self.set_zoom(next((z for z in steps if z > now * 1.01), steps[-1]), anchor)
        else:
            self.set_zoom(next((z for z in reversed(steps) if z < now * 0.99), steps[0]), anchor)

    def on_scroll(self, ctrl, dx, dy):
        state = ctrl.get_current_event_state()
        if state & Gdk.ModifierType.CONTROL_MASK:
            # Mausrad liefert 1 pro Raste, Touchpads viele Bruchteile: erst ganze Rasten zaehlen
            if dy * self.scroll_acc < 0:
                self.scroll_acc = 0.0
            self.scroll_acc += dy
            if abs(self.scroll_acc) >= 1:
                self.zoom_step(-1 if self.scroll_acc > 0 else 1, self.pointer)
                self.scroll_acc = 0.0
            return True
        if state & Gdk.ModifierType.SHIFT_MASK:
            dx, dy = dy, dx
        self.hadj.set_value(self.hadj.get_value() + dx * 60)
        self.vadj.set_value(self.vadj.get_value() + dy * 60)
        return True

    def on_draw(self, snap, w, h):
        self.view = self.layout_view(w, h)
        s, ox, oy = self.view
        percent = "%d %%" % round(s * self.device_scale() * 100)
        if self.zoom_label.get_text() != percent:
            GLib.idle_add(lambda: (self.zoom_label.set_text(percent), False)[1])
        self.schedule_info()
        draw_texture(snap, self.tex, ox, oy, self.iw, self.ih, s, self.device_scale())
        shapes = self.annots + ([self.cur] if self.cur else [])
        if not shapes:
            return
        # Cairo nur fuer den Bereich, in dem wirklich Objekte liegen
        boxes = []
        for a in shapes:
            x, y, bw, bh = bounds(a)
            m = a["width"] * 6 + 24
            boxes.append((x - m, y - m, x + bw + m, y + bh + m))
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        left, top = max(0, math.floor(ox + x0 * s)), max(0, math.floor(oy + y0 * s))
        right, bottom = min(w, math.ceil(ox + x1 * s)), min(h, math.ceil(oy + y1 * s))
        if right <= left or bottom <= top:
            return
        left, top = self.snap_to_device(left, top)
        cr = snap.append_cairo(grect(left, top, right - left, bottom - top))
        hidden = redacted_boxes(shapes, self.base)
        cr.translate(ox, oy)
        cr.scale(s, s)
        # Im Bild: so wie exportiert. Ausserhalb: blass, denn das wird abgeschnitten.
        cr.save()
        cr.rectangle(0, 0, self.iw, self.ih)
        cr.clip()
        for a in shapes:
            draw_annotation(cr, a, self.base, hidden)
        cr.restore()
        if x0 + 20 < 0 or y0 + 20 < 0 or x1 - 20 > self.iw or y1 - 20 > self.ih:
            cr.save()
            cr.rectangle(-ox / s, -oy / s, w / s, h / s)
            cr.rectangle(0, 0, self.iw, self.ih)
            cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            cr.clip()
            cr.push_group()
            for a in shapes:
                draw_annotation(cr, a, self.base, hidden)
            cr.pop_group_to_source()
            cr.paint_with_alpha(0.25)
            cr.restore()
        if self.sel is not None:
            x, y, bw, bh = bounds(self.annots[self.sel])
            cr.set_line_width(1.5 / s)
            cr.set_dash([5 / s, 4 / s])
            cr.set_source_rgb(0.21, 0.52, 0.89)
            cr.rectangle(x - 4 / s, y - 4 / s, bw + 8 / s, bh + 8 / s)
            cr.stroke()
            cr.set_dash([])
            for hx, hy in handles(self.annots[self.sel]):
                cr.arc(hx, hy, 6 / s, 0, 2 * math.pi)
                cr.set_source_rgb(1, 1, 1)
                cr.fill_preserve()
                cr.set_source_rgb(0.21, 0.52, 0.89)
                cr.stroke()

    # --- Maus ---
    def new_annot(self, t, p):
        a = {"type": t, "pts": [p, p], "color": self.color, "width": self.width}
        if t == "blur":
            a["seed"], a["block"], a["style"] = random.randrange(2**31), S["pixel"], S["redact_style"]
        elif t == "text":
            a["size"] = self.text_size
        return a

    def on_press(self, g, n_press, x, y):
        if self.tool == "select" and n_press == 2 and self.sel is not None and self.annots[self.sel]["type"] == "text":
            self.ask_text(x, y, self.sel)

    def on_begin(self, g, x, y):
        p = self.to_img(x, y)
        self.start_widget = (x, y)
        self.coalesce = None
        self.area.grab_focus()
        if self.tool == "select":
            self.begin_select(p)
            return
        if self.tool in ("text", "number"):
            return
        a = self.new_annot(self.tool, p)
        if self.tool in ("pen", "highlight"):
            a["pts"] = [p]
        self.cur = a

    def begin_select(self, p):
        tol = 8 / self.view[0]
        self.drag_from = None
        if self.sel is not None:
            for n, (hx, hy) in enumerate(handles(self.annots[self.sel])):
                if math.hypot(p[0] - hx, p[1] - hy) <= tol:
                    self.drag_from = (p, copy.deepcopy(self.annots), n)
                    return
        self.select(hit_test(self.annots, p, tol))
        if self.sel is not None:
            self.drag_from = (p, copy.deepcopy(self.annots), None)

    def drag_select(self, dx, dy):
        if self.drag_from is None or self.sel is None or math.hypot(dx, dy) < 2:
            return
        start, before, handle = self.drag_from
        p = self.to_img(self.start_widget[0] + dx, self.start_widget[1] + dy)
        if handle is None:
            new = moved(before[self.sel], p[0] - start[0], p[1] - start[1])
        else:
            new = resized(before[self.sel], handle, p)
        self.annots[self.sel] = new
        self.area.queue_draw()

    def on_update(self, g, dx, dy):
        if self.tool == "select":
            self.drag_select(dx, dy)
            return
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
        if self.tool == "select":
            if self.drag_from and self.annots != self.drag_from[1]:
                self.undo_stack.append(self.drag_from[1])
                self.redo_stack.clear()
            self.drag_from = None
            return
        if self.tool == "number":
            n = max((a["num"] for a in self.annots if a["type"] == "number"), default=0) + 1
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

    def ask_text(self, x, y, idx=None):
        pop = Gtk.Popover()
        pop.set_parent(self.area)
        r = Gdk.Rectangle()
        r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
        pop.set_pointing_to(r)
        entry = Gtk.Entry(placeholder_text="Text eingeben, Enter")
        pop.set_child(entry)
        pt = self.to_img(x, y)
        if idx is not None:
            entry.set_text(self.annots[idx]["text"])

        def done(*_):
            txt = entry.get_text().strip()
            pop.popdown()
            if txt and idx is not None:
                if idx < len(self.annots):
                    self.push_undo()
                    self.annots[idx]["text"] = txt
                    self.area.queue_draw()
            elif txt:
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
        elif name == "comma" and (ctrl_m or state & Gdk.ModifierType.SUPER_MASK):
            self.open_prefs()
        elif state & Gdk.ModifierType.SUPER_MASK:
            return False
        elif ctrl_m and name in ("plus", "equal", "kp_add"):
            self.zoom_step(1)
        elif ctrl_m and name in ("minus", "kp_subtract"):
            self.zoom_step(-1)
        elif ctrl_m and name in ("1", "kp_1"):
            self.set_zoom(1.0)
        elif ctrl_m and name in ("0", "kp_0"):
            self.set_zoom(None)
        elif ctrl_m and name == "s":
            self.save_project() if shift else self.save()
        elif name in ("delete", "backspace"):
            self.delete_selected()
        elif name in ("left", "right", "up", "down") and self.sel is not None:
            step = 10 if shift else 1
            dx, dy = {"left": (-step, 0), "right": (step, 0), "up": (0, -step), "down": (0, step)}[name]
            self.push_undo(("nudge", self.sel))
            self.annots[self.sel] = moved(self.annots[self.sel], dx, dy)
            self.area.queue_draw()
        elif name == "escape" and self.sel is not None:
            self.select(None)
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
            self.save(quiet=True)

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
            self.syncing = True
            self.width = val
            self.scale_w.set_value(val)
            self.syncing = False
        elif key == "color":
            c = Gdk.RGBA()
            c.parse(val)
            self.color_btn.set_rgba(c)
            self.syncing = True
            self.on_color(c)
            self.syncing = False
        elif key == "redact_style" and any(a["type"] == "blur" for a in self.annots):
            self.push_undo("redact_style")
            for a in self.annots:
                if a["type"] == "blur":
                    a["style"] = val
            self.area.queue_draw()
        elif key == "format":
            self.schedule_info()

    def open_prefs(self):
        if self.get_visible_dialog():
            return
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
        png = self.cached("png") or encode(pixels(surf), "png")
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
        self.drag_thumb = texture_of(th)
        files = Gdk.FileList.new_from_array([Gio.File.new_for_path(path)])
        tex = texture_of(surf)
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(files),
            Gdk.ContentProvider.new_for_value(tex)])

    def sig(self):
        return json.dumps(self.annots, sort_keys=True)

    def schedule_info(self):
        """Bildinfo kurz nach der letzten Aenderung aktualisieren."""
        if self.closed:
            return
        if self.info_timer:
            GLib.source_remove(self.info_timer)
        self.info_timer = GLib.timeout_add(350, self.update_info)

    def update_info(self):
        self.info_timer = 0
        if self.closed:
            return False
        key = (self.sig(), current_format())
        if self.encoded and self.encoded[0] == key:
            return False
        if self.encoding:
            self.schedule_info()
            return False
        self.encoding = True
        label = "%d × %d px · %s" % (self.iw, self.ih, key[1].upper())
        self.info.set_text(label + " …")
        pix = pixels(self.final())

        def done(data):
            self.encoding = False
            if self.closed:
                return False
            if data is None:
                self.info.set_text(label)
            else:
                self.encoded = (key, data)
                self.info.set_text("%s %s" % (label, human_size(len(data))))
                self.info.set_tooltip_text(self.info.get_text())
            return False

        def work():
            try:
                data = encode(pix, key[1])
            except Exception as err:  # noqa: BLE001
                print("Snapline: Groesse nicht berechenbar:", err, file=sys.stderr)
                data = None
            GLib.idle_add(done, data)

        threading.Thread(target=work, daemon=True).start()
        return False

    def cached(self, fmt):
        return self.encoded[1] if self.encoded and self.encoded[0] == (self.sig(), fmt) else None

    def save(self, quiet=False, raw=False):
        """Bild speichern. raw=True: Original ohne Markierungen. quiet: keine Meldung."""
        sig = "raw" if raw else self.sig()
        if quiet and sig == self.saved_sig:
            return  # genau dieser Stand ist schon gespeichert
        data = None if raw else self.cached(current_format())
        try:
            self.saved_path = save_surface(None if data else (self.base if raw else self.final()), data)
        except (OSError, GLib.Error) as err:
            self.toast("Speichern fehlgeschlagen: %s" % err)
            return
        self.saved_sig = sig
        if not quiet:
            self.toast("Gespeichert: " + os.path.basename(self.saved_path))

    def show_in_folder(self):
        """Aktuellen Stand im Dateimanager markieren; falls noch nicht gespeichert, vorher speichern."""
        if not (self.saved_path and os.path.exists(self.saved_path) and self.saved_sig == self.sig()):
            self.save()
            if self.saved_sig != self.sig():
                return

        def done(launcher, res):
            try:
                launcher.open_containing_folder_finish(res)
            except GLib.Error as err:
                self.toast("Ordner öffnen fehlgeschlagen: " + err.message)

        Gtk.FileLauncher.new(Gio.File.new_for_path(self.saved_path)).open_containing_folder(self, None, done)

    def save_project(self):
        try:
            if not self.project_path:
                os.makedirs(S["save_dir"], exist_ok=True)
                self.project_path = unique_path(S["save_dir"], make_stem(), "snapline")
            save_project(self.project_path, self.base, self.annots)
        except OSError as err:
            self.toast("Speichern fehlgeschlagen: %s" % err)
            return
        self.toast("Bearbeitbar gespeichert: " + os.path.basename(self.project_path))

    def open_project(self):
        flt = Gtk.FileFilter(name="Snapline-Projekte")
        flt.add_pattern("*.snapline")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(flt)
        fd = Gtk.FileDialog(title="Projekt öffnen", filters=store)
        if os.path.isdir(S["save_dir"]):
            fd.set_initial_folder(Gio.File.new_for_path(S["save_dir"]))

        def done(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            self.app.open_project(f.get_path())

        fd.open(self, None, done)

    def pick_color(self):
        """Editor ausblenden, Bildschirm aufnehmen und in der Pipette eine Farbe waehlen."""
        if self.app.busy:
            return
        self.set_visible(False)

        def picked(rgb):
            self.present()
            if rgb is None:
                return
            self.color_btn.set_rgba(rgba_of((*rgb, 1.0)))
            self.on_color(rgba_of((*rgb, 1.0)))
            hexv = "#%02X%02X%02X" % tuple(round(v * 255) for v in rgb)
            self.get_display().get_clipboard().set(hexv)
            self.toast("Farbe " + hexv + " kopiert")

        def shot(surf):
            if surf is None:
                self.present()
            else:
                Picker(self.app, surf, picked).present()

        GLib.timeout_add(350, lambda: (self.app.grab(shot), False)[1])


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
    c0 = Gdk.RGBA()
    c0.parse(S["color"])

    def on_color(c):
        on_pref("color", "#%02x%02x%02x" % (round(c.red * 255), round(c.green * 255), round(c.blue * 255)))

    cbtn = ColorButton(c0, on_color, "Standardfarbe")
    colrow.add_suffix(cbtn)
    g.add(colrow)
    wrow = Adw.SpinRow.new_with_range(1, 20, 1)
    wrow.set_title("Standard-Strichstärke")
    wrow.set_value(S["width"])
    wrow.connect("notify::value", lambda r, _p: on_pref("width", int(r.get_value())))
    g.add(wrow)
    style = Adw.ComboRow(title="Aussehen beim Verpixeln", subtitle="Alle Varianten sind sicher")
    style_ids = [i for i, _ in REDACT_STYLES]
    style.set_model(Gtk.StringList.new([label for _, label in REDACT_STYLES]))
    style.set_selected(style_ids.index(S["redact_style"]) if S["redact_style"] in style_ids else 0)
    style.connect("notify::selected", lambda r, _p: on_pref("redact_style", style_ids[r.get_selected()]))
    g.add(style)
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
    formats = available_formats()
    ids = [i for i, _ in formats]
    fmt.set_model(Gtk.StringList.new([label for _, label in formats]))
    fmt.set_selected(ids.index(S["format"]) if S["format"] in ids else 0)
    fmt.connect("notify::selected", lambda r, _p: on_pref("format", ids[r.get_selected()]))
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
            "WindowId": GLib.Variant("u", 0), "IconName": GLib.Variant("s", "snapline-tray-symbolic"), "IconPixmap": pix,  # wird von der Leiste eingefaerbt
            "OverlayIconName": GLib.Variant("s", ""), "OverlayIconPixmap": empty,
            "AttentionIconName": GLib.Variant("s", ""), "AttentionIconPixmap": empty,
            "AttentionMovieName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], "Snapline", "")),
            "ItemIsMenu": GLib.Variant("b", True), "Menu": GLib.Variant("o", "/MenuBar"),
            "IconThemePath": GLib.Variant("s", ICON_DIR),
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
        projects = [cl.create_file_for_arg(a).get_path() for a in rest if a.endswith(".snapline")]
        if projects:
            new += projects
        elif "--tray" in args and not rest:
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
            GLib.idle_add(lambda: (self.maybe_ask_shortcut(), False)[1])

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
        projects = [a for a in args if a.endswith(".snapline")]
        if "--tray" in args:
            self.start_tray()
        if projects:
            for a in projects:
                self.open_project(cl.create_file_for_arg(a).get_path())
            return 0
        if "--tray" in args:
            if not ("--area" in args or "--full" in args):
                return 0
        if "-h" in args or "--help" in args:
            cl.print_literal("snapline [--area | --full | --tray] [datei.snapline]\n  --area  Bereich aufziehen (Standard)\n  --full  ganzen Bildschirm im Editor öffnen\n  --tray  Symbol im Panel (Hintergrunddienst)\n")
            return 0
        self.capture("full" if ("--full" in args or "-f" in args) else "area")
        return 0

    def capture(self, mode):
        def shot(surf):
            if surf is None:
                return
            if mode == "full":
                self.process_capture(surf)
            else:
                Selector(self, surf).present()

        self.grab(shot)

    def grab(self, on_surface):
        """Ganzen Bildschirm aufnehmen; on_surface bekommt das Bild oder None."""
        if self.busy:
            on_surface(None)
            return
        self.busy = True
        self.hold()

        def done(code, res):
            self.busy = False
            GLib.timeout_add(700, lambda: (animations_restore(), False)[1])
            surf = None
            try:
                if code == 0 and "uri" in res:
                    path = Gio.File.new_for_uri(res["uri"]).get_path()
                    surf = pixbuf_to_surface(GdkPixbuf.Pixbuf.new_from_file(path))
                    try:
                        os.remove(path)  # Zwischenaufnahme des Portals
                    except OSError:
                        pass
                on_surface(surf)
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
            on_surface(None)

    def open_project(self, path):
        try:
            base, annots = load_project(path)
        except Exception as e:  # noqa: BLE001
            print("Snapline: Projekt nicht lesbar:", e, file=sys.stderr)
            self.notify("Projekt nicht lesbar: " + os.path.basename(path))
            return
        Editor(self, base, annots, project_path=path).present()

    def maybe_ask_shortcut(self, parent=None):
        """Beim ersten Start einmal anbieten, Super+Umschalt+S im System einzutragen."""
        if S["asked_shortcut"] or not kb_available():
            return
        apply_pref("asked_shortcut", True)
        if kb_find("--area"):
            return  # schon eingetragen
        dlg = Adw.AlertDialog(
            heading="Tastenkürzel einrichten?",
            body="Soll Super+Umschalt+S im System für „Ausschnitt aufnehmen“ registriert werden?\n"
                 "Du kannst das später in den Einstellungen ändern.")
        dlg.add_response("no", "Nein")
        dlg.add_response("yes", "Registrieren")
        dlg.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)
        self.hold()

        def answered(_d, response):
            if response == "yes":
                kb_set("--area", "Snapline Ausschnitt aufnehmen", "<Shift><Super>s")
            self.release()

        dlg.connect("response", answered)
        dlg.present(parent)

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
        msgs, saved = [], None
        if S["after_copy"]:
            cb = copy_surface(Gdk.Display.get_default(), surf)
            self.keep_alive_for_clipboard(cb)
            msgs.append("In die Zwischenablage kopiert")
        if S["after_save"]:
            try:
                saved = save_surface(surf)
                msgs.append("Gespeichert: " + os.path.basename(saved))
            except (OSError, GLib.Error) as err:
                msgs.append("Speichern fehlgeschlagen: %s" % err)
        if S["after_show"] or not msgs:
            editor = Editor(self, surf, saved_path=saved)
            editor.present()
            self.maybe_ask_shortcut(editor)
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
