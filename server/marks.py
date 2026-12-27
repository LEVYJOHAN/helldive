"""Circles, arrows and labels drawn over whatever is on screen. Clicks go straight through them."""

import math
import time

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from paint import HALO, INK, head, label_box, shape  # noqa: E402

APPEAR, FADE = 0.4, 0.5  # seconds


class Marks:
    """Everything here runs on the main thread, through GLib.idle_add."""

    def __init__(self):
        self.marks, self.scale, self.ends, self.ticking = [], 1.0, 0.0, False
        self.painted, self.trouble = False, ""  # what became of the newest marks
        self.sheet = None
        self.window = Gtk.Window(type=Gtk.WindowType.POPUP, title="Helldive marks")
        self.window.set_app_paintable(True)
        if visual := self.window.get_screen().get_rgba_visual():
            self.window.set_visual(visual)
        self.window.set_keep_above(True)
        self.window.connect("draw", self.paint)
        self.window.input_shape_combine_region(cairo.Region())  # no part of it takes clicks

    def show(self, marks, seconds, picture_width):
        display = Gdk.Display.get_default()
        area = (display.get_primary_monitor() or display.get_monitor(0)).get_geometry()
        self.scale = area.width / picture_width
        self.width, self.height = area.width, area.height
        self.painted, self.trouble = False, ""
        now = time.monotonic()
        self.marks = [(now + number * APPEAR * 0.7, mark) for number, mark in enumerate(marks)]
        self.ends = self.marks[-1][0] + APPEAR + seconds
        self.window.resize(area.width, area.height)
        self.window.move(area.x, area.y)
        self.window.show_all()
        self.animate()
        GLib.timeout_add(int((self.ends - FADE - now) * 1000), self.animate)  # time to fade away

    def clear(self):
        self.marks, self.ends = [], 0.0
        self.window.hide()

    def animate(self):
        if not self.ticking:
            self.ticking = True
            GLib.timeout_add(16, self.tick)
        return False

    def tick(self):
        now = time.monotonic()
        if self.marks and not self.window.is_composited():
            self.cut_out()
        self.window.queue_draw()
        if self.marks and now >= self.ends:
            self.clear()
        # Redrawing only while something moves keeps the computer cool, and the screen still for Claude.
        self.ticking = bool(self.marks) and (now < self.marks[-1][0] + APPEAR + 0.05 or now > self.ends - FADE - 0.05)
        return self.ticking

    # -- painting ----------------------------------------------------------------

    def paint(self, _widget, ctx):
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        if self.sheet:
            ctx.set_source_surface(self.sheet)
            ctx.paint()
        else:
            ctx.set_source_rgba(0, 0, 0, 0)
            ctx.paint()
            ctx.push_group()
            ctx.set_operator(cairo.OPERATOR_OVER)
            self.draw_all(ctx)
            ctx.pop_group_to_source()
            ctx.paint_with_alpha(max(0.0, min(1.0, (self.ends - time.monotonic()) / FADE)))
        self.painted = True
        return True

    def cut_out(self):
        """Without see-through windows (some X11 desktops), the window itself gets the shape of the marks."""
        self.sheet = cairo.ImageSurface(cairo.FORMAT_ARGB32, self.width, self.height)
        self.draw_all(cairo.Context(self.sheet))
        self.window.shape_combine_region(Gdk.cairo_region_create_from_surface(self.sheet))

    def draw_all(self, ctx):
        now = time.monotonic()
        ctx.scale(self.scale, self.scale)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        for begins, mark in self.marks:
            done = min(1.0, (now - begins) / APPEAR)
            if done > 0:
                ctx.save()
                try:  # one bad mark must not hide the others
                    self.draw(ctx, mark, 1 - (1 - done) ** 3)
                except Exception as problem:
                    self.trouble = f"the {mark.get('shape', 'circle')} mark could not be drawn ({type(problem).__name__}: {problem})"
                ctx.restore()

    def draw(self, ctx, mark, done):
        points, anchor = shape(mark)
        if points:
            tip = self.trace(ctx, points, done)
            for colour, width in ((HALO, 7.0), (INK, 3.5)):
                self.trace(ctx, points, done)
                ctx.set_source_rgba(*colour, 0.55 if colour is HALO else 1)
                ctx.set_line_width(width)
                ctx.stroke()
            if mark.get("shape") == "arrow" and done > 0.3:
                self.head(ctx, points[0], tip)
        if mark.get("label") and done > 0.5:
            self.label(ctx, str(mark["label"]), anchor, points[-1] if mark.get("shape") == "arrow" else None)

    @staticmethod
    def trace(ctx, points, done):
        """The first part of a line, so it looks drawn by hand. Returns where it got to."""
        lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
        left = sum(lengths) * done
        ctx.new_path()
        ctx.move_to(*points[0])
        tip = points[0]
        for a, b, length in zip(points, points[1:], lengths):
            part = min(1.0, left / length) if length else 1.0
            tip = (a[0] + (b[0] - a[0]) * part, a[1] + (b[1] - a[1]) * part)
            ctx.line_to(*tip)
            left -= length
            if left <= 0:
                break
        return tip

    @staticmethod
    def head(ctx, start, tip):
        for colour, width in ((HALO, 7.0), (INK, 3.5)):
            ctx.new_path()
            for side, end in head(start, tip):
                ctx.move_to(*side)
                ctx.line_to(*end)
            ctx.set_source_rgba(*colour, 0.55 if colour is HALO else 1)
            ctx.set_line_width(width)
            ctx.stroke()

    def label(self, ctx, words, anchor, tip):
        ctx.select_font_face("Ubuntu", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        ctx.set_font_size(15)
        size = ctx.text_extents(words)
        x, y, w, h = label_box(size.x_advance, anchor, tip, self.width / self.scale, self.height / self.scale)
        ctx.new_path()
        for cx, cy, a in ((x + w - 9, y + 9, -90), (x + w - 9, y + h - 9, 0), (x + 9, y + h - 9, 90), (x + 9, y + 9, 180)):
            ctx.arc(cx, cy, 9, math.radians(a), math.radians(a + 90))
        ctx.close_path()
        ctx.set_source_rgba(*HALO, 0.94)
        ctx.fill()
        ctx.set_source_rgb(*INK)
        ctx.move_to(x + 10, y + 19)
        ctx.show_text(words)
