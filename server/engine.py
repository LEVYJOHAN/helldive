"""Runs steps with whatever eyes and hands this system has. The same on Linux, Windows and Mac."""

import io
import os
import re
import threading
import time
from urllib.parse import urlparse

import numpy as np
from PIL import Image

from common import KEYS, THUMB, StepError, Stopped, TookOver

PICTURE_WIDTH = 1280  # what Claude sees; bigger pictures are slower and use more of the plan


class Engine:
    def __init__(self, control, review=None, on_step=None, on_closed=None):
        self.control = control
        self.review = review or (lambda kind, label: True)
        self.on_step = on_step or (lambda text: None)
        self._on_closed = on_closed or (lambda: None)
        self.started = False
        self.interrupted = False
        self.pen = None  # where the button is held down while drawing
        self.stop = threading.Event()
        self.opening = threading.Lock()
        self.last_input = time.monotonic()
        self.listened = 0.0

    # -- session ------------------------------------------------------------

    @property
    def screen(self):
        return self.control.screen

    @property
    def ready(self):
        return self.started and self.screen is not None

    def start(self):
        with self.opening:
            if self.ready:
                return
            try:
                self.control.start(self._closed)
                self.screen.wait_first()
            except Exception:
                self.control.close()
                raise
            self.started = True

    def _closed(self):
        self.stop.set()
        self.shutdown()
        self._on_closed()

    def shutdown(self):
        if self.started:
            self.started = False
            self.control.close()

    # -- eyes ---------------------------------------------------------------

    def _scale(self):
        """Screen units per picture pixel."""
        h, w = self.screen.frame.shape[:2]
        shown = min(PICTURE_WIDTH, w)
        lw, lh = self.control.size if self.control.size[0] else (w, h)
        return lw / shown, lh / round(h * shown / w)

    def picture(self, region=None):
        """JPEG of the whole screen, or of one region at full sharpness."""
        frame = self.screen.frame
        h, w = frame.shape[:2]
        if region:
            k = w / min(PICTURE_WIDTH, w)
            x, y, rw, rh = (int(v * k) for v in region)
            x, y = max(0, min(x, w - 8)), max(0, min(y, h - 8))
            frame = frame[y:min(h, y + max(8, rh)), x:min(w, x + max(8, rw))]
        image = Image.fromarray(frame[:, :, 2::-1].copy())
        if region:
            grow = min(2.0, PICTURE_WIDTH / image.width)
            if grow > 1:
                image = image.resize((int(image.width * grow), int(image.height * grow)), Image.LANCZOS)
        if image.width > PICTURE_WIDTH:
            image = image.resize((PICTURE_WIDTH, round(image.height * PICTURE_WIDTH / image.width)), Image.BILINEAR)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=78)
        return out.getvalue(), image.size

    def settle(self, first=0.35, quiet=0.18, limit=2.0):
        """Wait for the screen to react, then to hold still."""
        begun = time.monotonic()
        while True:
            self.check()
            now = time.monotonic()
            changed = self.screen.changed_at
            if now - begun > limit:
                return
            if changed > begun:
                if now - changed >= quiet:
                    return
            elif now - begun >= first:
                return
            time.sleep(0.02)

    # -- the user always wins -------------------------------------------------

    def arm(self, grace=0.0):
        """Start watching for the user's own input from now (plus a short grace)."""
        self.stop.clear()
        self.interrupted = False
        self.last_input = time.monotonic() + grace

    def _idle(self):
        idle = self.control.idle()
        return float("inf") if idle is None else idle

    def check(self):
        if self.stop.is_set():
            raise Stopped()
        if not self.ready:
            raise StepError("Screen sharing has ended.")
        # The system knows when the last input was. If that is later than our own last input, it was the user.
        if time.monotonic() - self._idle() > self.last_input + 0.05:
            self._give_way()

    @staticmethod
    def changed(before, after):
        """How much of the screen differs between two thumbnails."""
        if before is None or after is None or before.shape != after.shape:
            return 1.0
        return float((np.abs(after - before).max(axis=2) > 14).mean())

    def _give_way(self):
        """Pause while the user is busy with the mouse or keyboard. Carry on if they left the screen as it was."""
        before = self.screen.thumb
        self.on_step("Paused while you use the computer")
        if self.pen:  # lift it, or the user's own movements would be drawn too
            self._button("left", False)
        self.wait_until_free()
        self.interrupted = True
        if self.changed(before, self.screen.thumb) > 0.08:  # Helldive's own small window may change a little
            raise TookOver()
        if self.pen:
            self._move(*self.pen)
            time.sleep(0.03)
            self._button("left", True)
            time.sleep(0.02)

    def _listen(self):
        """Fast loops leave no quiet moment to notice the user in, so make a short one now and then."""
        now = time.monotonic()
        if now - self.listened > 0.35:
            time.sleep(max(0.0, self.last_input + 0.08 - now))
            self.listened = time.monotonic()
            self.check()

    def wait_until_free(self, quiet=0.8):
        while self._idle() < quiet:
            if self.stop.is_set():
                raise Stopped()
            time.sleep(0.1)
        self.last_input = time.monotonic()

    def _pause(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.check()
            time.sleep(min(left, 0.05))

    # -- hands --------------------------------------------------------------

    def _send(self, action, *args):
        if not self.ready:
            raise StepError("Screen sharing has ended.")
        action(*args)
        self.last_input = time.monotonic()

    def _move(self, x, y):
        """x, y are in the picture Claude saw."""
        sx, sy = self._scale()
        h, w = self.screen.frame.shape[:2]
        lw, lh = self.control.size if self.control.size[0] else (w, h)
        self._send(self.control.move, float(min(max(x * sx, 0), lw - 1)), float(min(max(y * sy, 0), lh - 1)))

    def _button(self, button, down):
        self._send(self.control.button, button, down)

    def _click(self, button="left", count=1):
        for _ in range(count):
            self._button(button, True)
            time.sleep(0.012)
            self._button(button, False)
            time.sleep(0.03 if count > 1 else 0.0)

    def _sym(self, sym, down):
        self._send(self.control.key, sym, down)

    def _chord(self, keys, hold=0.0):
        parts = [p.strip().lower() for p in re.split(r"\+(?!$)", keys.strip()) if p.strip()]
        syms = []
        for part in parts:
            if part in KEYS:
                syms.append(KEYS[part])
            elif len(part) == 1 and 0x20 < ord(part) < 0x7F:
                syms.append(ord(part))
            else:
                raise StepError(f"Unknown key: {part}")
        pressed = []
        try:
            for sym in syms:
                self._sym(sym, True)
                pressed.append(sym)
                time.sleep(0.008)
            if hold:
                self._pause(hold)
        finally:
            for sym in reversed(pressed):
                self._sym(sym, False)

    def _type(self, text):
        if any(ord(c) > 0x7E for c in text) and not self.control.types_anything:
            self.control.copy(text)  # Bangla, emoji and accents have no key here, so they are pasted
            time.sleep(0.08)
            self._chord("ctrl+v")
            return
        for n, char in enumerate(text):
            if n % 12 == 0:
                self._listen()
            if char in "\n\t" or not self.control.types_anything:
                sym = {"\n": 0xFF0D, "\t": 0xFF09}.get(char, ord(char))
                self._sym(sym, True)
                self._sym(sym, False)
            else:
                self._send(self.control.text, char)
            time.sleep(0.004)

    # -- opening things -----------------------------------------------------

    def open_and_wait(self, target):
        target = target.strip()
        path = os.path.expanduser(target)
        if urlparse(target).scheme in ("http", "https"):
            self.control.open_link(target)
        elif os.path.isabs(path) and os.path.exists(path):
            if path.rstrip("/\\").lower().endswith(self.control.programs) or (
                    os.name == "posix" and os.path.isfile(path) and os.access(path, os.X_OK)):
                raise StepError("That file is a program, so Helldive won't run it.")
            self.control.open_link(path)
        else:
            app = self.control.find_app(target)
            if not app:
                raise StepError(f'No installed app is called "{target}".')
            target = app[0]
            if self.control.bring(app, self):
                self.settle(first=0.6, quiet=0.2, limit=1.5)
                return target
            self.control.launch(app)
        self.settle(first=6.0, quiet=0.3, limit=8.0)
        return target

    # -- fast local reactions -------------------------------------------------

    def _pixels(self, region, frame=None):
        """Part of the newest frame, and its corner in picture coordinates."""
        frame = self.screen.frame if frame is None else frame
        h, w = frame.shape[:2]
        k = w / min(PICTURE_WIDTH, w)
        x, y, rw, rh = region or (0, 0, w / k, h / k)
        x0, y0 = min(w - 1, max(0, int(x * k))), min(h - 1, max(0, int(y * k)))
        return frame[y0:max(y0 + 1, int((y + rh) * k)), x0:max(x0 + 1, int((x + rw) * k)), :3], (x0, y0), k

    def _find_colour(self, colour, tolerance, region):
        part, (x0, y0), k = self._pixels(region)
        want = np.array([int(colour.lstrip("#")[i:i + 2], 16) for i in (4, 2, 0)], np.int16)
        step = 2 if part.size > 600_000 else 1
        hits = np.abs(part[::step, ::step].astype(np.int16) - want).max(axis=2) <= tolerance
        if hits.sum() * step * step < 40:
            return None
        ys, xs = np.nonzero(hits)
        # Centre on the densest spot, so two separate patches don't average to the gap between them.
        col = np.bincount(xs // 16).argmax()
        near = (xs // 16 >= col - 1) & (xs // 16 <= col + 1)
        row = np.bincount(ys[near] // 16).argmax()
        near &= (ys // 16 >= row - 1) & (ys // 16 <= row + 1)
        return (x0 + float(xs[near].mean()) * step) / k, (y0 + float(ys[near].mean()) * step) / k

    def _next_frame(self, seen, limit=0.1):
        with self.screen.new_frame:
            self.screen.new_frame.wait_for(lambda: self.screen.count != seen, limit)
            return self.screen.count

    def _react(self, step):
        """Click a colour the moment it shows up, as many times as asked."""
        colour, tolerance = step["color"], int(step.get("tolerance", 30))
        if not re.fullmatch(r"#?[0-9a-fA-F]{6}", colour):
            raise StepError("color must look like #22cc55")
        region, times = step.get("region"), int(step.get("times", 1))
        end = time.monotonic() + float(step.get("seconds", 60))
        hits, seen, armed, clicked_at = 0, -1, True, 0.0
        while hits < times and time.monotonic() < end:
            self.check()
            spot = self._find_colour(colour, tolerance, region)
            if spot is None:
                armed = True
            elif armed or time.monotonic() - clicked_at > 0.45:
                self._move(*spot)
                self._click(step.get("button", "left"))
                hits, armed, clicked_at = hits + 1, False, time.monotonic()
            seen = self._next_frame(seen)
        return f"clicked {hits} of {times}"

    def _wait_for(self, step):
        end = time.monotonic() + float(step.get("seconds", 30))
        region, colour = step.get("region"), step.get("color")
        before, seen = self._pixels(region)[0][::3, ::3].astype(np.int16), -1
        while time.monotonic() < end:
            self.check()
            if colour:
                if self._find_colour(colour, int(step.get("tolerance", 30)), region):
                    return "it appeared"
            else:
                now = self._pixels(region)[0][::3, ::3].astype(np.int16)
                if now.shape != before.shape or (np.abs(now - before).max(axis=2) > 20).mean() > 0.01:
                    return "it changed"
            seen = self._next_frame(seen)
        raise StepError("Waited, but nothing happened there.")

    # -- recognising a place again ---------------------------------------------

    @staticmethod
    def outline(frame):
        """Edges in the title bar, the strip below it and the left side: the parts of a window that stay put."""
        h, w = frame.shape[:2]
        small = Image.fromarray(frame[:, :, 2::-1].copy()).convert("L").resize((1280, round(h * 1280 / w)), Image.BILINEAR)
        grey = np.asarray(small).astype(np.int16)
        edges = np.abs(np.diff(grey, axis=1))[:-1] + np.abs(np.diff(grey, axis=0))[:, :-1] > 18
        parts = edges[30:58, 60:1160], edges[58:90, 60:], edges[90:-40, :60]
        # Lines right across are the same in every app, and would drown out what is not.
        return [part & (part.mean(axis=1, keepdims=True) < 0.5) for part in parts]

    def same_app(self, before, front=None, sure=False):
        """Whether the app in front is still the one in an earlier frame.

        Measured on real apps: a different app shares about 0.1 of the edges, the same one over 0.5.
        With sure, apps that look alike also count as different, and now and then so does the same one.
        """
        if front and (now := self.control.front()):
            return now == front  # the system simply tells
        then, now = self.outline(before), self.outline(self.screen.frame)
        if any(a.shape != b.shape for a, b in zip(then, now)):
            return False

        def alike(parts):
            both = sum(int((then[n] & now[n]).sum()) for n in parts)
            either = sum(int((then[n] | now[n]).sum()) for n in parts)
            return (both / either if either else 1.0), either

        everything, _ = alike((0, 1, 2))
        if not sure:
            return everything > 0.3
        title, side = alike((0,))[0], alike((2,))
        if side[1] < 150:  # nothing much there to go by
            return title > 0.5
        # A notification can cover the title for a moment, but not the side.
        return side[0] > 0.9 or (side[0] > 0.5 and title > 0.5)

    def still_there(self, step, before):
        """Whether the place a step is aimed at looks as it did in an earlier frame."""
        if "x" in step:
            region = max(0, step["x"] - 40), max(0, step["y"] - 20), 80, 40
        elif step.get("strokes"):
            xs, ys = zip(*(point for stroke in step["strokes"] for point in stroke))
            region = max(0, min(xs)), max(0, min(ys)), max(8, max(xs) - min(xs)), max(8, max(ys) - min(ys))
        else:
            return True  # not aimed at a place

        def blurred(frame):
            part = Image.fromarray(self._pixels(region, frame)[0].copy())
            return np.asarray(part.resize((16, 8), Image.BOX)).astype(np.int16)

        return float(np.abs(blurred(before) - blurred(self.screen.frame)).mean()) < 14

    # -- running steps --------------------------------------------------------

    @staticmethod
    def describe(step):
        """What the user sees while a step runs."""
        do = step.get("do", "?")
        return step.get("why") or {
            "click": "Clicking", "move": "Moving the mouse", "drag": "Dragging", "draw": "Drawing", "scroll": "Scrolling",
            "type": "Typing", "key": f"Pressing {step.get('keys', '')}", "open": f"Opening {step.get('target', '')}",
            "wait": "Waiting", "settle": "Waiting for the screen", "wait_for": "Watching for a change",
            "react": "Watching, ready to click", "repeat": "Repeating", "hold": f"Holding {step.get('keys', '')}",
        }.get(do, do)

    def run(self, step, fast=False):
        """Run one step. Returns a short note when there is something to report."""
        self.check()
        do = step.get("do")
        if not fast:
            self.on_step(self.describe(step))
        if step.get("sensitive"):
            if not self.review(step["sensitive"], self.describe(step)):
                raise StepError("The user cancelled this step. Ask what they want instead.")
            self.last_input = time.monotonic() + 0.3  # pressing Allow is not taking over
        if do == "click":
            if "x" in step:
                self._move(step["x"], step["y"])
                time.sleep(0.004 if fast else 0.03)  # lets hover effects catch up
            self._click(step.get("button", "left"), int(step.get("count", 1)))
            if not fast:
                self._pause(0.06)
        elif do == "move":
            self._move(step["x"], step["y"])
        elif do == "drag":
            self._move(step["x"], step["y"])
            time.sleep(0.04)
            self._button("left", True)
            try:
                for n in range(1, 13):
                    self.check()
                    self._move(step["x"] + (step["x2"] - step["x"]) * n / 12,
                               step["y"] + (step["y2"] - step["y"]) * n / 12)
                    time.sleep(0.014)
            finally:
                self._button("left", False)
        elif do == "draw":
            self._draw(step)
        elif do == "scroll":
            if "x" in step:
                self._move(step["x"], step["y"])
            for axis, amount in ((0, int(step.get("dy", 0))), (1, int(step.get("dx", 0)))):
                for _ in range(abs(amount)):
                    self._send(self.control.wheel, axis == 1, 1 if amount > 0 else -1)
                    time.sleep(0.012)
        elif do == "type":
            self._type(step["text"])
        elif do == "key":
            for _ in range(int(step.get("times", 1))):
                self._chord(step["keys"])
                self._pause(0.03)
            if not fast and re.search(r"(ctrl|control|alt|option|super|win|meta|cmd|command)\s*\+", step["keys"].lower()):
                self.settle(first=0.25, quiet=0.12, limit=1.2)  # a shortcut may open something that the next step types into
        elif do == "hold":
            self._chord(step["keys"], float(step.get("seconds", 1)))
        elif do == "open":
            return f"opened {self.open_and_wait(step['target'])}"
        elif do in ("wait", "settle"):
            seconds = float(step.get("seconds", 4))
            if step.get("exact"):
                self._pause(seconds)
            else:  # carry on as soon as the screen has reacted and holds still
                self.settle(first=seconds, quiet=0.25, limit=seconds)
        elif do == "wait_for":
            return self._wait_for(step)
        elif do == "react":
            return self._react(step)
        elif do == "repeat":
            return self._repeat(step)
        else:
            raise StepError(f"Unknown step: {do}")

    @staticmethod
    def curve(points, gap=4.0):
        """A smooth line through the points, as many small moves."""
        points = [(float(x), float(y)) for x, y in points]
        if len(points) < 3:
            ends = points
        else:
            closed = points[0] == points[-1]
            ends = [points[-2] if closed else points[0], *points, points[1] if closed else points[-1]]
        path = [points[0]]
        for n in range(len(points) - 1):
            a, b = points[n], points[n + 1]
            count = max(1, int(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 / gap))
            for i in range(1, count + 1):
                t = i / count
                if len(points) < 3:
                    path.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
                    continue
                p, q, r, s = ends[n:n + 4]  # Catmull-Rom: passes through every point
                path.append(tuple(0.5 * (2 * q[k] + (r[k] - p[k]) * t + (2 * p[k] - 5 * q[k] + 4 * r[k] - s[k]) * t * t
                                         + (3 * q[k] - p[k] - 3 * r[k] + s[k]) * t ** 3) for k in (0, 1)))
        return path

    def _draw(self, step):
        """Freehand: each stroke is one press of the mouse button."""
        strokes = step["strokes"]
        if step.get("straight"):
            paths = [[p for a, b in zip(s, s[1:]) for p in self.curve([a, b])] for s in strokes]
        else:
            paths = [self.curve(s) for s in strokes]
        pause = min(0.012, max(0.003, float(step["seconds"]) / sum(map(len, paths)))) if "seconds" in step else 0.005
        for path in paths:
            self._listen()
            self._move(*path[0])
            time.sleep(0.03)
            self._button("left", True)
            self.pen = path[0]
            try:
                time.sleep(0.02)
                for spot in path[1:]:
                    self.check()
                    self._listen()
                    self._move(*spot)
                    self.pen = spot
                    time.sleep(pause)
                time.sleep(0.02)
            finally:
                self.pen = None
                self._button("left", False)
            time.sleep(0.03)

    def _repeat(self, step):
        """A loop that runs here, without asking Claude each time round."""
        inner = step["steps"]
        times = int(step["times"]) if "times" in step else None
        end = time.monotonic() + float(step["seconds"]) if "seconds" in step else None
        if times is None and end is None:
            raise StepError("repeat needs times or seconds")
        every, done, shown = float(step.get("every", 0)), 0, 0.0
        try:
            while (times is None or done < times) and (end is None or time.monotonic() < end):
                begun = time.monotonic()
                for each in inner:
                    self._listen()
                    self.run(each, fast=True)
                done += 1
                if begun - shown > 0.5:
                    shown = begun
                    self.on_step(f"{step.get('why') or 'Repeating'} · {done}" + (f" of {times}" if times else ""))
                self._pause(max(0.0, every - (time.monotonic() - begun)))
        except (TookOver, StepError) as stop:
            stop.args = (f"{stop.args[0] if stop.args else 'interrupted'} (after {done} rounds)",)
            raise
        return f"repeated {done} times"

