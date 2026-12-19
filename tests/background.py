#!/usr/bin/env python3
"""
Background-tab test for Llamascope 2.0: a dashboard in a background tab keeps collecting
every loaded model at the refresh interval, in spite of Chrome's timer throttling.

Runs plain Chromium (no automation, which would keep the page "visible") with Chrome's
background throttling as shipped, except that the 5-minute grace period before intensive
throttling (timers at most once a minute) is cut to 10 seconds. The dashboard opens as the
first tab; a second tab then opens in front of it for 75 seconds. The mock server records
when each /metrics request arrives, so the timing is measured where it matters.

  pip install playwright websockets && playwright install chromium
  xvfb-run -a python3 tests/background.py      # or plain python3 on a desktop

Starts its own mock router and static file server on ports 8788-8789, Chromium on 9333.
"""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request

import websockets
from playwright.sync_api import sync_playwright

from harness import GEMMA, QWEN, check, finish, procs, start, stop

MOCK = "http://127.0.0.1:8789"
PAGE = "http://127.0.0.1:8788/llamascope.html"
DEVTOOLS = "http://127.0.0.1:9333"
HIDDEN_S = 75


def get(url, method="GET"):
    with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=5) as r:
        body = r.read()
    try:
        return json.loads(body)
    except ValueError:
        return body.decode()  # some DevTools endpoints answer in plain text


async def evaluate(ws_url, expr):
    async with websockets.connect(ws_url, max_size=None) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": expr, "returnByValue": True}}))
        while True:
            msg = json.loads(await ws.recv())
            if msg.get("id") == 1:
                return msg["result"]["result"].get("value")


def timing(times, a, b):
    ts = sorted(t for t in times if a <= t < b)
    gaps = [y - x for x, y in zip(ts, ts[1:])]
    return len(ts), max(gaps, default=b - a)


async def main(chrome):
    start("-m", "http.server", "8788", "--bind", "127.0.0.1")
    start("tools/mock_server.py", "--port", "8789")
    time.sleep(1.5)
    profile = tempfile.mkdtemp(prefix="llamascope-bg-")
    procs.append(subprocess.Popen([chrome, f"--user-data-dir={profile}", "--remote-debugging-port=9333", "--no-first-run",
                                   *(["--no-sandbox"] if os.geteuid() == 0 else []),
                                   "--no-default-browser-check", "--disable-background-networking", "--disable-sync",
                                   "--disable-component-update", "--window-size=1400,900",
                                   "--enable-features=IntensiveWakeUpThrottling:grace_period_seconds/10",
                                   f"{PAGE}?server={MOCK}&model={GEMMA}&interval=1000"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    try:
        pages = []
        for _ in range(50):
            try:
                pages = [t for t in get(f"{DEVTOOLS}/json") if t["type"] == "page" and "llamascope" in t["url"]]
                if pages:
                    break
            except OSError:
                pass
            time.sleep(0.2)
        ws = pages[0]["webSocketDebuggerUrl"]
        await asyncio.sleep(4)
        before = await evaluate(ws, "document.visibilityState")
        get(f"{DEVTOOLS}/json/new?about:blank", method="PUT")  # opens in front: the dashboard becomes a background tab
        await asyncio.sleep(1)
        hidden = await evaluate(ws, "document.visibilityState")
        await asyncio.sleep(HIDDEN_S)
        t1 = time.time()
        times = get(f"{MOCK}/_mock/metrics_times")
        errors = await evaluate(ws, "S.events.filter(e => e.msg.includes('poll failed')).map(e => e.msg)")
        dirty = await evaluate(ws, "S.dirty")
        get(f"{DEVTOOLS}/json/activate/{pages[0]['id']}")  # back to the front: the page draws what it collected
        await asyncio.sleep(1.5)
        shown = await evaluate(ws, "[document.visibilityState, S.dirty]")
        # judge the last 60 s in the background: well past the 10 s grace period
        g = timing(times.get(GEMMA, []), t1 - 60, t1)
        q = timing(times.get(QWEN, []), t1 - 60, t1)
        print(f"  {before} -> {hidden}; last 60 s in the background: gemma read {g[0]} times (longest gap {g[1]:.1f} s), "
              f"qwen read {q[0]} times (longest gap {q[1]:.1f} s)")
        check("the dashboard really was a background tab", before == "visible" and hidden == "hidden", f"{before} {hidden}")
        check("a background tab keeps reading the model on screen every refresh", g[0] >= 50 and g[1] < 3.5, f"{g[0]} reads, gap {g[1]:.1f} s")
        check("a background tab keeps reading other loaded models every refresh", q[0] >= 50 and q[1] < 3.5, f"{q[0]} reads, gap {q[1]:.1f} s")
        check("no failed polls", not errors, str(errors[:2]))
        check("a background tab skips drawing, and draws again when shown", dirty is True and shown[0] == "visible" and shown[1] is False,
              f"hidden dirty {dirty}, shown {shown}")
    finally:
        stop()
        time.sleep(0.5)
        shutil.rmtree(profile, ignore_errors=True)
    finish()


if __name__ == "__main__":
    with sync_playwright() as pw:
        exe = pw.chromium.executable_path
    asyncio.run(main(exe))
