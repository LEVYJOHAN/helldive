"""Uses Helldive on this computer's real screen, against a small test window. For throwaway machines:
it presses Allow by itself and moves the mouse. Usage: selftest.py [folder for pictures]"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import server  # noqa: E402

if "--installed" not in sys.argv:
    server.get_packages()
import desktop  # noqa: E402

args = [a for a in sys.argv[1:] if not a.startswith("--")]
out = args[0] if args else tempfile.mkdtemp()
os.makedirs(out, exist_ok=True)
log = os.path.join(out, "events.log")
open(log, "w").close()
hands = desktop.Desktop()
failed = []


def events(since, kind):
    return [e[2:] for e in map(json.loads, open(log, encoding="utf-8")) if e[0] >= since and e[1] == kind]


def check(name, good, detail=""):
    print(("ok    " if good else "FAIL  ") + name, detail, flush=True)
    if not good:
        failed.append(name)


number = [0]


def act(*steps, **more):
    number[0] += 1
    content = hands.call(number[0], "act", {"steps": list(steps), **more})
    for part in content:
        if part["type"] == "image":
            with open(os.path.join(out, f"{number[0]:02}.jpg"), "wb") as file:
                file.write(base64.b64decode(part["data"]))
    return " ".join(part.get("text", "") for part in content)


def dark():
    """How much of the screen is black, to see that marks do not cover it."""
    return float((hands.engine.screen.frame[:, :, :3].max(axis=2) < 8).mean())


def orange():
    f = hands.engine.screen.frame[:, :, :3].astype(int)
    return int(((f[:, :, 2] > 215) & (abs(f[:, :, 1] - 122) < 35) & (f[:, :, 0] < 120)).sum())


def tests():
    python = os.environ.get("TARGET_PYTHON", sys.executable)
    target = subprocess.Popen([python, "-B", os.path.join(HERE, "target.py"), log], stdin=subprocess.DEVNULL)
    while not (ready := events(0, "ready")):
        if target.poll() is not None:
            raise RuntimeError("the test window did not start")
        time.sleep(0.1)
    entry, canvas = ready[0]

    asked = threading.Thread(target=lambda: act({"do": "wait", "seconds": 0.1}))
    asked.start()
    time.sleep(1.2)
    check("asks before the first use", hands.pill.answer is not None and not hands.engine.ready, hands.engine.control.asks)
    hands.later(hands.pill.decide, True)
    asked.join(20)
    check("shares after Allow", hands.engine.ready)
    if not hands.engine.ready:
        return target
    sx, sy = hands.engine._scale()
    frame = hands.engine.screen.frame
    print("      picture", frame.shape, "mouse area", hands.engine.control.size, "front", hands.engine.control.front())
    check("sees something", frame[:, :, :3].std() > 3, round(float(frame[:, :, :3].std()), 1))

    def at(box, x, y):
        return {"x": (box[0] + x) / sx, "y": (box[1] + y) / sy}

    def stroke(*points):
        return {"do": "draw", "strokes": [[[(canvas[0] + x) / sx, (canvas[1] + y) / sy] for x, y in points]]}

    # The test window itself can't take other letters on X11.
    text = "Hello, World! a@b #1" + (" é বাং" if sys.platform != "linux" else "")
    since = time.time()
    said = act({"do": "click", **at(entry, 100, entry[3] // 2)}, {"do": "type", "text": text})
    time.sleep(0.4)
    got = (events(since, "text") or [[""]])[-1][0]
    check("click and type", got == text, ascii(got) + " " + said)
    cmd = "cmd" if sys.platform == "darwin" else "ctrl"
    said = act({"do": "click", "count": 3, **at(entry, 100, entry[3] // 2)}, {"do": "type", "text": "new"})
    time.sleep(0.4)
    got = (events(since, "text") or [[""]])[-1][0]
    check("triple click selects all", got == "new", ascii(got) + " " + said)
    act({"do": "key", "keys": "backspace", "times": 3})
    time.sleep(0.3)
    got = (events(since, "text") or [["?"]])[-1][0]
    check("keys", got == "", ascii(got))
    act({"do": "type", "text": "gone"}, {"do": "key", "keys": f"{cmd}+a"}, {"do": "key", "keys": f"{cmd}+x"})
    time.sleep(0.3)
    print("      select all and cut leaves", ascii((events(since, "text") or [["?"]])[-1][0]))

    since = time.time()
    act({"do": "click", "count": 2, **at(canvas, 50, 50)}, {"do": "scroll", "dy": 2, **at(canvas, 60, 60)})
    time.sleep(0.3)
    check("double click", len(events(since, "double")) == 1)
    check("scroll down", events(since, "wheel")[:1] == [["down"]], events(since, "wheel"))

    since = time.time()
    said = act(stroke((100, 200), (400, 100), (600, 200)))
    time.sleep(0.4)
    strokes = events(since, "stroke")
    near = strokes and all(abs(a - b) <= 3 for a, b in zip(strokes[-1][1] + strokes[-1][2], (100, 200, 600, 200)))
    check("draws a smooth line", bool(near) and strokes[-1][0] > 30, f"{strokes} {said}")

    act({"do": "wait", "seconds": 2, "exact": True})  # the small window has gone again
    clean = hands.engine.screen.frame
    before, since = orange(), time.time()
    said = act({"do": "mark", "seconds": 4, "marks": [
        {"shape": "circle", **at(canvas, 200, 100), "w": 80, "h": 60}, {"shape": "arrow", **at(canvas, 50, 150), "x2": (canvas[0] + 180) / sx,
         "y2": (canvas[1] + 130) / sy, "label": "look here"}, {"shape": "pen", "points": [list(at(canvas, *p).values()) for p in ((400, 50), (450, 90), (500, 50))]}]})
    shown, covered = orange(), dark()
    check("marks are visible", shown > before + 300, f"{before} -> {shown} {said}")
    was = float((clean[:, :, :3].max(axis=2) < 8).mean())
    check("marks do not cover the screen", covered < was + 0.05, f"{was:.2f} -> {covered:.2f}")
    act_steps = {"do": "click", **at(canvas, 240, 130)}
    clicked = time.time()
    hands.engine._move(act_steps["x"], act_steps["y"])
    hands.engine._click()
    time.sleep(0.4)
    check("clicks go through the marks", len(events(clicked, "stroke")) == 1 and orange() > before + 300)
    while orange() > before + 100 and time.time() - since < 12:
        time.sleep(0.05)
    check("marks fade in time", 3.5 < time.time() - since < 8, round(time.time() - since, 1))

    time.sleep(0.4)
    now = hands.engine.screen.frame
    x, y, wide, high = (round(v) for v in (*at(canvas, 150, 60).values(), 90, 120))
    k = now.shape[1] / min(1280, now.shape[1])
    spot = slice(int(y * k), int((y + high) * k)), slice(int(x * k), int((x + wide) * k)), slice(0, 3)
    left = float((abs(now[spot].astype(int) - clean[spot].astype(int)).max(axis=2) > 25).mean())
    check("marks leave nothing behind", left < 0.02, round(left, 3))

    # Someone else uses the mouse: Helldive must notice and wait.
    act({"do": "wait", "seconds": 0.2})
    since = time.time()

    def nudge():
        time.sleep(1.0)
        for n in range(12):
            hands.engine.control.move(canvas[0] + 300 + n * 4, canvas[1] + 250)
            time.sleep(0.03)
    threading.Thread(target=nudge).start()
    said = act({**stroke((50, 60), (700, 60)), "seconds": 3})
    began = time.time()
    hands.job.over.wait(20)
    said += f" (and {time.time() - began:.1f}s more)"
    time.sleep(0.4)
    check("lifts the pen when the user moves the mouse", len(events(since, "stroke")) == 2, f"{events(since, 'stroke')} {said}")

    since = time.time()
    said = act({"do": "repeat", "times": 5000, "every": 0.05, "steps": [{"do": "click", **at(canvas, 300, 200)}]})
    count = len(events(since, "stroke"))
    pressed = time.time()
    hands.later(hands.pill.pressed_no)
    time.sleep(0.8)
    late = len(events(pressed + 0.3, "stroke"))
    check("loop runs by itself and Stop ends it", count > 5 and late == 0 and "Still running" in said, f"{count} clicks, {late} after Stop")

    act({"do": "wait", "seconds": 0.2})
    since, box = time.time(), []
    waiting = threading.Thread(target=lambda: box.append(act({"do": "click", **at(canvas, 300, 200), "sensitive": "pay", "why": "test"})))
    waiting.start()
    time.sleep(1.5)
    asking = hands.pill.answer is not None
    hands.later(hands.pill.decide, False)
    waiting.join(15)
    check("paying waits and can be refused", asking and not events(since, "stroke"), box)

    app = {"win32": "Notepad", "darwin": "TextEdit"}.get(sys.platform)
    if app:
        front = hands.engine.control.front()
        said = act({"do": "open", "target": app})
        now = hands.engine.control.front()
        check(f"opens {app}", now and now != front and app.lower() in now.lower(), f"{front} -> {now} {said}")
        said = act({"do": "open", "target": "Finder" if sys.platform == "darwin" else "Helldive Target"})
        check("switches away", hands.engine.control.front() != now, f"{hands.engine.control.front()} {said}")
        begun = time.monotonic()
        said = act({"do": "open", "target": app}, last=True)
        check("switches back", hands.engine.control.front() == now, f"{hands.engine.control.front()} in {time.monotonic() - begun:.1f}s {said}")
    return target


def run():
    target = None
    try:
        target = tests()
    except Exception:
        traceback.print_exc()
        failed.append("crashed")
    if target:
        target.kill()
    print("FAILED: " + ", ".join(failed) if failed else "ALL GOOD", flush=True)
    hands.quit()
    time.sleep(1)
    print("did not end by itself", flush=True)
    os._exit(2)


threading.Thread(target=run, daemon=True).start()
hands.run()
sys.stdout.flush()
os._exit(1 if failed else 0)
