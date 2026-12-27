"""The shapes of circles, arrows and labels, and painting them without a window toolkit."""

import math

from PIL import Image, ImageDraw, ImageFont

INK, HALO = (1.0, 0.48, 0.27), (0.05, 0.06, 0.08)
BY = 0.28  # seconds from one mark to the next
FONTS = ("segoeuib.ttf", "arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
         "/System/Library/Fonts/Helvetica.ttc", "DejaVuSans-Bold.ttf")


def shape(mark):
    """The line of a mark, and the spot its label belongs to."""
    kind = mark.get("shape", "circle")
    x, y = mark["points"][0] if kind == "pen" else (mark["x"], mark["y"])  # a pen has only points
    x, y = float(x), float(y)
    if kind in ("circle", "box"):
        w, h = float(mark.get("w", 60)), float(mark.get("h", 60))
        if kind == "box":
            return [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)], (x + w / 2, y + h)
        rx, ry = w / 2 * 1.2 + 4, h / 2 * 1.2 + 4  # around the target, not cutting through it
        return [(x + w / 2 + rx * math.cos(a), y + h / 2 + ry * math.sin(a))
                for a in (-math.pi / 2 + n * math.pi / 32 for n in range(65))], (x + w / 2, y + h / 2 + ry)
    if kind in ("arrow", "line"):
        return [(x, y), (float(mark["x2"]), float(mark["y2"]))], (x, y)
    if kind == "pen":
        return [(float(a), float(b)) for a, b in mark["points"]], (x, y)
    return [], (x, y)


def head(start, tip):
    """The two short lines of an arrow's head."""
    angle = math.atan2(tip[1] - start[1], tip[0] - start[0])
    return [[(tip[0] + 15 * math.cos(angle + side), tip[1] + 15 * math.sin(angle + side)), tip] for side in (2.6, -2.6)]


def label_box(wide, anchor, tip, limit_x, limit_y):
    """Where a label goes: under its mark, but always on the screen."""
    w, h = wide + 20, 28
    x, y = anchor[0] - w / 2, anchor[1] + 8
    if tip and tip[1] >= anchor[1]:  # an arrow pointing down starts under its label
        y = anchor[1] - h - 6
    if y + h > limit_y - 4:
        y = anchor[1] - h - 8
    return max(4, min(x, limit_x - w - 4)), max(4, min(y, limit_y - h - 4)), w, h


def font(size):
    for name in FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def paint(picture, mark, scale):
    """Add one finished mark to a see-through picture. Drawn large and shrunk, for smooth edges."""
    points, anchor = shape(mark)
    k = 3 * scale
    words = str(mark.get("label") or "")
    lettering = font(round(15 * k))
    tip = points[-1] if mark.get("shape") == "arrow" else None
    box = label_box(lettering.getlength(words) / k, anchor, tip, picture.width / scale, picture.height / scale) if words else None
    lines = [points] if points else []
    if tip:
        lines += head(points[0], tip)
    spots = [p for line in lines for p in line] + ([box[:2], (box[0] + box[2], box[1] + box[3])] if box else [])
    left, top = (math.floor((min(p[n] for p in spots) - 6) * scale) for n in (0, 1))
    right, low = (math.ceil((max(p[n] for p in spots) + 6) * scale) for n in (0, 1))
    left, top, right, low = max(left, 0), max(top, 0), min(right, picture.width), min(low, picture.height)
    if right <= left or low <= top:
        return
    tile = Image.new("RGBA", ((right - left) * 3, (low - top) * 3))
    pen = ImageDraw.Draw(tile)

    def spot(p):
        return p[0] * k - left * 3, p[1] * k - top * 3

    colours = tuple(round(255 * c) for c in INK), tuple(round(255 * c) for c in HALO)
    for colour, thick in ((colours[1] + (140,), 7.0), (colours[0] + (255,), 3.5)):
        for line in lines:
            path, r = [spot(p) for p in line], thick * k / 2
            pen.line(path, fill=colour, width=max(1, round(thick * k)), joint="curve")
            for x, y in (path[0], path[-1]):
                pen.ellipse((x - r, y - r, x + r, y + r), fill=colour)
    if box:
        x, y = spot(box)
        pen.rounded_rectangle((x, y, x + box[2] * k, y + box[3] * k), 9 * k, fill=colours[1] + (240,))
        pen.text((x + 10 * k, y + box[3] * k / 2), words, font=lettering, fill=colours[0] + (255,), anchor="lm")
    picture.alpha_composite(tile.resize((right - left, low - top), Image.BOX), (left, top))
