"""The small window and the marks on Linux, with GTK."""

import os
import threading

os.environ["GDK_BACKEND"] = "x11"  # Wayland desktops only let XWayland windows stay on top

import gi  # noqa: E402

gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkX11, GLib, GLibUnix, Gtk, Pango  # noqa: E402

import ui  # noqa: E402
from linux import WaylandControl, X11Control  # noqa: E402
from marks import Marks  # noqa: E402

CSS = b"""
window.helldive { background: transparent; }
.card { background: #16191E; border: 1px solid #2B3038; border-radius: 16px; padding: 10px; }
.card label { color: #D9DEE5; font-size: 14px; }
.card button { background: #20252C; color: #D9DEE5; border: 1px solid #333A44; border-radius: 10px;
  padding: 6px 12px; min-height: 26px; box-shadow: none; text-shadow: none; }
.card button:hover { background: #2B313A; }
.card button.hot, .card button.hot label { background: #FF7A45; color: #16191E; border-color: #FF7A45; font-weight: bold; }
"""


class Pill(ui.Pill):
    def __init__(self, on_stop):
        super().__init__(on_stop)
        style = Gtk.CssProvider()
        style.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), style, 800)
        self.window = Gtk.Window(type=Gtk.WindowType.POPUP, title="Helldive", resizable=False)
        self.window.get_style_context().add_class("helldive")
        self.window.set_app_paintable(True)
        if visual := self.window.get_screen().get_rgba_visual():
            self.window.set_visual(visual)
        self.window.set_keep_above(True)
        row = Gtk.Box(spacing=8)
        row.get_style_context().add_class("card")
        row.set_size_request(320, -1)
        self.window.add(row)
        self.label = Gtk.Label(xalign=0, hexpand=True, wrap=True, lines=3, ellipsize=Pango.EllipsizeMode.END,
                               width_chars=26, max_width_chars=34)
        self.yes = Gtk.Button(label="Allow", no_show_all=True)
        self.yes.get_style_context().add_class("hot")
        self.yes.connect("clicked", lambda *_: self.decide(True))
        self.no = Gtk.Button(label="Stop")
        self.no.connect("clicked", lambda *_: self.pressed_no())
        for widget in (self.label, self.yes, self.no):
            widget.set_valign(Gtk.Align.CENTER)
            row.add(widget)

    def render(self, words, yes, no):
        self.label.set_text(words)
        self.yes.set_label(yes or "Allow")
        self.yes.set_visible(bool(yes))
        self.no.set_label(no)
        self.window.show_all()
        self.window.resize(1, 1)
        area = monitor().get_workarea()
        _least, size = self.window.get_preferred_size()
        self.window.move(area.x + area.width - size.width - 16, area.y + area.height - size.height - 16)

    def hide(self):
        self.window.hide()

    def after(self, seconds, action):
        GLib.timeout_add(int(seconds * 1000), lambda: action() and False)


def monitor():
    display = Gdk.Display.get_default()
    return display.get_primary_monitor() or display.get_monitor(0)


class UI:
    def __init__(self, on_stop, on_quit):
        if not Gtk.init_check([])[0]:
            raise RuntimeError("no graphical desktop")
        self.pill, self.marks = Pill(on_stop), Marks()
        if os.environ.get("XDG_SESSION_TYPE") == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
            self.control = WaylandControl()
        else:
            area, scale = monitor().get_geometry(), monitor().get_scale_factor()
            self.control = X11Control(tuple(v * scale for v in (area.x, area.y, area.width, area.height)))
        self.control.launcher = self.launch_app
        for signal in (1, 2, 15):
            GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal, lambda *_: on_quit() or True)

    @staticmethod
    def later(action, *args):
        """Run something on the main thread, from any thread."""
        GLib.idle_add(lambda: action(*args) and False)

    @staticmethod
    def run():
        Gtk.main()

    def end(self):
        self.later(Gtk.main_quit)

    def launch_app(self, app):
        """Start an app the way the desktop does, so its window comes to the front."""
        done = threading.Event()

        def launch():
            try:
                context = Gdk.Display.get_default().get_app_launch_context()
                self.pill.window.realize()
                context.set_timestamp(GdkX11.x11_get_server_time(self.pill.window.get_window()))
                for name in os.environ:
                    if name == "GDK_BACKEND" or name.startswith(("CLAUDE", "ANTHROPIC", "HELLDIVE")):
                        context.unsetenv(name)
                app.launch([], context)
            except GLib.Error:
                pass  # the picture will show that nothing opened
            done.set()

        GLib.idle_add(launch)
        done.wait(5)
