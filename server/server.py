"""Helldive's MCP server: gives Claude Code the look, act and stop tools.

It is started with every Claude session, so it stays tiny until a tool is used.
Only then does it load the part for this system and ask the user for permission.
On Windows and Mac it first fetches the few Python packages it needs, once.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")
PACKAGES = ["numpy>=1.26,<3", "pillow>=10.1,<14", "mss>=9,<11"]
if SYSTEM == "macOS":
    PACKAGES.append("pyobjc-framework-Quartz>=10,<13")
SHORTCUTS = "Shortcuts use cmd, not ctrl: cmd+c, cmd+l, cmd+space." if SYSTEM == "macOS" else "Shortcuts use ctrl: ctrl+c, ctrl+l."

NUMBER, TEXT, WHOLE = {"type": "number"}, {"type": "string"}, {"type": "integer"}
REGION = {"type": "array", "items": NUMBER, "minItems": 4, "maxItems": 4, "description": "[x, y, width, height]"}

STEP = {
    "type": "object",
    "properties": {
        "do": {"type": "string", "enum": ["click", "move", "drag", "scroll", "type", "key", "hold", "open", "draw",
                                          "mark", "wait", "wait_for", "react", "repeat"]},
        "x": NUMBER, "y": NUMBER, "x2": NUMBER, "y2": NUMBER,
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "count": {**WHOLE, "description": "2 for a double click"},
        "text": TEXT,
        "keys": {**TEXT, "description": "for key and hold, like enter or ctrl+l"},
        "target": {**TEXT, "description": "for open: app name, https link or file path"},
        "dx": WHOLE, "dy": {**WHOLE, "description": "scroll notches, positive is down"},
        "seconds": NUMBER, "times": WHOLE,
        "every": {**NUMBER, "description": "for repeat: seconds from one round to the next"},
        "color": {**TEXT, "description": "for react and wait_for, like #22cc55"}, "tolerance": WHOLE,
        "region": REGION,
        "steps": {"type": "array", "items": {"type": "object"}, "description": "for repeat"},
        "strokes": {"type": "array", "items": {"type": "array", "items": {"type": "array", "items": NUMBER}},
                    "description": "for draw: each stroke is a list of [x, y], joined by a smooth curve"},
        "straight": {"type": "boolean", "description": "for draw: straight lines between the points, with sharp corners"},
        "marks": {"type": "array", "description": "for mark: drawn over the screen, nothing is clicked", "items": {
            "type": "object", "properties": {
                "shape": {"type": "string", "enum": ["circle", "box", "arrow", "line", "pen", "text"]},
                "x": NUMBER, "y": NUMBER,
                "w": {**NUMBER, "description": "circle and box: size of the thing at x, y (its top left corner)"},
                "h": NUMBER, "x2": {**NUMBER, "description": "arrow and line: where it ends"}, "y2": NUMBER,
                "points": {"type": "array", "items": {"type": "array", "items": NUMBER}}, "label": TEXT}}},
        "exact": {"type": "boolean", "description": "for wait: the full time, even if the screen settles sooner"},
        "sensitive": {"type": "string", "enum": ["send", "delete", "pay"],
                      "description": "only on a step that messages people, deletes for good or spends money"},
        "why": {**TEXT, "description": "with sensitive: a few words the user will see"},
    },
    "required": ["do"],
}

TOOLS = [
    {
        "name": "act",
        "description": f"Control the user's {SYSTEM} desktop. {SHORTCUTS} Do these steps in order, then get a picture of the screen. x and y are "
                       "pixels in the newest full picture. If the steps take long, this returns while they carry on.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {"type": "array", "minItems": 1, "items": STEP},
                "app": {**TEXT, "description": "The app these steps are for. If another window got in front, it is brought "
                                               "back first. Always set it when typing or sending"},
                "last": {"type": "boolean", "description": "These steps surely complete the request, so skip the picture"},
            },
            "required": ["steps"],
        },
    },
    {
        "name": "look",
        "description": "See the user's desktop. Give region to read small text sharply. Steps still running carry on.",
        "inputSchema": {"type": "object", "properties": {
            "region": REGION,
            "wait": {**NUMBER, "description": "first wait up to this many seconds (at most 20) for running steps to end"}}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "stop",
        "description": "Stop the steps that are running on the user's desktop.",
        "inputSchema": {"type": "object", "properties": {
            "end": {"type": "boolean", "description": "also stop sharing the screen, when the user is done with Helldive"}}},
    },
]

out_lock = threading.Lock()
wanted = threading.Event()  # set when a tool is used for the first time
loaded = threading.Event()
hands = None
trouble = ""


def send(message):
    with out_lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()


def call(ident, params):
    wanted.set()
    loaded.wait()
    try:
        if not hands:
            raise RuntimeError(trouble)
        content, bad = hands.call(ident, params["name"], params.get("arguments") or {}), False
    except Exception as problem:
        content, bad = [{"type": "text", "text": f"That did not work: {problem}"}], True
    if content is not None:  # None: Claude Code cancelled the call and wants no answer
        send({"id": ident, "result": {"content": content, "isError": bad}})


def read():
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        ident, method, params = message.get("id"), message.get("method"), message.get("params") or {}
        if method == "notifications/cancelled" and hands:
            hands.cancel(params.get("requestId"))
        if ident is None:
            continue
        if method == "initialize":
            send({"id": ident, "result": {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "helldive", "version": "0.2.0"},
                "instructions": f"See and control the user's own {SYSTEM} desktop. {SHORTCUTS} "
                                "Use the helldive skill first: it says how."}})
        elif method == "tools/list":
            send({"id": ident, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            threading.Thread(target=call, args=(ident, params), daemon=True).start()
        elif method == "ping":
            send({"id": ident, "result": {}})
        else:
            send({"id": ident, "error": {"code": -32601, "message": "not supported"}})
    # Claude Code has closed this session.
    if hands:
        hands.quit()
        time.sleep(1.5)  # normally the main thread has ended by now
        os._exit(0)
    wanted.set()


def get_packages():
    """Windows and Mac Pythons don't come with these. They go in a folder of their own, once."""
    if SYSTEM == "Linux":
        return
    home = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/Library/Caches" if SYSTEM == "macOS" else "~/.cache")
    folder = os.path.join(home, "helldive", f"packages-1-py{sys.version_info[0]}{sys.version_info[1]}-{os.uname().machine if SYSTEM == 'macOS' else sys.maxsize.bit_length() + 1}")
    if not os.path.isdir(folder):
        uv = os.environ.get("UV") or shutil.which("uv")
        if not uv:
            raise RuntimeError("uv is missing. Install it from https://docs.astral.sh/uv and restart Claude")
        fresh = f"{folder}.{os.getpid()}"
        got = subprocess.run([uv, "pip", "install", "--no-config", "--only-binary", ":all:", "--python", sys.executable,
                              "--target", fresh, *PACKAGES], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             creationflags=0x08000000 if SYSTEM == "Windows" else 0)
        if got.returncode:
            shutil.rmtree(fresh, ignore_errors=True)
            raise RuntimeError(f"the Python packages could not be downloaded: {got.stderr.strip()[-400:]}")
        try:
            os.rename(fresh, folder)
        except OSError:  # another Claude session was faster
            shutil.rmtree(fresh, ignore_errors=True)
    sys.path.insert(1, folder)


def use_system_python():
    """On Linux the desktop libraries belong to the system's own Python, so switch to that one."""
    own = "/usr/bin/python3"
    if SYSTEM == "Linux" and "HELLDIVE_SWITCHED" not in os.environ and os.path.exists(own) \
            and os.path.realpath(sys.executable) != os.path.realpath(own):
        os.execve(own, [own, "-B", os.path.join(HERE, "server.py")], {**os.environ, "HELLDIVE_SWITCHED": "1"})


def keep_claude_apart():
    """Move the line to Claude away from the usual places. On Windows, loading numpy or starting a program hangs
    for good while another thread waits on the usual input. And a stray print must never reach Claude."""
    sys.stdin = os.fdopen(os.dup(0), "r", encoding="utf-8")
    sys.stdout = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    nothing = os.open(os.devnull, os.O_RDWR)
    os.dup2(nothing, 0)
    os.dup2(2, 1)
    os.close(nothing)


def main():
    global hands, trouble
    use_system_python()
    keep_claude_apart()
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    wanted.wait()
    if not reader.is_alive():
        return
    try:
        get_packages()
        import desktop

        hands = desktop.Desktop()
    except Exception as problem:
        trouble = f"Helldive can't start here ({type(problem).__name__}: {problem})"
        if SYSTEM == "Linux" and isinstance(problem, (ImportError, ValueError)):
            trouble += (". It needs these packages: python3-gi python3-gi-cairo python3-numpy python3-pil gir1.2-gtk-3.0 "
                        "gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire (Debian and Ubuntu names)")
        loaded.set()
        reader.join()
        return
    loaded.set()
    hands.run()  # the small window needs the main thread


if __name__ == "__main__":
    main()
