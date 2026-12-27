"""What the small window and the marks do, whichever toolkit draws them. Runs on the main thread."""

import time

from PIL import Image

import paint


class Pill:
    """Shows what is happening. It never takes the keyboard, so typing goes to the app being controlled.

    A toolkit fills in render(words, yes, no), hide() and after(seconds, action). yes is None or a button's name.
    """

    def __init__(self, on_stop):
        self.on_stop = on_stop
        self.answer = None
        self.hiding = 0
        self.words = ""

    def show(self, words):
        self.hiding += 1
        self.words = words
        if not self.answer:
            self.render(words, None, "Stop")

    def hide_soon(self, words):
        self.show(words)
        turn = self.hiding

        def hide():
            if self.hiding == turn and not self.answer:  # nothing new has started
                self.hide()
        self.after(1.5, hide)

    def ask(self, answer, label):
        self.answer = answer
        self.hiding += 1
        words, yes = {"pay": (f"Pay? {label}", "Allow"), "share": (label, "Allow")}.get(
            answer["kind"], (f"In 2s: {label}", "Now"))
        self.render(words, yes, "Cancel")

    def asked(self):
        self.answer = None
        self.render(self.words, None, "Stop")

    def decide(self, yes):
        if answer := self.answer:
            answer["yes"] = yes
            answer["decided"].set()

    def pressed_no(self):
        if self.answer:
            self.decide(False)
        else:
            self.on_stop()


class PictureMarks:
    """Marks for toolkits that can show a see-through picture over the screen.

    A toolkit fills in area() (width and height in pixels), present(picture), opacity(part), hide() and after().
    """

    FADE = 0.5

    def __init__(self):
        self.marks, self.turn = [], 0
        self.painted, self.trouble = False, ""

    def show(self, marks, seconds, picture_width):
        self.turn += 1
        self.marks, self.painted, self.trouble = marks, False, ""
        turn, (width, height) = self.turn, self.area()
        canvas, scale = Image.new("RGBA", (width, height)), width / picture_width
        ends = time.monotonic() + (len(marks) - 1) * paint.BY + 0.4 + seconds

        def add(number):
            if turn != self.turn:
                return
            try:  # one bad mark must not hide the others
                paint.paint(canvas, marks[number], scale)
            except Exception as problem:
                self.trouble = f"the {marks[number].get('shape', 'circle')} mark could not be drawn ({type(problem).__name__}: {problem})"
            try:
                self.present(canvas)
                self.painted = True
            except Exception as problem:
                self.trouble = f"the marks can't be shown ({type(problem).__name__}: {problem})"
            if number + 1 < len(marks):
                self.after(paint.BY, lambda: add(number + 1))
            else:
                self.after(max(0.0, ends - self.FADE - time.monotonic()), fade)

        def fade():
            if turn != self.turn:
                return
            left = (ends - time.monotonic()) / self.FADE
            if left <= 0:
                self.clear()
            else:
                self.opacity(left)
                self.after(0.04, fade)

        add(0)

    def clear(self):
        self.turn += 1
        self.marks = []
        self.hide()
