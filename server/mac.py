"""Mac: screen, mouse, keyboard, apps, and the small window."""

import glob
import io
import os
import signal
import subprocess
import time

import AppKit
import Foundation
import numpy as np
import Quartz
from PyObjCTools import AppHelper

import ui
from common import Control, PolledScreen, StepError, best_match

SHIFT, CONTROL, OPTION, COMMAND = 0x20000, 0x40000, 0x80000, 0x100000
MODIFIERS = {0xFFE1: (56, SHIFT), 0xFFE3: (59, CONTROL), 0xFFE9: (58, OPTION), 0xFFEB: (55, COMMAND)}
CODES = {
    0xFF0D: 36, 0xFF09: 48, 0xFF1B: 53, 0xFF08: 51, 0xFFFF: 117, 0x20: 49, 0xFF50: 115, 0xFF57: 119, 0xFF55: 116, 0xFF56: 121,
    0xFF51: 123, 0xFF52: 126, 0xFF53: 124, 0xFF54: 125,
    **dict(zip((0xFFBE + n for n in range(12)), (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111))),
}
MEDIA = {0x1008FF14: 16, 0x1008FF17: 17, 0x1008FF16: 18, 0x1008FF13: 0, 0x1008FF11: 1, 0x1008FF12: 7}
# Key positions of a US keyboard, with and without shift.
PLAIN = dict(zip("asdfghjklzxcvbnmqwertyuiop1234567890-=[]\\;',./`",
                 (0, 1, 2, 3, 5, 4, 38, 40, 37, 6, 7, 8, 9, 11, 45, 46, 12, 13, 14, 15, 17, 16, 32, 34, 31, 35,
                  18, 19, 20, 21, 23, 22, 26, 28, 25, 29, 27, 24, 33, 30, 42, 41, 39, 43, 47, 44, 50)))
SHIFTED = dict(zip("!@#$%^&*()_+{}|:\"<>?~", "1234567890-=[]\\;',./`"))
DOWN = {"left": Quartz.kCGEventLeftMouseDown, "right": Quartz.kCGEventRightMouseDown, "middle": Quartz.kCGEventOtherMouseDown}
UP = {"left": Quartz.kCGEventLeftMouseUp, "right": Quartz.kCGEventRightMouseUp, "middle": Quartz.kCGEventOtherMouseUp}
DRAG = {"left": Quartz.kCGEventLeftMouseDragged, "right": Quartz.kCGEventRightMouseDragged, "middle": Quartz.kCGEventOtherMouseDragged}
NUMBER = {"left": 0, "right": 1, "middle": 2}


class MacControl(Control):
    types_anything = True
    programs = (".app", ".command", ".sh", ".tool", ".pkg", ".mpkg", ".workflow", ".terminal", ".scpt", ".applescript", ".jar", ".py",
                ".dmg", ".inetloc", ".webloc", ".fileloc")

    def __init__(self):
        self.held = None
        self.flags = 0
        self.clicked = (0.0, (0, 0), 0)  # when, where and how many times in a row
        self.measure()

    def measure(self):
        size = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size
        self.size = int(size.width), int(size.height)

    def start(self, on_closed):
        missing = []
        if not Quartz.CGPreflightScreenCaptureAccess():
            Quartz.CGRequestScreenCaptureAccess()
            missing.append("Screen Recording")
        if not Quartz.CGPreflightPostEventAccess():
            Quartz.CGRequestPostEventAccess()
            missing.append("Accessibility")
        if missing:
            raise StepError(f"The Mac needs the user's permission first: System Settings, Privacy & Security, {' and '.join(missing)}. "
                            "They must switch on the app Claude runs in (Claude or the terminal), then quit and reopen that app.")
        self.measure()
        self.screen = PolledScreen(self.camera)

    @staticmethod
    def camera():
        import mss

        shots = mss.mss()

        def take():
            shot = shots.grab(shots.monitors[1])  # the main screen comes first
            return np.frombuffer(shot.raw, np.uint8).reshape(shot.height, shot.width, 4).copy()
        return take

    def close(self):
        screen, self.screen = self.screen, None
        if screen:
            screen.close()

    # -- hands -------------------------------------------------------------------

    @staticmethod
    def here():
        return Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))

    def post(self, event, flags=None):
        Quartz.CGEventSetFlags(event, self.flags if flags is None else flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def move(self, x, y):
        kind = DRAG[self.held] if self.held else Quartz.kCGEventMouseMoved
        self.post(Quartz.CGEventCreateMouseEvent(None, kind, (x, y), NUMBER[self.held or "left"]))
        self.at = (x, y)

    at = None

    def button(self, name, down):
        spot = self.at or tuple(self.here())
        if down:
            when, where, count = self.clicked
            near = abs(where[0] - spot[0]) < 4 and abs(where[1] - spot[1]) < 4
            self.clicked = time.monotonic(), spot, count + 1 if near and time.monotonic() - when < 0.35 else 1
        event = Quartz.CGEventCreateMouseEvent(None, (DOWN if down else UP)[name], spot, NUMBER[name])
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, self.clicked[2])
        self.held = name if down else None
        self.post(event)

    def wheel(self, sideways, amount):
        lines = (0, -3 * amount) if sideways else (-3 * amount, 0)
        self.post(Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, *lines))

    def key(self, sym, down):
        if sym in MODIFIERS:
            code, flag = MODIFIERS[sym]
            self.flags = self.flags | flag if down else self.flags & ~flag
            self.post(Quartz.CGEventCreateKeyboardEvent(None, code, down))
            return
        if sym in MEDIA:
            event = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                14, (0, 0), 0xA00 if down else 0xB00, 0, 0, None, 8, MEDIA[sym] << 16 | (0xA if down else 0xB) << 8, -1)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event.CGEvent())
            return
        flags, code = self.flags, CODES.get(sym)
        if code is None and sym < 0x7F:
            char = chr(sym)
            if char in SHIFTED or char.isupper():
                flags |= SHIFT
            code = PLAIN.get(SHIFTED.get(char, char.lower()))
        if code is None:
            raise StepError("The Mac has no such key.")
        self.post(Quartz.CGEventCreateKeyboardEvent(None, code, down), flags)

    def text(self, char):
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(char.encode("utf-16-le")) // 2, char)
            self.post(event, 0)

    def idle(self):
        return Quartz.CGEventSourceSecondsSinceLastEventType(Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGAnyInputEventType)

    # -- apps ----------------------------------------------------------------------

    def front(self):
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return app and (app.bundleIdentifier() or app.localizedName()) or None

    def find_app(self, name):
        apps = [path for folder in ("/Applications", "/Applications/*", "/System/Applications", "/System/Applications/Utilities",
                                    "~/Applications", "/System/Library/CoreServices", "/System/Volumes/Preboot/Cryptexes/App/System/Applications")
                for path in glob.glob(os.path.expanduser(folder) + "/*.app")]
        found = best_match(name, [(os.path.basename(path)[:-4], "", path) for path in apps])
        if found:
            return found
        for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():  # open, but installed somewhere else
            if app.activationPolicy() == 0 and (app.localizedName() or "").lower() == name.strip().lower() and app.bundleURL():
                return app.localizedName(), app.bundleURL().path()
        return None

    def bring(self, app, engine):
        for each in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
            if each.bundleURL() and os.path.realpath(each.bundleURL().path()) == os.path.realpath(app[1]):
                self.launch(app)  # open also raises an app that is already running
                return True
        return False

    def launch(self, app):
        subprocess.Popen(["/usr/bin/open", "-a", app[1]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def open_link(self, target):
        subprocess.Popen(["/usr/bin/open", target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def colour(text, alpha=1.0):
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*(int(text[n:n + 2], 16) / 255 for n in (0, 2, 4)), alpha)


class HelldiveButton(AppKit.NSButton):
    def acceptsFirstMouse_(self, _event):
        return True  # one click is enough, although another app is active


class HelldiveClicks(Foundation.NSObject):
    def yes_(self, _sender):
        self.pill.decide(True)

    def no_(self, _sender):
        self.pill.pressed_no()


def floating(window):
    window.setLevel_(AppKit.NSStatusWindowLevel)
    window.setOpaque_(False)
    window.setBackgroundColor_(AppKit.NSColor.clearColor())
    window.setCollectionBehavior_(1 << 0 | 1 << 4 | 1 << 8)  # on every desktop, also next to full screen apps
    window.setReleasedWhenClosed_(False)


class Pill(ui.Pill):
    WIDE, HIGH = 330, 54

    def __init__(self, on_stop):
        super().__init__(on_stop)
        self.window = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (self.WIDE, self.HIGH)), 1 << 7, AppKit.NSBackingStoreBuffered, False)  # never takes the keyboard
        floating(self.window)
        self.window.setHidesOnDeactivate_(False)
        view = self.window.contentView()
        view.setWantsLayer_(True)
        view.layer().setBackgroundColor_(colour("16191E").CGColor())
        view.layer().setCornerRadius_(16)
        self.label = AppKit.NSTextField.wrappingLabelWithString_("")
        self.label.setTextColor_(colour("D9DEE5"))
        self.label.setFont_(AppKit.NSFont.systemFontOfSize_(13))
        self.label.setMaximumNumberOfLines_(2)
        self.label.setSelectable_(False)
        view.addSubview_(self.label)
        self.clicks = HelldiveClicks.alloc().init()
        self.clicks.pill = self
        self.yes, self.no = (HelldiveButton.buttonWithTitle_target_action_(name, self.clicks, action)
                             for name, action in (("Allow", "yes:"), ("Stop", "no:")))
        for button in (self.yes, self.no):
            button.setAppearance_(AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
            view.addSubview_(button)
        self.yes.setBezelColor_(colour("FF7A45"))

    def render(self, words, yes, no):
        self.label.setStringValue_(words)
        self.yes.setHidden_(not yes)
        self.yes.setTitle_(yes or "Allow")
        self.no.setTitle_(no)
        right = self.WIDE - 10
        for button in (self.no, self.yes):
            if not button.isHidden():
                button.sizeToFit()
                size = button.frame().size
                right -= size.width
                button.setFrameOrigin_((right, (self.HIGH - size.height) / 2))
                right -= 4
        tall = min(36, self.label.sizeThatFits_((right - 20, 36)).height)
        self.label.setFrame_(((14, (self.HIGH - tall) / 2), (right - 20, tall)))
        area = AppKit.NSScreen.screens()[0].visibleFrame()
        self.window.setFrameOrigin_((area.origin.x + area.size.width - self.WIDE - 16, area.origin.y + 16))
        self.window.orderFrontRegardless()

    def hide(self):
        self.window.orderOut_(None)

    def after(self, seconds, action):
        AppHelper.callLater(seconds, action)


class Marks(ui.PictureMarks):
    def __init__(self):
        super().__init__()
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (10, 10)), 0, AppKit.NSBackingStoreBuffered, False)
        floating(self.window)
        self.window.setIgnoresMouseEvents_(True)
        self.view = AppKit.NSImageView.alloc().init()
        self.view.setImageScaling_(AppKit.NSImageScaleAxesIndependently)
        self.window.setContentView_(self.view)

    def area(self):
        frame, scale = AppKit.NSScreen.screens()[0].frame(), AppKit.NSScreen.screens()[0].backingScaleFactor()
        return int(frame.size.width * scale), int(frame.size.height * scale)

    def present(self, picture):
        frame, out = AppKit.NSScreen.screens()[0].frame(), io.BytesIO()
        picture.save(out, "PNG", compress_level=1)
        image = AppKit.NSImage.alloc().initWithData_(Foundation.NSData.dataWithBytes_length_(out.getvalue(), out.tell()))
        image.setSize_(frame.size)
        self.window.setFrame_display_(frame, False)
        self.view.setImage_(image)
        self.window.setAlphaValue_(1)
        self.window.orderFrontRegardless()

    def opacity(self, part):
        self.window.setAlphaValue_(max(0.0, min(1.0, part)))

    def hide(self):
        self.window.orderOut_(None)

    def after(self, seconds, action):
        AppHelper.callLater(seconds, action)


class UI:
    def __init__(self, on_stop, on_quit):
        self.app = AppKit.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)  # no Dock icon
        self.pill, self.marks = Pill(on_stop), Marks()
        self.control = MacControl()
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(number, lambda *_: on_quit())

    @staticmethod
    def later(action, *args):
        """Run something on the main thread, from any thread."""
        AppHelper.callAfter(action, *args)

    def run(self):
        def beat():  # lets Python notice signals now and then
            AppHelper.callLater(1.0, beat)
        beat()
        self.app.run()

    def end(self):
        def stop():
            self.app.stop_(None)
            # stop only counts after one more event
            self.app.postEvent_atStart_(AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                15, (0, 0), 0, 0, 0, None, 0, 0, 0), True)
        self.later(stop)
