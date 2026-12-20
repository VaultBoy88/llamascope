#!/usr/bin/env python3
"""
Mock llama.cpp router server for developing and demoing Llamascope.

It imitates the endpoints the dashboard reads, with the same response shapes as
llama-server in router mode (checked against ggml-org/llama.cpp main, Dec 2026):

  GET  /health                       -> {"status": "ok"}
  GET  /models                       -> {"object": "list", "data": [...]}   (router list)
  GET  /props                        -> router props (role = "router")
  GET  /props?model=X                -> model instance props
  GET  /metrics?model=X              -> Prometheus text, llamacpp:* metrics
  GET  /slots?model=X                -> per-slot JSON
  POST /models/load   {"model": X}
  POST /models/unload {"model": X}

Like the real router, every load starts a new instance on a new port (shown as --port in
status.args), --models-max evicts the least recently used model, an unloading model stays
"loaded" until its process exits, and requests to a loading model get the child's 503.

Synthetic traffic is generated for every loaded model so charts move.
Standard library only.

  python3 tools/mock_server.py --port 8080
  python3 tools/mock_server.py --port 8080 --api-key secret --no-metrics
  python3 tools/mock_server.py --port 8080 --models-max 2 --load-seconds 1

Test controls (not part of llama.cpp):
  GET  /_mock/state                               -> status, port, instance and counters per model
  POST /_mock/restart {"model": X, "counters": "reset"|"higher", "same_port": false}
       replace the instance at once, without any status change in between
       (what a poll sees when a quick reload happens between two polls)
  POST /_mock/traffic {"model": X, "rate": 0.5}   -> request arrivals per second
  GET  /_mock/requests                            -> per-model request counts by endpoint (POST resets)
  GET  /_mock/metrics_times                       -> per-model times of every /metrics request
  POST /_mock/stall {"model": X, "seconds": 6, "for": 10}  -> X answers that late, for that long
  POST /_mock/spec {"model": X, "spec": "draft-mtp", "hidden": true}  -> speculative decoding for X;
       hidden: not in its launch arguments (only slots and counters show it)
"""

import argparse
import json
import math
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LOCK = threading.Lock()
LONG_PROMPT_EVERY = 0   # seconds; set by --long-prompt-every
MODELS_MAX = 0          # --models-max; 0 = no limit
N_DRAFT = 4             # draft length for models with speculative decoding
UBATCH = 768            # prompts are read in batches of this many tokens (--ubatch-size), as llama.cpp does
POS_SLOTS = 16          # llama.cpp sizes the per-position counter by the largest possible draft, not the one in use
LOAD_SECONDS = 4.0      # --load-seconds
STOP_SECONDS = 0.5      # time an unloading instance takes to exit
_used_ports = set()
REQUESTS = {}           # model -> {"/metrics": n, "/slots": n, "/props": n}: every per-model request, answered or not
METRICS_TIMES = {}      # model -> [unix time of each /metrics request in the last 10 minutes], for timing tests
WEIGHTS_GIB = {"embedding": 0.33, "gemma": 2.5, "Qwen3": 17.1, "70B": 31.0}  # first match wins ("embeddinggemma" is not gemma 3)
STALLS = {}             # model -> (seconds, until): its per-model requests answer that late, until that time


def free_port():
    # like common_http_get_free_port(): the OS picks any free port
    while True:
        p = random.randint(40000, 60000)
        if p not in _used_ports:
            _used_ports.add(p)
            return p


class Model:
    def __init__(self, mid, status, n_slots=4, n_ctx=8192, ctx_train=32768,
                 prefill_tps=1800.0, decode_tps=48.0, load_rate=0.6, spec="none"):
        self.id = mid
        self.spec = spec                # speculative.types the instance runs ("none", "draft-mtp", ...)
        self.spec_hidden = False        # True: leave --spec-type out of the launch arguments (set on the router's own command line)
        self.status = status            # loaded | unloaded | loading | sleeping
        self.failed = False
        self.n_slots = n_slots
        self.n_ctx = n_ctx
        self.ctx_train = ctx_train
        self.prefill_tps = prefill_tps
        self.decode_tps = decode_tps
        self.load_rate = load_rate      # mean request arrivals per second
        self.loading_until = 0.0
        self.stopping_until = 0.0       # > 0 while the instance is exiting
        self.instance = 0               # how many times this model was started
        self.port = None
        self.last_used = 0.0
        self.next_long = 0.0            # when the next --long-prompt-every prompt is due
        if status in ("loaded", "sleeping"):
            self.new_instance()
        self.reset_counters()

    def new_instance(self, same_port=False):
        if not (same_port and self.port):
            self.port = free_port()
        self.instance += 1
        self.last_used = time.time()

    def reset_counters(self):
        self.c = dict(prompt_tokens=0, prompt_cached=0, prompt_us=0, pred_tokens=0, pred_us=0,
                      n_decode=0, busy_acc=0, n_tokens_max=0, draft=0, accepted=0, verif=0, pos=[0] * POS_SLOTS)
        self.slots = [dict(id=i, task=None, prev=None) for i in range(self.n_slots)]
        self.queue = []
        self.next_task = 1
        self.bucket = dict(p_tok=0, p_us=0, g_tok=0, g_us=0)
        self.q_tok = 0      # prompt tokens computed but not yet added to the counter
        self.q_us = 0

    def flush_prompt(self):
        # llama.cpp: metrics_flush_prompt(), called only when a batch has output or all slots are idle
        if self.q_tok:
            self.c["prompt_tokens"] += self.q_tok
            self.c["prompt_us"] += self.q_us
            self.bucket["p_tok"] += self.q_tok
            self.bucket["p_us"] += self.q_us
            self.q_tok = self.q_us = 0

    @property
    def running(self):
        return self.status in ("loaded", "sleeping")


MODELS = [
    Model("ggml-org/gemma-3-4b-it-GGUF:Q4_K_M", "loaded", n_slots=4, n_ctx=16384,
          prefill_tps=2600, decode_tps=62, load_rate=0.45),
    Model("unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF:Q4_K_XL", "loaded", n_slots=2, n_ctx=32768,
          ctx_train=262144, prefill_tps=1100, decode_tps=38, load_rate=0.16, spec="draft-mtp"),
    Model("bartowski/Llama-3.3-70B-Instruct-GGUF:IQ3_M", "unloaded", n_slots=1, n_ctx=8192,
          ctx_train=131072, prefill_tps=420, decode_tps=11, load_rate=0.08),
    Model("ggml-org/embeddinggemma-300M-GGUF:Q8_0", "sleeping", n_slots=8, n_ctx=2048,
          ctx_train=2048, prefill_tps=9000, decode_tps=0, load_rate=0.0),
    Model("local/broken-merge-q5", "unloaded", n_slots=1),
    Model("lmstudio-community/DeepSeek-R1-Distill-Qwen-32B-GGUF:Q4_K_M", "unloaded", n_slots=1, n_ctx=16384,
          ctx_train=131072, prefill_tps=700, decode_tps=18, load_rate=0.1),
]
MODELS[4].failed = True
BY_ID = {m.id: m for m in MODELS}


def simulate_forever():
    dt = 0.1
    t_phase = 0.0
    while True:
        time.sleep(dt)
        t_phase += dt
        with LOCK:
            now = time.time()
            for m in MODELS:
                if m.stopping_until and now >= m.stopping_until:
                    m.status, m.stopping_until = "unloaded", 0.0
                if m.status == "loading" and now >= m.loading_until:
                    m.status = "loaded"
                    m.reset_counters()
                if m.status != "loaded" or m.stopping_until:
                    continue
                # arrivals: slow sine-wave load so charts have shape, plus bursts
                rate = m.load_rate * (0.55 + 0.45 * math.sin(t_phase / 40.0 + hash(m.id) % 7))
                if random.random() < 0.002:
                    rate *= 8  # burst
                long_due = LONG_PROMPT_EVERY and m is MODELS[1] and now >= m.next_long
                if long_due or random.random() < rate * dt:
                    m.last_used = now
                    n_prompt = int(random.lognormvariate(6.3, 1.0)) + 16
                    n_prompt = min(n_prompt, m.n_ctx // 2)
                    cached = int(n_prompt * random.choice([0, 0, 0.3, 0.7, 0.92]))
                    if long_due:  # one long document, no cache: a prefill that spans many polls
                        m.next_long = now + LONG_PROMPT_EVERY
                        n_prompt, cached = int(m.n_ctx * 0.85), 0
                    m.queue.append(dict(id=m.next_task, n_prompt=n_prompt, cached=cached,
                                        max_out=int(random.lognormvariate(5.2, 0.8)) + 8,
                                        processed=0, gen=0, t_gen_us=0, spec=m.spec != "none"))
                    m.next_task += 3  # ids are shared with internal tasks in llama.cpp
                # admit
                for s in m.slots:
                    if s["task"] is None and m.queue:
                        s["task"] = m.queue.pop(0)
                        m.c["prompt_cached"] += s["task"]["cached"]
                busy = [s for s in m.slots if s["task"] is not None]
                if not busy:
                    m.flush_prompt()
                    continue
                prefilling = [s for s in busy if s["task"]["processed"] + s["task"]["cached"] < s["task"]["n_prompt"]]
                # prefill shares compute
                has_output = False
                decoding = [s for s in busy if s not in prefilling]
                if prefilling:
                    budget = m.prefill_tps * dt * random.uniform(0.85, 1.1)
                    per = budget / len(prefilling)
                    for s in prefilling:
                        t = s["task"]
                        need = t["n_prompt"] - t["cached"] - t["processed"]
                        # whole batches only: a poll sees one batch or two, never the average in between
                        t["pf_buf"] = t.get("pf_buf", 0.0) + per
                        n = 0
                        while need - n > 0 and t["pf_buf"] >= min(UBATCH, need - n):
                            chunk = min(UBATCH, need - n)
                            t["pf_buf"] -= chunk
                            n += chunk
                        t["processed"] += n
                        m.q_tok += n
                        if t["processed"] + t["cached"] >= t["n_prompt"]:
                            has_output = True  # last prompt batch asks for logits
                    m.q_us += int(dt * 1e6)
                if has_output or decoding:
                    m.flush_prompt()
                # decode, slower with concurrency and when prefill interferes
                slow = 1.0 + 0.18 * (len(busy) - 1) + (0.5 if prefilling else 0)
                steps_max = 1  # decode calls this tick: one per verification step (or token), shared by every busy slot
                for s in decoding:
                    t = s["task"]
                    speed = m.decode_tps / slow * random.uniform(0.9, 1.08)
                    t["acc"] = t.get("acc", 0.0) + speed * dt
                    n = int(t["acc"])
                    t["acc"] -= n
                    t["t_gen_us"] += int(dt * 1e6)
                    if t["spec"] and n:
                        # verification steps: draft up to N_DRAFT tokens, accept a prefix (each next one less likely);
                        # each step yields the target's own token + the accepted drafts. Counted per request, added at the end.
                        made, steps = 0, 0
                        while made < n:
                            acc = 0
                            if random.random() < 0.05:
                                # an n-gram match (as with --spec-type draft-mtp,ngram-mod): a long draft, mostly accepted
                                nd = POS_SLOTS
                                while acc < nd and random.random() < 0.9:
                                    acc += 1
                            else:
                                nd = N_DRAFT
                                while acc < nd and random.random() < (0.82 - 0.12 * acc):
                                    acc += 1
                            t["sd_draft"] = t.get("sd_draft", 0) + nd
                            t["sd_acc"] = t.get("sd_acc", 0) + acc
                            t["sd_steps"] = t.get("sd_steps", 0) + 1
                            pos = t.setdefault("sd_pos", [0] * POS_SLOTS)
                            for k in range(acc):
                                pos[k] += 1
                            made += 1 + acc
                            steps += 1
                        t["acc"] -= made - n  # tokens beyond this tick's budget come out of the next one
                        n = made
                    else:
                        steps = n
                    t["gen"] += n
                    steps_max = max(steps_max, steps)
                    used = t["n_prompt"] + t["gen"]
                    m.c["n_tokens_max"] = max(m.c["n_tokens_max"], used)
                    if t["gen"] >= t["max_out"] or used >= m.n_ctx:
                        m.c["pred_tokens"] += t["gen"]
                        m.c["pred_us"] += t["t_gen_us"]
                        # like llama.cpp's metrics_on_prediction(): speculative counts arrive when the request ends
                        m.c["draft"] += t.get("sd_draft", 0)
                        m.c["accepted"] += t.get("sd_acc", 0)
                        m.c["verif"] += t.get("sd_steps", 0)
                        for k, v in enumerate(t.get("sd_pos", [])):
                            m.c["pos"][k] += v
                        m.bucket["g_tok"] += t["gen"]
                        m.bucket["g_us"] += t["t_gen_us"]
                        s["prev"] = t
                        s["task"] = None
                # like llama.cpp's metrics_post_decode(): one count per decode call, plus each busy slot per call
                m.c["n_decode"] += steps_max
                m.c["busy_acc"] += steps_max * len(busy)


def prom(m):
    c = m.c
    b = m.bucket
    lines = []

    def add(name, typ, val, help_):
        lines.append(f"# HELP llamacpp:{name} {help_}")
        lines.append(f"# TYPE llamacpp:{name} {typ}")
        lines.append(f"llamacpp:{name} {val}")

    add("prompt_tokens_total", "counter", c["prompt_tokens"], "Number of prompt tokens processed, excluding cached tokens")
    add("prompt_tokens_cached_total", "counter", c["prompt_cached"], "Number of prompt tokens reused from the cache")
    add("prompt_seconds_total", "counter", c["prompt_us"] / 1e6, "Total time spent processing prompts")
    add("tokens_predicted_total", "counter", c["pred_tokens"], "Number of generation tokens processed")
    add("tokens_predicted_seconds_total", "counter", c["pred_us"] / 1e6, "Total time spent generating tokens")
    add("n_decode_total", "counter", c["n_decode"], "Total number of llama_decode() calls")
    add("n_tokens_max", "counter", c["n_tokens_max"], "Largest observed sequence length (prompt + generation)")
    add("spec_decode_num_draft_tokens_total", "counter", c["draft"], "Speculative: Total draft tokens generated")
    add("spec_decode_num_accepted_tokens_total", "counter", c["accepted"], "Speculative: Total draft tokens accepted by the target model")
    add("spec_decode_num_drafts_total", "counter", c["verif"], "Speculative: Total speculative decoding verification steps")
    add("prompt_tokens_seconds", "gauge", (b["p_tok"] / (b["p_us"] / 1e6)) if b["p_us"] else 0, "Average prompt throughput in tokens/s")
    add("predicted_tokens_seconds", "gauge", (b["g_tok"] / (b["g_us"] / 1e6)) if b["g_us"] else 0, "Average generation throughput in tokens/s")
    add("requests_processing", "gauge", sum(1 for s in m.slots if s["task"]), "Number of requests processing")
    add("requests_deferred", "gauge", len(m.queue), "Number of requests deferred")
    add("n_busy_slots_per_decode", "gauge", c["busy_acc"] / max(c["n_decode"], 1), "Average number of busy slots per llama_decode() call")
    if m.spec != "none" and c["verif"]:
        lines.append("# HELP llamacpp:spec_decode_num_accepted_tokens_per_pos_total Accepted tokens per draft position")
        lines.append("# TYPE llamacpp:spec_decode_num_accepted_tokens_per_pos_total counter")
        for k, v in enumerate(c["pos"]):
            lines.append(f'llamacpp:spec_decode_num_accepted_tokens_per_pos_total{{position="{k}"}} {v}')
    m.bucket = dict(p_tok=0, p_us=0, g_tok=0, g_us=0)  # reset on scrape, like llama-server
    return "\n".join(lines) + "\n"


def slot_json(m, s):
    t = s["task"] or s["prev"]
    res = dict(id=s["id"], n_ctx=m.n_ctx, speculative=m.spec != "none", is_processing=s["task"] is not None)
    if t:
        res.update({
            "id_task": t["id"],
            "n_prompt_tokens": t["cached"] + t["processed"] + t["gen"],
            "n_prompt_tokens_processed": t["processed"],
            "n_prompt_tokens_cache": t["cached"],
            "params": {"n_predict": t["max_out"], "temperature": 0.7, "top_k": 40, "top_p": 0.95, "min_p": 0.05, "speculative.types": m.spec},
            "next_token": [{"has_next_token": s["task"] is not None, "has_new_line": False,
                            "n_remain": max(t["max_out"] - t["gen"], 0), "n_decoded": t["gen"]}],
        })
    return res


def model_entry(m):
    status = {"value": m.status, "args": ["llama-server", "--host", "127.0.0.1", "--port", str(m.port or 0), "--alias", m.id,
                                          "--ctx-size", str(m.n_ctx * m.n_slots), "--parallel", str(m.n_slots), "--metrics"]
                                 + (["--spec-type", m.spec] if m.spec != "none" and not m.spec_hidden else [])}
    if m.failed:
        status.update(failed=True, exit_code=1)
    gib = 1024 ** 3
    weights = next((v for k, v in WEIGHTS_GIB.items() if k in m.id), 4.0)
    entry = {
        "id": m.id, "aliases": [], "tags": [], "object": "model", "owned_by": "llamacpp",
        "created": int(time.time()), "status": status,
        "architecture": {"input_modalities": ["text", "image"] if "/gemma-3-" in m.id else ["text"],
                         "output_modalities": ["embeddings"] if "embedding" in m.id else ["text"]},
        # like llama.cpp: context_length is the slot context (per request), in every load state; the trained context
        # is only in the running child's meta below
        "source": "cache", "can_remove": True, "context_length": m.n_ctx,
        "memory": {
            "status": "measured",
            "min": None, "max": None,
            "effective": None if not m.running else {
                "n_ctx": m.n_ctx,
                "devices": [
                    {"kind": "device", "name": "CUDA0", "total": int(24 * gib), "free": int(24 * gib * 0.31),
                     "model": int(weights * gib * 0.92), "context": int(m.n_ctx * m.n_slots * 0.00011 * gib),
                     "compute": int(0.3 * gib)},
                    {"kind": "host", "name": "Host", "model": int(weights * gib * 0.08), "context": 0,
                     "compute": int(0.016 * gib)},
                ],
            },
        },
    }
    if m.running:
        entry["meta"] = {"n_params": int(weights * 1.9e9), "size": int(weights * gib), "n_ctx": m.n_ctx, "n_ctx_train": m.ctx_train}
    return entry


class Handler(BaseHTTPRequestHandler):
    server_version = "llama-server-mock/0.2"
    api_key = None
    metrics_enabled = True
    slots_enabled = True

    def log_message(self, *a):
        pass

    def cors(self):
        origin = self.headers.get("Origin")
        self.send_header("Access-Control-Allow-Origin", origin or "*")
        self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def err(self, code, msg, typ="invalid_request_error"):
        self.send(code, {"error": {"code": code, "message": msg, "type": typ}})

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def authorized(self, path):
        if not self.api_key or path in ("/health", "/v1/health"):
            return True
        auth = self.headers.get("Authorization", "")
        if auth == f"Bearer {self.api_key}" or self.headers.get("X-Api-Key") == self.api_key:
            return True
        self.err(401, "Invalid API Key", "authentication_error")
        return False

    def resolve(self, q, path):
        name = (q.get("model") or [""])[0]
        counts = REQUESTS.setdefault(name, {})
        counts[path] = counts.get(path, 0) + 1
        if path == "/metrics":
            now = time.time()
            times = METRICS_TIMES.setdefault(name, [])
            times.append(now)
            if times[0] < now - 900:  # keep the last 10 minutes, trimmed now and then (a dev server can run for days)
                times[:] = [x for x in times if x >= now - 600]
        autoload = (q.get("autoload") or ["true"])[0] in ("true", "1")
        if not name:
            self.err(400, "model name is missing from the request")
            return None
        m = BY_ID.get(name)
        if not m:
            self.err(400, f"model '{name}' not found")
            return None
        if m.status == "loading":
            # the router proxies to the child, which answers 503 until the model is ready
            self.err(503, "Loading model", "unavailable_error")
            return None
        if not m.running:
            if not autoload:
                self.err(400, "model is not loaded")
                return None
            start_load(m)
            self.err(503, "Loading model", "unavailable_error")
            return None
        return m

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self.authorized(u.path):
            return
        stall = STALLS.get((q.get("model") or [""])[0])
        if stall and time.time() < stall[1] and u.path in ("/metrics", "/slots", "/props"):
            time.sleep(stall[0])  # a hung instance, outside the lock so other models still answer
        with LOCK:
            if u.path in ("/health", "/v1/health"):
                return self.send(200, {"status": "ok"})
            if u.path == "/_mock/state":
                return self.send(200, {m.id: dict(status=m.status, port=m.port, instance=m.instance,
                                                  stopping=bool(m.stopping_until), counters=m.c) for m in MODELS})
            if u.path == "/_mock/requests":
                return self.send(200, REQUESTS)
            if u.path == "/_mock/metrics_times":
                return self.send(200, METRICS_TIMES)
            if u.path in ("/models", "/v1/models"):
                return self.send(200, {"object": "list", "data": [model_entry(m) for m in MODELS]})
            if u.path == "/props":
                if not q.get("model"):
                    return self.send(200, {
                        "role": "router", "max_instances": MODELS_MAX or 4, "models_autoload": True,
                        "model_alias": "llama-server", "model_path": "none",
                        "default_generation_settings": {"params": {}, "n_ctx": 0},
                        "build_info": "b9999-mock", "cors_proxy_enabled": False,
                    })
                m = self.resolve(q, u.path)
                if not m:
                    return
                return self.send(200, {
                    "default_generation_settings": {"n_ctx": m.n_ctx, "params": {"temperature": 0.8, "speculative.types": "none"}},  # llama-server: always "none" here
                    "total_slots": m.n_slots, "model_alias": m.id,
                    "model_path": f"/models/{m.id.split('/')[-1].replace(':', '-')}.gguf",
                    "modalities": {"vision": "/gemma-3-" in m.id, "video": False, "audio": False},
                    "endpoint_slots": self.slots_enabled, "endpoint_props": False,
                    "endpoint_metrics": self.metrics_enabled,
                    "build_info": "b9999-mock", "is_sleeping": m.status == "sleeping",
                })
            if u.path == "/metrics":
                m = self.resolve(q, u.path)
                if not m:
                    return
                if not self.metrics_enabled:
                    return self.err(501, "This server does not support metrics endpoint. Start it with `--metrics`",
                                    "not_supported_error")
                return self.send(200, prom(m), "text/plain; version=0.0.4")
            if u.path == "/slots":
                m = self.resolve(q, u.path)
                if not m:
                    return
                if not self.slots_enabled:
                    return self.err(501, "This server does not support slots endpoint. Start it with `--slots`",
                                    "not_supported_error")
                if m.status == "sleeping":
                    m.status = "loaded"   # like llama-server: /slots wakes a sleeping instance
                return self.send(200, [slot_json(m, s) for s in m.slots])
        self.err(404, "File Not Found", "not_found_error")

    def do_POST(self):
        u = urlparse(self.path)
        if not self.authorized(u.path):
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self.err(400, "request body must be a JSON object")
        with LOCK:
            m = BY_ID.get(body.get("model", ""))
            if u.path == "/models/load":
                if not m:
                    return self.err(404, "model is not found", "not_found_error")
                if m.running:
                    return self.err(400, "model is already running")
                start_load(m)
                return self.send(200, {"success": True})
            if u.path == "/models/unload":
                if not m:
                    return self.err(400, "model is not found")
                if not m.running or m.stopping_until:
                    return self.err(400, "model is not running")
                stop(m)
                return self.send(200, {"success": True})
            if u.path == "/_mock/restart":
                if not m or not m.running:
                    return self.err(400, "model is not running")
                old = dict(m.c)
                m.new_instance(same_port=bool(body.get("same_port")))
                m.reset_counters()
                if body.get("counters") == "higher":
                    # a young old instance: the new one is already past it by the next poll
                    m.c = {k: ([x * 2 + 50 for x in v] if isinstance(v, list) else v * 2 + 50) for k, v in old.items()}
                return self.send(200, {"success": True, "port": m.port, "instance": m.instance})
            if u.path == "/_mock/requests":
                REQUESTS.clear()
                return self.send(200, {"success": True})
            if u.path == "/_mock/spec":
                if not m:
                    return self.err(400, "model is not found")
                m.spec, m.spec_hidden = body.get("spec", "draft-mtp"), bool(body.get("hidden"))
                return self.send(200, {"success": True})
            if u.path == "/_mock/stall":
                STALLS[body.get("model", "")] = (float(body.get("seconds", 5)), time.time() + float(body.get("for", 10)))
                return self.send(200, {"success": True})
            if u.path == "/_mock/traffic":
                if not m:
                    return self.err(400, "model is not found")
                m.load_rate = float(body.get("rate", 0))
                return self.send(200, {"success": True})
        self.err(404, "File Not Found", "not_found_error")


def stop(m):
    # the router asks the child to exit; it keeps its status until the process is gone.
    # In-flight requests end without being counted.
    m.stopping_until = time.time() + STOP_SECONDS
    for sl in m.slots:
        sl["task"] = None
    m.queue = []


def start_load(m):
    if m.failed:
        return
    if MODELS_MAX:
        running = [x for x in MODELS if x.running and not x.stopping_until and x is not m]
        if len(running) >= MODELS_MAX:
            victim = min((x for x in running if x.status != "loading"), key=lambda x: x.last_used, default=None)
            if victim:
                stop(victim)
    m.status = "loading"
    m.new_instance()
    m.loading_until = time.time() + LOAD_SECONDS


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--no-metrics", action="store_true", help="answer /metrics with 501, like a server started without --metrics")
    ap.add_argument("--no-slots", action="store_true", help="answer /slots with 501, like a server started with --no-slots")
    ap.add_argument("--long-prompt-every", type=float, default=0, metavar="SEC",
                    help="send the second model a ~28k-token uncached prompt every SEC seconds")
    ap.add_argument("--quiet", action="store_true", help="no random traffic (combine with --long-prompt-every)")
    ap.add_argument("--models-max", type=int, default=0, help="most models running at once; loading another evicts the least recently used")
    ap.add_argument("--load-seconds", type=float, default=4.0, help="time a model takes to load")
    ap.add_argument("--prefill-tps", type=float, default=0, metavar="TOK_S",
                    help="read prompts at this speed on every model (e.g. 480: slower than one 768-token batch per second)")
    a = ap.parse_args()
    global LONG_PROMPT_EVERY, MODELS_MAX, LOAD_SECONDS
    LONG_PROMPT_EVERY = a.long_prompt_every
    MODELS_MAX = a.models_max
    LOAD_SECONDS = a.load_seconds
    if a.prefill_tps > 0:
        for m in MODELS:
            m.prefill_tps = a.prefill_tps
    if a.quiet:
        for m in MODELS:
            m.load_rate = 0.0
    Handler.api_key = a.api_key
    Handler.metrics_enabled = not a.no_metrics
    Handler.slots_enabled = not a.no_slots
    threading.Thread(target=simulate_forever, daemon=True).start()
    print(f"mock llama.cpp router on http://{a.host}:{a.port}")
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
