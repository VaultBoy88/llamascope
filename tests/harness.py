"""Shared by the test suites: the mock's models, helper processes, checks and the summary line."""
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The mock's models (tools/mock_server.py) and how it starts them
GEMMA = "ggml-org/gemma-3-4b-it-GGUF:Q4_K_M"                 # loaded
QWEN = "unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF:Q4_K_XL"    # loaded, with speculative decoding (draft-mtp)
LLAMA = "bartowski/Llama-3.3-70B-Instruct-GGUF:IQ3_M"        # not loaded
EMBED = "ggml-org/embeddinggemma-300M-GGUF:Q8_0"             # asleep
NEVER_LOADED = ["local/broken-merge-q5", "lmstudio-community/DeepSeek-R1-Distill-Qwen-32B-GGUF:Q4_K_M"]

procs, results = [], []


def start(*args):
    """Run a Python script or module from the project root, quietly, until stop()."""
    procs.append(subprocess.Popen([sys.executable, *args], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))


def stop():
    for pr in reversed(procs):
        pr.terminate()


def check(name, ok, detail=""):
    ok = bool(ok)  # a falsy result that isn't a bool (None, []) is a failure, and must not break the total
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def finish():
    """Print the total and exit with it."""
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


def mock_client(base):
    """call(path) GETs, call(path, body) POSTs JSON to a mock server; both return its JSON reply."""
    def call(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    return call


async def open_page(browser, url):
    """A new page at url that keeps its script errors in .errors."""
    pg = await browser.new_page(viewport={"width": 1600, "height": 1100})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.goto(url)
    return pg
