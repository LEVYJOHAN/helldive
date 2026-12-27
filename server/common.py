"""What every system shares: errors, key names, and keeping track of screen pictures."""

import re
import threading
import time

import numpy as np

THUMB = 6  # the change detector looks at every 6th pixel
KEYS = {  # names Claude uses, as X11 key numbers. Windows and Mac translate them.
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "esc": 0xFF1B, "escape": 0xFF1B,
    "backspace": 0xFF08, "delete": 0xFFFF, "del": 0xFFFF, "insert": 0xFF63, "space": 0x20,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
    "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "ctrl": 0xFFE3, "control": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9, "option": 0xFFE9,
    "super": 0xFFEB, "win": 0xFFEB, "meta": 0xFFEB, "cmd": 0xFFEB, "command": 0xFFEB, "print": 0xFF61, "menu": 0xFF67,
    "plus": 0x2B, "minus": 0x2D,
    "playpause": 0x1008FF14, "nexttrack": 0x1008FF17, "previoustrack": 0x1008FF16,
    "volumeup": 0x1008FF13, "volumedown": 0x1008FF11, "volumemute": 0x1008FF12,
    **{f"f{n}": 0xFFBD + n for n in range(1, 13)},
}


class Stopped(Exception):
    """The user pressed Stop, or said something new."""


class TookOver(Exception):
    """The user touched the mouse or keyboard."""


class StepError(Exception):
    pass


class Control:
    """Eyes and hands on one system. linux.py, windows.py and mac.py each fill this in."""

    asks = False  # the system shows its own permission popup, so Helldive doesn't have to
    share_words = "Waiting for you to allow it"
    types_anything = False  # text() can type every character, also ones without a key
    programs = ()  # endings of files that would run as a program
    launcher = None  # the window toolkit's own way to start an app, where that works better
    screen = None
    size = (0, 0)  # the screen in mouse units, which can differ from pixels

    def start(self, on_closed): ...
    def close(self): ...
    def move(self, x, y): ...
    def button(self, name, down): ...
    def wheel(self, sideways, amount): ...
    def key(self, sym, down): ...
    def text(self, char): ...

    def idle(self):
        """Seconds since the last input from anyone. None if this system won't say."""

    def front(self):
        """Which app is in front. None if this system won't say."""

    def find_app(self, name):
        """The best matching installed app, as (name, whatever launch needs)."""

    def bring(self, app, engine):
        """Bring an app that is already open to the front. False if it isn't open or that can't be done."""
        return False

    def launch(self, app): ...
    def open_link(self, target): ...


class Screen:
    """Keeps the newest frame, and knows when the screen last changed."""

    def __init__(self):
        self.new_frame = threading.Condition()
        self.frame = self.thumb = None
        self.count = 0
        self.changed_at = 0.0

    def take(self, frame):
        """A new picture: height x width x 4, blue green red and one spare."""
        thumb = frame[::THUMB, ::THUMB, :3].astype(np.int16)
        with self.new_frame:
            if self.thumb is None or self.thumb.shape != thumb.shape:
                changed = 1.0
            else:
                changed = float((np.abs(thumb - self.thumb).max(axis=2) > 14).mean())
            self.frame, self.thumb = frame, thumb
            self.count += 1
            if changed > 0.002:  # ignores a blinking caret or a moving mouse pointer
                self.changed_at = time.monotonic()
            self.new_frame.notify_all()

    def wait_first(self, timeout=8):
        with self.new_frame:
            if not self.new_frame.wait_for(lambda: self.frame is not None, timeout):
                raise StepError("The screen is shared, but no picture arrived.")

    def close(self): ...


class PolledScreen:
    """For systems where Helldive takes the pictures itself: only while someone is looking at them."""

    REST, PACE = 1.5, 0.03  # seconds without interest before it rests, and between pictures

    def __init__(self, open_camera):
        self.kept = Screen()
        self.new_frame = self.kept.new_frame
        self.wake = threading.Event()
        self.asked = self.taken = 0.0
        self.closed, self.trouble = False, ""
        threading.Thread(target=self.watch, args=(open_camera,), daemon=True).start()

    def watch(self, open_camera):
        try:
            camera = open_camera()  # must be made in the thread that uses it
        except Exception as problem:
            self.trouble = f"{type(problem).__name__}: {problem}"
            return
        while not self.closed:
            if time.monotonic() - self.asked > self.REST:
                self.wake.clear()
                if time.monotonic() - self.asked > self.REST and not self.closed:  # nobody asked just now
                    self.wake.wait()
                continue
            begun = time.monotonic()
            try:
                frame = camera()
                self.taken, self.trouble = begun, ""
                self.kept.take(frame)
            except Exception as problem:  # a locked screen, for example
                self.trouble = f"{type(problem).__name__}: {problem}"
                time.sleep(0.2)
            time.sleep(max(0.005, self.PACE - (time.monotonic() - begun)))

    def fresh(self):
        now = time.monotonic()
        self.asked = now
        if now - self.taken > 0.5:
            self.wake.set()
            with self.new_frame:
                if not self.new_frame.wait_for(lambda: self.taken >= now, 4):
                    raise StepError(f"Can't see the screen right now. {self.trouble}".strip())
        return self.kept

    frame = property(lambda self: self.fresh().frame)
    thumb = property(lambda self: self.fresh().thumb)
    count = property(lambda self: self.fresh().count)
    changed_at = property(lambda self: self.fresh().changed_at)

    def wait_first(self):
        self.fresh()

    def close(self):
        self.closed = True
        self.wake.set()


def simple(name):
    return re.sub(r"[^\w ]", "", name.lower()).strip()


def best_match(name, apps):
    """The app that best matches a spoken or typed name. apps: (title, program, anything)."""
    want = simple(name)
    best, best_score = None, 0
    for title, program, app in apps if want else ():
        plain = simple(title)
        if want in (plain, simple(program)) or want.replace(" ", "") == plain.replace(" ", ""):
            score = 100
        elif plain.startswith(want + " ") or plain.endswith(" " + want):
            score = 80 - len(plain) * 0.1
        elif len(want) > 3 and re.search(rf"\b{re.escape(want)}\b", plain):
            score = 60 - len(plain) * 0.1
        else:
            continue
        if score > best_score:
            best, best_score = (title, app), score
    return best
