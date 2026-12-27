"""Runs Claude's steps on the desktop: one job at a time, with the user able to stop it."""

import base64
import collections
import os
import sys
import tempfile
import threading
import time

from engine import PICTURE_WIDTH, Engine, StepError, Stopped, TookOver

if sys.platform == "win32":
    import msvcrt

    from windows import UI
elif sys.platform == "darwin":
    import fcntl

    from mac import UI
else:
    import fcntl

    from gtk_ui import UI

PATIENCE, LONG_PATIENCE = 8.0, 1.5  # seconds before act answers although its steps are still running


def takes_long(step):
    """Clearly a long job, so there is no point in keeping the user waiting for an answer."""
    if step.get("do") == "repeat":
        return max(float(step.get("seconds", 0)), step.get("times", 0) * float(step.get("every", 0.05))) > PATIENCE
    return step.get("do") == "react"


def text(words):
    return {"type": "text", "text": words}


class WrongApp(Exception):
    """Something else came to the front, so clicks and typing would land in the wrong place."""


class Job:
    """One list of steps and what became of it."""

    def __init__(self, steps, app=None):
        self.steps, self.app = steps, app
        self.notes, self.trouble, self.now = [], "", ""
        self.by_user = False  # the user pressed Stop
        self.over = threading.Event()


class Desktop:
    def __init__(self):
        self.ui = UI(self.stop_pressed, self.quit)
        self.pill, self.marks, self.later = self.ui.pill, self.ui.marks, self.ui.later
        self.engine = Engine(self.ui.control, self.review, self.status, self.sharing_ended)
        self.turn = threading.Lock()  # one act or look at a time
        self.job = None
        self.sent = None  # the last full picture Claude got
        self.sent_front = None  # and the app that was in front, where the system tells
        self.calls = {}
        self.dropped = collections.deque(maxlen=50)
        self.hold = None

    def run(self):
        self.ui.run()

    def quit(self):
        self.halt()
        self.engine.shutdown()
        self.ui.end()

    # -- the tools -------------------------------------------------------------

    def call(self, ident, name, args):
        if name == "stop":  # must work while something else is waiting
            return self.stop_tool(bool(args.get("end")))
        self.calls[ident] = None
        try:
            with self.turn:
                if ident in self.dropped:
                    return None
                content = self.act(ident, args) if name == "act" else self.look(args)
            return None if ident in self.dropped else content
        finally:
            self.calls.pop(ident, None)

    def cancel(self, ident):
        """The user pressed stop or Esc in Claude."""
        if ident in self.calls:
            self.dropped.append(ident)
            self.later(self.pill.decide, False)  # also when it is still asking for permission
            self.halt()

    def act(self, ident, args):
        steps = args["steps"]
        if self.sent is None and any("x" in step for step in steps):
            raise StepError("Look at the screen first. Coordinates need a picture.")
        for step in steps:
            if step.get("sensitive") == "send" and not args.get("app"):
                raise StepError("Nothing was done. Set app to the app the message is sent from, so it can't go to the wrong window.")
        self.halt()  # newer steps replace the ones still running
        fresh = self.open_screen()
        if self.marks.marks:
            self.later(self.marks.clear)
            time.sleep(0.1)
        self.engine.stop.clear()
        if fresh or self.sent is None:
            self.engine.arm(grace=0.3)
        job = self.job = Job(steps, args.get("app"))
        threading.Thread(target=self.work, args=(job,), daemon=True).start()
        job.over.wait(LONG_PATIENCE if any(map(takes_long, steps)) else PATIENCE)
        if not job.over.is_set():
            return [text(f"Still running by itself: {job.now or 'working'}. It carries on after this answer."), self.picture()]
        lines = [*job.notes, job.trouble] if job.trouble else job.notes
        if job.by_user:
            return [text(" ".join(lines))]
        if args.get("last") and not job.trouble:
            return [text(" ".join([*lines, "All steps ran."]))]
        if not job.trouble:
            try:
                self.engine.settle()
            except (TookOver, Stopped):
                pass
        return [text(" ".join(lines) or "All steps ran. The screen now:"), self.picture()]

    def look(self, args):
        self.open_screen()
        job, lines = self.job, []
        if job and args.get("wait"):
            job.over.wait(min(20.0, float(args["wait"])))
        if job and not job.over.is_set():
            lines.append(f"Still running: {job.now or 'working'}.")
        elif job and (job.notes or job.trouble):
            lines.append("The last steps: " + " ".join([*job.notes, job.trouble]).strip())
        picture = self.picture(args.get("region"))
        return [text(" ".join(lines)), picture] if lines else [picture]

    def stop_tool(self, end):
        running = self.job and not self.job.over.is_set()
        self.halt()
        self.later(self.marks.clear)
        if end:
            self.engine.shutdown()
            self.let_go()
            self.sent = None
        return [text("Stopped." if running else "Nothing was running.")]

    def picture(self, region=None):
        if region is None:
            self.sent, self.sent_front = self.engine.screen.frame, self.engine.control.front()
        data, _size = self.engine.picture(region)
        return {"type": "image", "data": base64.b64encode(data).decode(), "mimeType": "image/jpeg"}

    # -- running steps ---------------------------------------------------------

    def work(self, job):
        ending = "Done"
        try:
            for number, step in enumerate(job.steps):
                if number == 0:
                    self.still_fits(step, job)
                if step.get("do") == "mark":
                    self.mark(step)
                elif note := self.engine.run(step):
                    job.notes.append(f"{note[0].upper()}{note[1:]}.")
        except Stopped:
            ending = "Stopped"
            job.trouble = ("The user pressed Stop. Do nothing more on the screen until they ask."
                           if job.by_user else "Stopped partway.")
        except TookOver as stop:
            ending = "Over to you"
            extra = f" {stop.args[0]}." if stop.args else ""
            job.trouble = f"The user was using the computer and the screen changed, so the remaining steps were skipped.{extra}"
        except WrongApp as problem:
            ending = "Wrong app in front"
            job.trouble = str(problem)
        except StepError as problem:
            ending = "That didn't work"
            job.trouble = f"Step {number + 1} did not work: {problem}"
        except Exception as problem:
            ending = "That didn't work"
            job.trouble = f"Step {number + 1} did not work: {type(problem).__name__}: {problem}"
        job.over.set()
        if self.job is job:
            self.later(self.pill.hide_soon, ending)

    def mark(self, step):
        marks = step["marks"]
        for mark in marks:  # better a clear message now than a blank screen later
            needed = {"pen": ["points"], "text": ["x", "y", "label"], "arrow": ["x", "y", "x2", "y2"], "line": ["x", "y", "x2", "y2"]}.get(
                mark.get("shape"), ["x", "y"])
            if missing := [name for name in needed if mark.get(name) in (None, "", [])]:
                raise StepError(f"a {mark.get('shape', 'circle')} mark needs {', '.join(missing)}")
        width = min(PICTURE_WIDTH, self.engine.screen.frame.shape[1])
        self.later(self.marks.show, marks, float(step.get("seconds", 10)), width)
        time.sleep(0.5 + 0.28 * len(marks))  # so the picture shows them
        slowest = time.monotonic() + 2
        while not (self.marks.painted or self.marks.trouble) and time.monotonic() < slowest:
            time.sleep(0.05)
        if self.marks.trouble or not self.marks.painted:
            raise StepError(self.marks.trouble or "the marks did not appear on the screen")

    def still_fits(self, step, job):
        """If something changed since Claude last saw the screen, check that the plan still makes sense."""
        self.engine.check()
        if step.get("do") == "open" or self.sent is None:
            self.engine.interrupted = False
            return
        if not self.engine.same_app(self.sent, self.sent_front, sure=bool(job.app)):  # bringing the app back does no harm
            if job.app:
                self.engine.open_and_wait(job.app)
            if not job.app or not self.engine.same_app(self.sent, self.sent_front):
                raise WrongApp("Nothing was done: a different window is in front than in your last picture. "
                               "Open the right app, check the new picture, then try again.")
            job.notes.append(f"Brought {job.app} back to the front first.")
        touched, self.engine.interrupted = self.engine.interrupted, False
        if touched and not self.engine.still_there(step, self.sent):
            raise TookOver("None of these steps ran")

    def halt(self):
        """Stop whatever is running and wait until it has let go of the mouse and keys."""
        if (job := self.job) and not job.over.is_set():
            self.engine.stop.set()
            self.later(self.pill.decide, False)  # a waiting question counts as no
            job.over.wait(3)

    def stop_pressed(self):
        if (job := self.job) and not job.over.is_set():
            job.by_user = True
        self.engine.stop.set()
        self.marks.clear()

    # -- the screen ------------------------------------------------------------

    def open_screen(self):
        """Get permission to see and control the screen, once. True if that just happened."""
        if self.engine.ready:
            return False
        self.take_hold()
        try:
            if self.engine.control.asks:
                self.later(self.pill.show, self.engine.control.share_words)
            elif not self.question("share", "Let Claude see and use this computer?", 180):
                raise StepError("The user did not allow Claude to use the computer.")
            self.engine.start()
        except Exception:
            self.let_go()
            self.later(self.pill.hide_soon, "Not shared")
            raise
        self.later(self.pill.hide_soon, "Ready")
        time.sleep(0.4)  # a popup may still be closing
        return True

    def take_hold(self):
        """Two Claude sessions fighting over one mouse would be a mess."""
        path = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "helldive-screen.lock")
        self.hold = open(path, "a")
        try:
            if sys.platform == "win32":
                self.hold.seek(0)
                msvcrt.locking(self.hold.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self.hold, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.let_go()
            raise StepError("Another Claude session is controlling the screen. Ask the user to end that one first.") from None

    def let_go(self):
        if self.hold:
            self.hold.close()
            self.hold = None

    def sharing_ended(self):
        self.sent = None
        self.let_go()
        self.later(self.pill.hide_soon, "Screen sharing ended")

    def status(self, words):
        if self.job and not self.job.over.is_set():
            self.job.now = words
        self.later(self.pill.show, words)

    def question(self, kind, label, seconds):
        """Ask in the small window. True for yes."""
        answer = {"decided": threading.Event(), "yes": kind not in ("pay", "share"), "kind": kind}
        self.later(self.pill.ask, answer, label)
        answer["decided"].wait(seconds)
        self.later(self.pill.asked)
        return answer["yes"]

    def review(self, kind, label):
        """Before a step that is hard to undo. Paying needs a click; the rest go ahead unless cancelled."""
        if self.job:
            self.job.now = f"waiting for the user to allow: {label}"
        before, front = self.engine.screen.frame, self.engine.control.front()
        yes = self.question(kind, label, None if kind == "pay" else 2.0)
        if yes and self.engine.ready and not self.engine.same_app(before, front, sure=True):
            raise WrongApp(f"Not done ({label}): another window came to the front just before it. Look before trying again.")
        return yes and not self.engine.stop.is_set()
