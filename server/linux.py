"""Linux. Wayland desktops share the screen through their portal, after the user presses Share.
X11 desktops let any program see and click, so there Helldive asks the user itself.
"""

import ctypes
import os
import secrets
import subprocess
import threading
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
from gi.repository import Gio, GLib, Gst, GstApp  # noqa: E402,F401
import numpy as np  # noqa: E402

from common import KEYS, Control, PolledScreen, Screen, StepError, best_match  # noqa: E402

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"


class Portal:
    """One combined screen-share and remote-control session."""

    def __init__(self, on_closed=lambda: None):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.on_closed = on_closed
        self.handle = None
        self.node = None
        self.size = (0, 0)
        self._subs = []

    def _call(self, iface, method, args, reply=None, timeout=15000):
        return self.bus.call_sync(PORTAL, PORTAL_PATH, iface, method, args, reply, 0, timeout)

    def _request(self, iface, method, build, timeout):
        """Portal calls answer later, through a signal on a Request object."""
        token = "helldive" + secrets.token_hex(6)
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        done, box = threading.Event(), {}

        def answered(_bus, _sender, _path, _iface, _signal, params):
            box["code"], box["results"] = params.unpack()
            done.set()

        sub = self.bus.signal_subscribe(PORTAL, "org.freedesktop.portal.Request", "Response", path, None, 0, answered)
        try:
            self._call(iface, method, build({"handle_token": GLib.Variant("s", token)}))
            if not done.wait(timeout):
                raise StepError("Nobody answered the screen-share popup.")
        finally:
            self.bus.signal_unsubscribe(sub)
        if box["code"] == 1:
            raise StepError("Screen sharing was declined.")
        if box["code"]:
            raise StepError(f"The desktop refused screen control ({method}).")
        return box["results"]

    def open(self):
        made = self._request(REMOTE, "CreateSession", lambda o: GLib.Variant("(a{sv})", (
            {**o, "session_handle_token": GLib.Variant("s", "helldive" + secrets.token_hex(6))},)), 15)
        self.handle = made["session_handle"]
        self._subs.append(self.bus.signal_subscribe(
            PORTAL, "org.freedesktop.portal.Session", "Closed", self.handle, None, 0, lambda *_: self.on_closed()))
        self._request(REMOTE, "SelectDevices", lambda o: GLib.Variant("(oa{sv})", (
            self.handle, {**o, "types": GLib.Variant("u", 3)})), 15)
        self._request(CAST, "SelectSources", lambda o: GLib.Variant("(oa{sv})", (
            self.handle, {**o, "types": GLib.Variant("u", 1), "multiple": GLib.Variant("b", False),
                          "cursor_mode": GLib.Variant("u", 2)})), 15)
        got = self._request(REMOTE, "Start", lambda o: GLib.Variant("(osa{sv})", (self.handle, "", o)), 180)
        if got.get("devices", 0) & 3 != 3:
            self.close()
            raise StepError('Turn on "Allow Remote Interaction" in the popup, then press Share.')
        self.node, props = got["streams"][0]
        self.size = tuple(props.get("size", (0, 0)))

    def notify(self, method, signature, *args):
        self._call(REMOTE, method, GLib.Variant(f"(oa{{sv}}{signature})", (self.handle, {}, *args)), timeout=3000)

    def close(self):
        for sub in self._subs:
            self.bus.signal_unsubscribe(sub)
        self._subs = []
        if self.handle:
            try:
                self.bus.call_sync(PORTAL, self.handle, "org.freedesktop.portal.Session", "Close", None, None, 0, 3000)
            except GLib.Error:
                pass
            self.handle = None


class PipeWireScreen(Screen):
    def __init__(self, node):
        super().__init__()
        Gst.init(None)
        self.pipeline = Gst.parse_launch(
            f"pipewiresrc path={node} do-timestamp=true always-copy=true keepalive-time=500 "
            "! videorate drop-only=true max-rate=60 ! videoconvert ! video/x-raw,format=BGRx "
            "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false")
        self.pipeline.get_by_name("sink").connect("new-sample", self._sample)
        self.pipeline.set_state(Gst.State.PLAYING)

    def _sample(self, sink):
        sample = sink.emit("pull-sample")
        info = sample.get_caps().get_structure(0)
        w, h = info.get_value("width"), info.get_value("height")
        buf = sample.get_buffer()
        ok, mapped = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                frame = np.frombuffer(mapped.data, np.uint8)[: w * h * 4].reshape(h, w, 4).copy()
            finally:
                buf.unmap(mapped)
            self.take(frame)
        return Gst.FlowReturn.OK

    def close(self):
        self.pipeline.set_state(Gst.State.NULL)


class LinuxControl(Control):
    """What Wayland and X11 desktops have in common: installed apps and opening things."""

    programs = (".desktop", ".sh", ".appimage", ".run", ".exe", ".msi", ".bat")

    @staticmethod
    def quiet():
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("CLAUDE", "ANTHROPIC", "HELLDIVE")) and k != "GDK_BACKEND"}
        return dict(env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)

    def find_app(self, name):
        return best_match(name, [(app.get_name() or "", os.path.basename(app.get_executable() or ""), app)
                                 for app in Gio.AppInfo.get_all() if app.should_show()])

    @staticmethod
    def is_running(app):
        """Whether an app is already open, in which case it appears at once."""
        program = os.path.basename(app.get_executable() or "")
        name = (app.get_id() or "").removesuffix(".desktop")
        units = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend", "app-*"],
                               capture_output=True, text=True, timeout=3).stdout
        if name and name in units.replace("\\x2d", "-"):
            return True
        return bool(program) and subprocess.run(["pgrep", "-x", program[:15]], stdout=subprocess.DEVNULL).returncode == 0

    def launch(self, app):
        if self.launcher:
            self.launcher(app[1])
        else:
            app[1].launch([], None)

    def open_link(self, target):
        subprocess.Popen(["xdg-open", target], **self.quiet())


class WaylandControl(LinuxControl):
    asks = True
    share_words = 'Turn on "Allow Remote Interaction", then press Share'

    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.portal = None
        self.gnome = "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()

    def start(self, on_closed):
        portal = self.portal = Portal(on_closed)
        try:
            portal.open()
        except GLib.Error as problem:
            raise StepError("This desktop doesn't offer screen control to apps. Helldive works on GNOME, on KDE Plasma, "
                            f"and on X11 sessions. ({problem.message})") from None
        self.size = portal.size
        self.screen = PipeWireScreen(portal.node)
        self.screen.wait_first()
        # The first event of a new virtual device is swallowed, so spend it on something harmless.
        portal.notify("NotifyPointerMotion", "dd", 0.0, 0.0)
        self.key(KEYS["shift"], True)
        self.key(KEYS["shift"], False)
        time.sleep(0.15)

    def close(self):
        screen, portal, self.screen, self.portal = self.screen, self.portal, None, None
        if screen:
            screen.close()
        if portal:
            portal.close()

    def notify(self, *args):
        if not self.portal:
            raise StepError("Screen sharing has ended.")
        self.portal.notify(*args)

    def move(self, x, y):
        self.notify("NotifyPointerMotionAbsolute", "udd", self.portal.node if self.portal else 0, x, y)

    def button(self, name, down):
        self.notify("NotifyPointerButton", "iu", {"left": 0x110, "right": 0x111, "middle": 0x112}[name], int(down))

    def wheel(self, sideways, amount):
        self.notify("NotifyPointerAxisDiscrete", "ui", int(sideways), amount)

    def key(self, sym, down):
        self.notify("NotifyKeyboardKeysym", "iu", sym, int(down))

    def copy(self, text):
        try:
            subprocess.run(["wl-copy"], input=text.encode(), timeout=5, check=True)
        except FileNotFoundError:
            raise StepError("Typing these letters needs the wl-clipboard package.") from None

    def idle(self):
        if not self.gnome:
            return None  # only GNOME tells apps this on Wayland
        got = self.bus.call_sync(
            "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
            "org.gnome.Mutter.IdleMonitor", "GetIdletime", None, None, 0, 1000)
        return got.unpack()[0] / 1000

    def bring(self, app, engine):
        if not self.gnome or not self.is_running(app[1]):
            return False
        # GNOME won't let one app raise another's window, but its own search always does.
        engine._chord("super")
        engine.settle(first=0.5, quiet=0.12, limit=0.8)
        engine._type(app[0])
        engine.settle(first=0.5, quiet=0.2, limit=1.2)
        engine._chord("enter")
        return True


class XImage(ctypes.Structure):
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int), ("format", ctypes.c_int),
                ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int), ("bitmap_unit", ctypes.c_int),
                ("bitmap_bit_order", ctypes.c_int), ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
                ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int)]


class XIdle(ctypes.Structure):
    _fields_ = [("window", ctypes.c_ulong), ("state", ctypes.c_int), ("kind", ctypes.c_int),
                ("til_or_since", ctypes.c_ulong), ("idle", ctypes.c_ulong), ("event_mask", ctypes.c_ulong)]


class XMessage(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", ctypes.c_long * 5), ("pad", ctypes.c_long * 24)]


class X:
    """One connection to the X server. Each thread that needs one makes its own, or takes the lock."""

    lib = tst = sss = None
    ours = set()

    def __init__(self):
        p, ul, i, u = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint
        if X.lib is None:
            try:
                X.lib, X.tst, X.sss = (ctypes.CDLL(name) for name in ("libX11.so.6", "libXtst.so.6", "libXss.so.1"))
            except OSError as problem:
                raise StepError(f"Helldive needs the X11 test and screen saver libraries (libxtst6, libxss1). ({problem})") from None
            for lib, name, result, args in (
                    (X.lib, "XOpenDisplay", p, [ctypes.c_char_p]), (X.lib, "XDefaultRootWindow", ul, [p]),
                    (X.lib, "XGetImage", ctypes.POINTER(XImage), [p, ul, i, i, u, u, ul, i]),
                    (X.lib, "XDestroyImage", i, [ctypes.POINTER(XImage)]), (X.lib, "XFlush", i, [p]), (X.lib, "XSync", i, [p, i]),
                    (X.lib, "XKeysymToKeycode", ctypes.c_ubyte, [p, ul]), (X.lib, "XFree", i, [p]),
                    (X.lib, "XkbKeycodeToKeysym", ul, [p, ctypes.c_ubyte, u, u]),
                    (X.lib, "XDisplayKeycodes", i, [p, ctypes.POINTER(i), ctypes.POINTER(i)]),
                    (X.lib, "XChangeKeyboardMapping", i, [p, i, i, ctypes.POINTER(ul), i]),
                    (X.lib, "XInternAtom", ul, [p, ctypes.c_char_p, i]),
                    (X.lib, "XSendEvent", i, [p, ul, i, ctypes.c_long, p]),
                    (X.lib, "XGetWindowProperty", i, [p, ul, ul, ctypes.c_long, ctypes.c_long, i, ul, ctypes.POINTER(ul),
                                                      ctypes.POINTER(i), ctypes.POINTER(ul), ctypes.POINTER(ul), ctypes.POINTER(p)]),
                    (X.tst, "XTestFakeMotionEvent", i, [p, i, i, i, ul]), (X.tst, "XTestFakeButtonEvent", i, [p, u, i, ul]),
                    (X.tst, "XTestFakeKeyEvent", i, [p, u, i, ul]), (X.sss, "XScreenSaverQueryInfo", i, [p, ul, ctypes.POINTER(XIdle)])):
                call = getattr(lib, name)
                call.restype, call.argtypes = result, args
            # A window can vanish while Helldive asks about it. That must not end the program.
            handler = ctypes.CFUNCTYPE(i, p, p)
            X.lib.XSetErrorHandler.restype, X.lib.XSetErrorHandler.argtypes = p, [p]
            before = []
            X.handler = handler(lambda d, e: 0 if d in X.ours or not before[0] else handler(before[0])(d, e))
            before.append(X.lib.XSetErrorHandler(ctypes.cast(X.handler, p)))
        self.d = X.lib.XOpenDisplay(None)
        if not self.d:
            raise StepError("Can't reach the X11 screen.")
        X.ours.add(self.d)
        self.root = X.lib.XDefaultRootWindow(self.d)

    def atom(self, name):
        return self.lib.XInternAtom(self.d, name.encode(), 0)

    def prop(self, window, name):
        """A window property, as a list of numbers or as bytes."""
        kind, form = ctypes.c_ulong(), ctypes.c_int()
        count, left, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        self.lib.XGetWindowProperty(self.d, window, self.atom(name), 0, 4096, 0, 0, kind, form, count, left, data)
        if not data.value:
            return None
        try:
            if form.value == 32:
                return list(ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[: count.value])
            return ctypes.string_at(data, count.value)
        finally:
            self.lib.XFree(data)


class X11Control(LinuxControl):
    types_anything = True

    def __init__(self, area):
        self.area = area  # x, y, width and height of the main monitor, in pixels
        self.size = area[2:]
        self.lock = threading.RLock()
        self.x = None
        self.spare = None

    def camera(self):
        x, (left, top, width, height) = X(), self.area

        def take():
            got = X.lib.XGetImage(x.d, x.root, left, top, width, height, 0xFFFFFFFF, 2)
            if not got:
                raise OSError("no picture from the X server")
            image = got.contents
            try:
                if image.bits_per_pixel != 32:
                    raise OSError(f"{image.bits_per_pixel} bit screens are not supported")
                raw = ctypes.string_at(image.data, image.bytes_per_line * image.height)
            finally:
                X.lib.XDestroyImage(got)
            return np.frombuffer(raw, np.uint8).reshape(height, -1, 4)[:, :width]
        return take

    def start(self, on_closed):
        if not self.x:
            self.x = X()
        self.screen = PolledScreen(self.camera)

    def close(self):
        screen, self.screen = self.screen, None
        if screen:
            screen.close()

    def move(self, x, y):
        with self.lock:
            X.tst.XTestFakeMotionEvent(self.x.d, -1, int(x) + self.area[0], int(y) + self.area[1], 0)
            X.lib.XFlush(self.x.d)

    def button(self, name, down):
        with self.lock:
            X.tst.XTestFakeButtonEvent(self.x.d, {"left": 1, "middle": 2, "right": 3}[name], int(down), 0)
            X.lib.XFlush(self.x.d)

    def wheel(self, sideways, amount):
        with self.lock:
            number = (7 if amount > 0 else 6) if sideways else (5 if amount > 0 else 4)
            for down in (1, 0):
                X.tst.XTestFakeButtonEvent(self.x.d, number, down, 0)
            X.lib.XFlush(self.x.d)

    def key(self, sym, down):
        with self.lock:
            d = self.x.d
            code = X.lib.XKeysymToKeycode(d, sym)
            shifted = False
            if not code or sym not in (X.lib.XkbKeycodeToKeysym(d, code, 0, 0), X.lib.XkbKeycodeToKeysym(d, code, 0, 1)):
                code = self.borrow(sym)
            elif X.lib.XkbKeycodeToKeysym(d, code, 0, 0) != sym:
                shifted = True
            shift = X.lib.XKeysymToKeycode(d, KEYS["shift"])
            if shifted and down:
                X.tst.XTestFakeKeyEvent(d, shift, 1, 0)
            X.tst.XTestFakeKeyEvent(d, code, int(down), 0)
            if shifted and not down:
                X.tst.XTestFakeKeyEvent(d, shift, 0, 0)
            X.lib.XFlush(d)

    def borrow(self, sym):
        """Give an unused key this meaning for a moment, for characters the keyboard doesn't have."""
        d = self.x.d
        if self.spare is None:
            low, high = ctypes.c_int(), ctypes.c_int()
            X.lib.XDisplayKeycodes(d, low, high)
            free = [code for code in range(high.value, low.value, -1)
                    if not any(X.lib.XkbKeycodeToKeysym(d, code, 0, level) for level in range(4))]
            if not free:
                raise StepError("This keyboard layout can't type that character.")
            self.spare = [free[0], None]
        if self.spare[1] != sym:
            X.lib.XChangeKeyboardMapping(d, self.spare[0], 2, (ctypes.c_ulong * 2)(sym, sym), 1)
            X.lib.XSync(d, 0)
            time.sleep(0.05)  # apps need a moment to hear about the new key
            self.spare[1] = sym
        return self.spare[0]

    def text(self, char):
        sym = ord(char) if ord(char) < 0x100 else 0x1000000 | ord(char)
        self.key(sym, True)
        self.key(sym, False)
        if ord(char) > 0x7E:
            time.sleep(0.03)

    def idle(self):
        with self.lock:
            info = XIdle()
            if not X.sss.XScreenSaverQueryInfo(self.x.d, self.x.root, info):
                return None
            return info.idle / 1000

    # -- windows ---------------------------------------------------------------

    def kind(self, window):
        name = self.x.prop(window, "WM_CLASS") if window else None
        return name.rstrip(b"\0").split(b"\0")[-1].decode(errors="replace").lower() if name else None

    def front(self):
        with self.lock:
            window = self.x.prop(self.x.root, "_NET_ACTIVE_WINDOW") if self.x else None
            return self.kind(window[0]) if window else None

    def bring(self, app, engine):
        names = {(app[1].get_id() or "").removesuffix(".desktop").lower(), app[0].lower(),
                 (app[1].get_string("StartupWMClass") or "").lower(), os.path.basename(app[1].get_executable() or "").lower()} - {""}
        with self.lock:
            for window in reversed(self.x.prop(self.x.root, "_NET_CLIENT_LIST_STACKING")
                                   or self.x.prop(self.x.root, "_NET_CLIENT_LIST") or []):
                if self.kind(window) in names:
                    ask = XMessage(type=33, display=self.x.d, window=window, format=32,
                                   message_type=self.x.atom("_NET_ACTIVE_WINDOW"))
                    ask.data[0] = 2  # asked for by the user, as a taskbar would
                    X.lib.XSendEvent(self.x.d, self.x.root, 0, 0x180000, ctypes.byref(ask))
                    X.lib.XFlush(self.x.d)
                    return True
        return False
