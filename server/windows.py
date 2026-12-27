"""Windows: screen, mouse, keyboard, apps, and the small window."""

import ctypes
import json
import os
import queue
import subprocess
import threading
import time
import tkinter
from ctypes import wintypes as w

import numpy as np

import ui
from common import Control, PolledScreen, StepError, best_match, simple

user, gdi, kernel = (ctypes.WinDLL(name, use_last_error=True) for name in ("user32", "gdi32", "kernel32"))
try:  # real pixels everywhere, also with display scaling. Must come before the first window.
    user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    if not user.SetProcessDpiAwarenessContext(-4):
        user.SetProcessDPIAware()
except AttributeError:
    user.SetProcessDPIAware()

MOVE, ABSOLUTE, WHEEL, SIDE_WHEEL = 0x0001, 0x8000, 0x0800, 0x1000
MOUSE = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
EXTENDED, RELEASE, UNICODE = 0x0001, 0x0002, 0x0004
VK = {
    0xFF0D: 0x0D, 0xFF09: 0x09, 0xFF1B: 0x1B, 0xFF08: 0x08, 0xFFFF: 0x2E, 0xFF63: 0x2D, 0x20: 0x20,
    0xFF50: 0x24, 0xFF57: 0x23, 0xFF55: 0x21, 0xFF56: 0x22, 0xFF51: 0x25, 0xFF52: 0x26, 0xFF53: 0x27, 0xFF54: 0x28,
    0xFFE3: 0xA2, 0xFFE1: 0xA0, 0xFFE9: 0xA4, 0xFFEB: 0x5B, 0xFF61: 0x2C, 0xFF67: 0x5D,
    0x1008FF14: 0xB3, 0x1008FF17: 0xB0, 0x1008FF16: 0xB1, 0x1008FF13: 0xAF, 0x1008FF11: 0xAE, 0x1008FF12: 0xAD,
    **{0xFFBE + n: 0x70 + n for n in range(12)},
}
FAR_KEYS = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B, 0x5D, 0x2C, 0xB3, 0xB0, 0xB1, 0xAF, 0xAE, 0xAD}
NO_CONSOLE = 0x08000000


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD),
                ("extra", ctypes.c_size_t)]


class KeyInput(ctypes.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class Input(ctypes.Structure):
    class Either(ctypes.Union):
        _fields_ = [("mouse", MouseInput), ("key", KeyInput)]
    _anonymous_ = ("either",)
    _fields_ = [("type", w.DWORD), ("either", Either)]


class LastInput(ctypes.Structure):
    _fields_ = [("size", w.UINT), ("tick", w.DWORD)]


class Blend(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]


class BitmapInfo(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD), ("bits", w.WORD),
                ("compression", w.DWORD), ("image", w.DWORD), ("xppm", w.LONG), ("yppm", w.LONG), ("used", w.DWORD),
                ("important", w.DWORD), ("colours", w.DWORD * 3)]


FOR_EACH = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
for lib, name, result, args in (
        (user, "SendInput", w.UINT, [w.UINT, ctypes.POINTER(Input), ctypes.c_int]),
        (user, "GetLastInputInfo", w.BOOL, [ctypes.POINTER(LastInput)]), (kernel, "GetTickCount", w.DWORD, []),
        (user, "VkKeyScanW", ctypes.c_short, [w.WCHAR]), (user, "MapVirtualKeyW", w.UINT, [w.UINT, w.UINT]),
        (user, "GetForegroundWindow", w.HWND, []), (user, "SetForegroundWindow", w.BOOL, [w.HWND]),
        (user, "GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
        (user, "GetWindowTextW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
        (user, "EnumWindows", w.BOOL, [FOR_EACH, w.LPARAM]), (user, "IsWindowVisible", w.BOOL, [w.HWND]),
        (user, "IsIconic", w.BOOL, [w.HWND]), (user, "ShowWindow", w.BOOL, [w.HWND, ctypes.c_int]),
        (user, "GetWindow", w.HWND, [w.HWND, w.UINT]), (user, "GetAncestor", w.HWND, [w.HWND, w.UINT]),
        (user, "GetWindowLongPtrW", ctypes.c_ssize_t, [w.HWND, ctypes.c_int]),
        (user, "SetWindowLongPtrW", ctypes.c_ssize_t, [w.HWND, ctypes.c_int, ctypes.c_ssize_t]),
        (user, "SystemParametersInfoW", w.BOOL, [w.UINT, w.UINT, ctypes.c_void_p, w.UINT]),
        (user, "CreateWindowExW", w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]),
        (user, "UpdateLayeredWindow", w.BOOL, [w.HWND, w.HDC, ctypes.POINTER(w.POINT), ctypes.POINTER(w.SIZE), w.HDC,
                                               ctypes.POINTER(w.POINT), w.COLORREF, ctypes.POINTER(Blend), w.DWORD]),
        (gdi, "CreateCompatibleDC", w.HDC, [w.HDC]), (gdi, "SelectObject", w.HGDIOBJ, [w.HDC, w.HGDIOBJ]),
        (gdi, "CreateDIBSection", w.HBITMAP, [w.HDC, ctypes.POINTER(BitmapInfo), w.UINT, ctypes.POINTER(ctypes.c_void_p),
                                              w.HANDLE, w.DWORD]),
        (gdi, "DeleteObject", w.BOOL, [w.HGDIOBJ]), (gdi, "DeleteDC", w.BOOL, [w.HDC]),
        (kernel, "OpenProcess", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]), (kernel, "CloseHandle", w.BOOL, [w.HANDLE]),
        (kernel, "QueryFullProcessImageNameW", w.BOOL, [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)])):
    call = getattr(lib, name)
    call.restype, call.argtypes = result, args


def title_of(window):
    text = ctypes.create_unicode_buffer(300)
    user.GetWindowTextW(window, text, 300)
    return text.value


def program_of(window):
    """The program a window belongs to, like discord."""
    number, size, path = w.DWORD(), w.DWORD(1000), ctypes.create_unicode_buffer(1000)
    user.GetWindowThreadProcessId(window, number)
    process = kernel.OpenProcess(0x1000, False, number.value)
    if not process:
        return ""
    kernel.QueryFullProcessImageNameW(process, 0, path, size)
    kernel.CloseHandle(process)
    return os.path.splitext(os.path.basename(path.value))[0].lower()


class WindowsControl(Control):
    types_anything = True
    programs = (".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi", ".msp", ".lnk", ".scr",
                ".reg", ".hta", ".jar", ".py", ".pyw", ".cpl", ".msc", ".pif", ".appref-ms", ".url", ".sh")

    def __init__(self):
        self.size = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
        self.apps, self.listed = [], threading.Event()
        threading.Thread(target=self.list_apps, daemon=True).start()  # takes a second, so start early

    def list_apps(self):
        try:
            got = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; ConvertTo-Json -Compress @(Get-StartApps | Select-Object Name,AppID)"],
                capture_output=True, stdin=subprocess.DEVNULL, timeout=30, creationflags=NO_CONSOLE).stdout.decode("utf-8", "replace")
            self.apps = [(app["Name"], "", app["AppID"]) for app in json.loads(got or "[]")]
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        self.listed.set()

    def camera(self):
        import mss

        shots = mss.mss()
        main = next((m for m in shots.monitors[1:] if (m["left"], m["top"]) == (0, 0)), shots.monitors[1])

        def take():
            shot = shots.grab(main)
            return np.frombuffer(shot.raw, np.uint8).reshape(shot.height, shot.width, 4).copy()
        return take

    def start(self, on_closed):
        self.size = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
        self.screen = PolledScreen(self.camera)

    def close(self):
        screen, self.screen = self.screen, None
        if screen:
            screen.close()

    # -- hands -------------------------------------------------------------------

    @staticmethod
    def send(*inputs):
        if user.SendInput(len(inputs), (Input * len(inputs))(*inputs), ctypes.sizeof(Input)) != len(inputs):
            raise StepError("Windows blocked the mouse or keyboard. The window in front may be running as administrator.")

    def mouse(self, flags, x=0, y=0, data=0):
        self.send(Input(0, Input.Either(mouse=MouseInput(x, y, data & 0xFFFFFFFF, flags, 0, 0))))

    def move(self, x, y):
        self.mouse(MOVE | ABSOLUTE, *(int((v + 0.5) * 65536 / full) for v, full in zip((int(x), int(y)), self.size)))

    def button(self, name, down):
        if user.GetSystemMetrics(23):  # left-handed: the buttons are swapped
            name = {"left": "right", "right": "left"}.get(name, name)
        self.mouse(MOUSE[name][0 if down else 1])

    def wheel(self, sideways, amount):
        self.mouse(SIDE_WHEEL if sideways else WHEEL, data=120 * amount if sideways else -120 * amount)

    def press(self, vk, down):
        flags = (EXTENDED if vk in FAR_KEYS else 0) | (0 if down else RELEASE)
        self.send(Input(1, Input.Either(key=KeyInput(vk, user.MapVirtualKeyW(vk, 0), flags, 0, 0))))

    def key(self, sym, down):
        if sym in VK:
            self.press(VK[sym], down)
            return
        found = user.VkKeyScanW(chr(sym))
        if found == -1:
            raise StepError(f"This keyboard has no key for {chr(sym)}")
        if found & 0x100 and down:
            self.press(0xA0, True)
        self.press(found & 0xFF, down)
        if found & 0x100 and not down:
            self.press(0xA0, False)

    def text(self, char):
        data = char.encode("utf-16-le")
        units = [int.from_bytes(data[n:n + 2], "little") for n in range(0, len(data), 2)]
        self.send(*(Input(1, Input.Either(key=KeyInput(0, unit, UNICODE | up, 0, 0))) for up in (0, RELEASE) for unit in units))

    def idle(self):
        last = LastInput(ctypes.sizeof(LastInput), 0)
        if not user.GetLastInputInfo(last):
            return None
        return ((kernel.GetTickCount() - last.tick) & 0xFFFFFFFF) / 1000

    # -- apps ----------------------------------------------------------------------

    def front(self):
        window = user.GetForegroundWindow()
        if not window:
            return None
        program = program_of(window)
        return title_of(window) if program == "applicationframehost" else program or None  # store apps share one program

    def windows(self):
        """The windows a user would see in the taskbar, front one first."""
        found = []

        def each(window, _):
            if user.IsWindowVisible(window) and not user.GetWindow(window, 4) and title_of(window) \
                    and not user.GetWindowLongPtrW(window, -20) & 0x80:
                found.append(window)
            return True
        user.EnumWindows(FOR_EACH(each), 0)
        return found

    def find_app(self, name):
        self.listed.wait(20)
        if app := best_match(name, self.apps):
            return app
        for window in self.windows():  # open, but not in the Start menu
            if self.belongs(window, name):
                return name, None
        return None

    @staticmethod
    def belongs(window, name):
        want = simple(name)
        title = simple(title_of(window))
        return want.replace(" ", "") == simple(program_of(window)).replace(" ", "") or title == want or title.endswith(" " + want)

    def bring(self, app, engine):
        window = next((each for each in self.windows() if self.belongs(each, app[0])), None)
        if not window:
            return False
        if user.IsIconic(window):
            user.ShowWindow(window, 9)
        self.mouse(0)  # Windows only lets the program with the newest input change the front window
        user.SetForegroundWindow(window)
        for _ in range(20):
            if user.GetForegroundWindow() == window:
                return True
            time.sleep(0.02)
        return False

    def launch(self, app):
        if not app[1]:
            raise StepError(f'"{app[0]}" is open, but Windows would not bring it to the front.')
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app[1]}"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def open_link(self, target):
        os.startfile(target)


class Pill(ui.Pill):
    BACK, LINE, TEXT, HOT = "#16191E", "#333A44", "#D9DEE5", "#FF7A45"

    def __init__(self, on_stop, root):
        super().__init__(on_stop)
        self.root = root
        root.title("Helldive")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=self.LINE)
        k = self.k = root.winfo_fpixels("1i") / 96
        row = tkinter.Frame(root, bg=self.BACK, padx=int(12 * k), pady=int(10 * k))
        row.pack(padx=1, pady=1)
        self.label = tkinter.Label(row, bg=self.BACK, fg=self.TEXT, font=("Segoe UI", 10), width=28, anchor="w", justify="left",
                                   wraplength=int(230 * k))
        self.label.pack(side="left")
        self.yes = tkinter.Button(row, command=lambda: self.decide(True), bg=self.HOT, fg=self.BACK, activebackground=self.HOT)
        self.no = tkinter.Button(row, command=self.pressed_no, bg="#20252C", fg=self.TEXT, activebackground="#2B313A",
                                 activeforeground=self.TEXT)
        for button in (self.yes, self.no):
            button.configure(font=("Segoe UI", 10, "bold"), relief="flat", bd=0, padx=int(12 * k), pady=int(4 * k), takefocus=0)
        self.no.pack(side="right", padx=(int(8 * k), 0))
        root.update_idletasks()
        window = user.GetAncestor(root.winfo_id(), 2)
        # A tool window that never becomes the active one, so typing keeps going to the app.
        user.SetWindowLongPtrW(window, -20, user.GetWindowLongPtrW(window, -20) | 0x08000000 | 0x80 | 0x8)

    def render(self, words, yes, no):
        self.label.configure(text=words)
        self.no.configure(text=no)
        if yes:
            self.yes.configure(text=yes)
            self.yes.pack(side="right", padx=(int(8 * self.k), 0))
        else:
            self.yes.pack_forget()
        self.root.update_idletasks()
        area = w.RECT()
        user.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)
        gap = int(16 * self.k)
        self.root.geometry(f"+{area.right - self.root.winfo_reqwidth() - gap}+{area.bottom - self.root.winfo_reqheight() - gap}")
        self.root.deiconify()
        self.root.attributes("-topmost", True)

    def hide(self):
        self.root.withdraw()

    def after(self, seconds, action):
        self.root.after(int(seconds * 1000), action)


class Marks(ui.PictureMarks):
    def __init__(self, root):
        super().__init__()
        self.root = root
        # See-through, always on top, never active, and clicks go to what is under it.
        self.window = user.CreateWindowExW(0x80000 | 0x20 | 0x8 | 0x80 | 0x08000000, "Static", "Helldive marks", 0x80000000,
                                           0, 0, 1, 1, None, None, None, None)
        self.dc = self.bitmap = self.shape = None

    def area(self):
        return user.GetSystemMetrics(0), user.GetSystemMetrics(1)

    def present(self, picture):
        self.drop()
        pixels = np.asarray(picture).astype(np.uint16)
        alpha = pixels[:, :, 3:]
        ready = np.concatenate((pixels[:, :, 2::-1] * alpha // 255, alpha), axis=2).astype(np.uint8)
        info = BitmapInfo(40, picture.width, -picture.height, 1, 32)
        bits = ctypes.c_void_p()
        self.dc = gdi.CreateCompatibleDC(None)
        self.bitmap = gdi.CreateDIBSection(self.dc, info, 0, bits, None, 0)
        if not self.bitmap:
            raise ctypes.WinError(ctypes.get_last_error())
        ctypes.memmove(bits, ready.tobytes(), ready.nbytes)
        gdi.SelectObject(self.dc, self.bitmap)
        self.shape = picture.size
        self.opacity(1)
        user.ShowWindow(self.window, 4)

    def opacity(self, part):
        if not user.UpdateLayeredWindow(self.window, None, w.POINT(0, 0), w.SIZE(*self.shape), self.dc, w.POINT(0, 0), 0,
                                        Blend(0, 0, max(0, min(255, int(part * 255))), 1), 2):
            raise ctypes.WinError(ctypes.get_last_error())

    def drop(self):
        if self.dc:
            gdi.DeleteDC(self.dc)
            gdi.DeleteObject(self.bitmap)
            self.dc = self.bitmap = None

    def hide(self):
        user.ShowWindow(self.window, 0)
        self.drop()

    def after(self, seconds, action):
        self.root.after(int(seconds * 1000), action)


class UI:
    def __init__(self, on_stop, on_quit):
        self.root = tkinter.Tk()
        self.root.withdraw()
        self.waiting = queue.SimpleQueue()
        self.pill, self.marks = Pill(on_stop, self.root), Marks(self.root)
        self.root.withdraw()
        self.control = WindowsControl()
        self.pump()

    def pump(self):
        while True:
            try:
                action, args = self.waiting.get_nowait()
            except queue.Empty:
                break
            action(*args)
        self.root.after(25, self.pump)

    def later(self, action, *args):
        """Run something on the main thread, from any thread."""
        self.waiting.put((action, args))

    def run(self):
        self.root.mainloop()

    def end(self):
        self.later(self.root.quit)
