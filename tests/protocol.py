"""Starts the server the way Claude Code does and talks to it, without touching the screen."""
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
config = json.load(open(os.path.join(HERE, "..", ".claude-plugin", "plugin.json")))["mcpServers"]["screen"]
root = os.path.abspath(os.path.join(HERE, ".."))
begun = time.time()
p = subprocess.Popen([config["command"], *(a.replace("${CLAUDE_PLUGIN_ROOT}", root) for a in config["args"])],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)

threading.Timer(100, p.kill).start()  # a hang must not cost minutes


def ask(number, method, **params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}) + "\n")
    answer = json.loads(p.stdout.readline())
    print(f"{time.time() - begun:5.1f}s", method, json.dumps(answer)[:260], flush=True)
    return answer["result"]


ask(1, "initialize", protocolVersion="2025-06-18")
assert len(ask(2, "tools/list")["tools"]) == 3
got = ask(3, "tools/call", name="stop", arguments={})  # loads everything, but does not touch the screen
assert not got["isError"] and got["content"][0]["text"] == "Nothing was running."
p.stdin.close()
print("ended with", p.wait(10), "ALL GOOD", flush=True)
os._exit(0)
