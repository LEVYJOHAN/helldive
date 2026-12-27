"""A window for the self-test to act on. It writes down everything that happens to it."""
import json
import sys
import time
import tkinter

log = open(sys.argv[1], "a", buffering=1, encoding="utf-8")


def note(*what):
    log.write(json.dumps([time.time(), *what]) + "\n")


root = tkinter.Tk()
root.title("Helldive Target")
root.geometry("760x420+60+80")
entry = tkinter.Entry(root, font=("Arial", 16))
entry.pack(fill="x")
words = tkinter.StringVar()
entry.configure(textvariable=words)
words.trace_add("write", lambda *_: note("text", words.get()))
canvas = tkinter.Canvas(root, bg="white", highlightthickness=0)
canvas.pack(fill="both", expand=True)
line = []


def press(e):
    line[:] = [(e.x, e.y)]


def move(e):
    line.append((e.x, e.y))
    canvas.create_line(*line[-2], *line[-1], width=3)


def release(e):
    note("stroke", len(line), line[0], (e.x, e.y))


canvas.bind("<Button-1>", press)
canvas.bind("<B1-Motion>", move)
canvas.bind("<ButtonRelease-1>", release)
canvas.bind("<Double-Button-1>", lambda e: note("double"))
canvas.bind("<MouseWheel>", lambda e: note("wheel", "down" if e.delta < 0 else "up"))
canvas.bind("<Button-4>", lambda e: note("wheel", "up"))
canvas.bind("<Button-5>", lambda e: note("wheel", "down"))


def ready():
    root.lift()
    root.focus_force()
    entry.focus_force()
    note("ready", [entry.winfo_rootx(), entry.winfo_rooty(), entry.winfo_width(), entry.winfo_height()],
         [canvas.winfo_rootx(), canvas.winfo_rooty(), canvas.winfo_width(), canvas.winfo_height()])


root.after(800, ready)
root.after(120000, root.destroy)
root.mainloop()
