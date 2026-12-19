#!/usr/bin/env python3
"""
Model instance tests for Llamascope 2.0: data must always land on the right model and the
right instance, through restarts, quick reloads and --models-max eviction.

  pip install playwright && playwright install chromium
  python3 tests/instances.py

Starts its own mock router (with --models-max 2) and a static file server on ports 8786-8787.
"""
import asyncio
import json
import time

from playwright.async_api import async_playwright

from harness import EMBED, GEMMA, LLAMA, NEVER_LOADED, QWEN, check, finish, mock_client, open_page, start, stop

MOCK = "http://127.0.0.1:8787"
PAGE = "http://127.0.0.1:8786/llamascope.html"
mock = mock_client(MOCK)
# Highest believable readings for gemma in the mock (2600 tok/s prefill, 4 streams of ~62 tok/s)
MAX_PREFILL, MAX_GEN = 3200, 350   # normal running peaks near 1800 and 175


# rows of one model's history since time t (ms): [t, gen, prefill, busy, tpot], NaN as None
ROWS = """([id, since]) => { const s = S.per[id]?.series; if (!s) return [];
  const out = []; for (let i = 0; i < s.t.length; i++) if (s.t[i] >= since)
    out.push([s.t[i], ...["gen", "prefill", "busy", "tpot"].map(f => Number.isFinite(s.v[f][i]) ? s.v[f][i] : null)]);
  return out; }"""
EVENTS = "(since) => S.events.filter(e => e.t >= since).map(e => e.msg)"


def spikes(rows):
    return [r for r in rows if (r[1] or 0) > MAX_GEN or (r[2] or 0) > MAX_PREFILL or (r[1] or 0) < 0 or (r[2] or 0) < 0]


def gap_after(rows, t):
    """After t the line breaks (a row with nothing in it), and the reading after the break has no rates (gen, prefill and
    time per token all empty): it is the new process's first. A reading of the old process taken between t and the
    restart may come before the break (it used to be taken for the new process's first, which made the check flaky)."""
    after = [r for r in rows if r[0] >= t]
    k = next((i for i, r in enumerate(after) if all(v is None for v in r[1:])), None)
    return k is not None and k + 1 < len(after) and all(after[k + 1][j] is None for j in (1, 2, 4))


async def main():
    start("-m", "http.server", "8786", "--bind", "127.0.0.1")
    start("tools/mock_server.py", "--port", "8787", "--models-max", "2", "--load-seconds", "1")
    time.sleep(1.5)
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch()

            page = lambda url: open_page(browser, url)

            # Rates never span a long silence: two readings 10 minutes apart give no speed
            pg = await page(f"{PAGE}?interval=1000")
            spanned = await pg.evaluate("""() => {
                const p = per("unit-test"), t0 = Date.now() - 600000;
                const m = (k) => ({ prompt_tokens_total: k, tokens_predicted_total: k, n_decode_total: k, prompt_seconds_total: k / 1000,
                  tokens_predicted_seconds_total: k / 50, requests_processing: 1, requests_deferred: 0 });
                derive(p, m(1000), t0, null);
                const r = derive(p, m(400000), t0 + 600000, null);
                return [r.gen, r.prefill, r.tpot].filter(Number.isFinite); }""")
            check("no rate is computed across 10 minutes without a reading", spanned == [], f"got {spanned}")
            # ...but a model that sat idle (polled, just not busy) is not voided: a new prompt after a long idle
            # stretch is timed from its first sight like any other
            first = await pg.evaluate("""() => {
                const p = per("unit-idle"), t = Date.now() - 10000;
                slotRates(p, [{ id: 0, id_task: 5, is_processing: false, n_prompt_tokens_processed: 100, next_token: [{ n_decoded: 50 }] }], t - 300000);
                p.lastIdleT = t - 1000; // idle polls since then
                const sl = proc => [{ id: 0, id_task: 9, is_processing: true, n_prompt_tokens_processed: proc, next_token: [{ n_decoded: 0 }] }];
                const out = [];
                for (let k = 0; k <= 5; k++) { const r = slotRates(p, sl(800 + 768 * k), t + k * 1000); out.push(Number.isFinite(r.prefillRate) ? Math.round(r.prefillRate) : null); }
                return out; }""")
            check("after a long idle stretch, a new prompt is timed from first sight: no speed until 4 batches, then the real one",
                  first[:4] == [None, None, None, None] and first[4] == 768 and first[5] == 768, f"got {first}")
            # Your server's timing: 768-token batches every 1.536 s (500 tok/s), refresh every 1 s.
            seq = await pg.evaluate("""() => {
                const p = per("unit-pf"), t0 = Date.now() - 60000, out = [], start = 0.3, bt = 1.536;
                const done = k => Math.max(0, Math.floor((k - start) / bt)) * 768;      // tokens read by second k
                const slot = (task, proc, dec, busy = true) => [{ id: 0, id_task: task, is_processing: busy, n_prompt_tokens_processed: proc, next_token: [{ n_decoded: dec }] }];
                const met = (pt, ps) => ({ requests_processing: 1, requests_deferred: 0, prompt_tokens_total: pt, prompt_seconds_total: ps, tokens_predicted_total: 0, n_decode_total: 0 });
                const poll = (k, sl, pt, ps) => { const t = t0 + k * 1000; const si = slotRates(p, sl, t); const r = derive(p, met(pt, ps), t, si);
                  return [Number.isFinite(r.prefill) ? Math.round(r.prefill) : null, r.pfUnknown || 0]; };
                poll(0, slot(5, 100, 50), 1000, 2);                                  // generating the previous request
                for (let k = 1; k <= 20; k++) out.push(poll(k, slot(9, done(k), 0), 1000, 2));
                // done after 20 s: llama.cpp adds 10,000 tokens and 20 s → exactly 500 tok/s
                out.push(poll(21, slot(9, 10000, 5), 11000, 22));
                // a short prompt that came and went between two readings: 300 tokens in 0.6 s
                out.push(poll(22, slot(12, 300, 9, false), 11300, 22.6));
                return out; }""")
            vals = [v for v, f in seq[:20]]
            flags = [f for v, f in seq[:20]]
            first_known = next(i for i, v in enumerate(vals) if v is not None)
            known = [v for v in vals if v is not None]
            check("on a server slower than one batch per refresh, no speed until 4 batches (blank, flagged), then within 15% of the real 500",
                  all(f == 1 for f in flags[:first_known]) and first_known >= 4 and known and all(425 <= v <= 575 for v in known), str(seq))
            check("when a prompt finishes, the chart shows the server's own measure (tokens ÷ prompt seconds): exactly 500",
                  seq[20] == [500, 0], str(seq[20]))
            check("a short prompt that came and went between readings shows its measured speed (300 in 0.6 s = 500)",
                  seq[21] == [500, 0], str(seq[21]))
            # the same prompt, kept in history: the blanks at its start are filled in once it is timed, so the line never breaks
            hist = await pg.evaluate("""() => {
                const p = per("unit-fill"), t0 = Date.now() - 60000, start = 0.3, bt = 1.536;
                const done = k => Math.max(0, Math.floor((k - start) / bt)) * 768;
                const slot = (task, proc, dec) => [{ id: 0, id_task: task, is_processing: true, n_prompt_tokens_processed: proc, next_token: [{ n_decoded: dec }] }];
                const met = (pt, ps) => ({ requests_processing: 1, requests_deferred: 0, prompt_tokens_total: pt, prompt_seconds_total: ps, tokens_predicted_total: 0, n_decode_total: 0 });
                const poll = (k, sl, pt, ps) => { const t = t0 + k * 1000; p.series.push(t, derive(p, met(pt, ps), t, slotRates(p, sl, t))); };
                poll(0, slot(5, 100, 50), 1000, 2);
                for (let k = 1; k <= 20; k++) poll(k, slot(9, done(k), 0), 1000, 2);
                poll(21, slot(9, 10000, 5), 11000, 22);                              // done: the server's own figure, 500
                const v = p.series.v;
                return v.prefill.slice(1).map((x, i) => [Number.isFinite(x) ? Math.round(x) : null, v.pfUnknown[i + 1] || 0]); }""")
            filled = [v for v, f in hist if f == 3]
            check("a prompt's line never breaks: blanks at its start are filled (flagged) and end on the server's own figure (500)",
                  all(v is not None for v, f in hist) and len(filled) >= 4 and set(filled) == {500} and hist[-1] == [500, 0], str(hist))
            tiny = await pg.evaluate("""() => {
                const p = per("unit-tiny"), t0 = Date.now() - 5000;
                const met = (pt, ps) => ({ requests_processing: 0, requests_deferred: 0, prompt_tokens_total: pt, prompt_seconds_total: ps, tokens_predicted_total: 0, n_decode_total: 0 });
                derive(p, met(5e6, 123456), t0, null);
                const r = derive(p, met(5e6 + 150, 123457), t0 + 1000, null); // seconds printed to 1 s at this size
                return [Number.isFinite(r.prefill) ? r.prefill : null, r.pfUnknown]; }""")
            check("a prompt too short to time from the rounded counter shows no speed (flagged), not a wrong one",
                  tiny == [None, 2], str(tiny))
            kept = await pg.evaluate("""() => { const s = per("unit-trim").series, now = Date.now();
                for (let i = 0; i < 30; i++) s.push(now - (30 - i) * 3600000, { gen: 1 });   // hourly, from 30 h to 1 h ago
                s.trim(now); const old = s.t.filter(t => t < now - 24 * 3600000).length;
                const back = s.push(s.t[s.t.length - 1] - 5, { gen: 2 });                    // an older reply arriving late
                return [old, back]; }""")
            check("history older than 24 h is dropped even without new readings, and late replies can't go back in time", kept == [0, False], str(kept))
            fresh = await pg.evaluate("""() => {
                const p = per("unit-fresh"), t = Date.now() - 5000;
                const met = (pt, ptc, dec, busyAvg) => ({ requests_processing: 1, requests_deferred: 0, prompt_tokens_total: pt, prompt_tokens_cached_total: ptc,
                  tokens_predicted_total: 0, n_decode_total: dec, ...(busyAvg === undefined ? {} : { n_busy_slots_per_decode: busyAvg }) });
                derive(p, met(0, 0, 100), t, null); derive(p, met(900, 100, 200), t + 1000, null);
                const before = p.cacheTotals && p.cacheTotals.processed;
                resetInstance(p);                                                        // a new process
                const q = per("unit-nobusy");                                            // a build that doesn't send n_busy_slots_per_decode
                derive(q, met(0, 0, 100), t, null); derive(q, met(0, 0, 200), t + 1000, null);
                return [before, p.cacheTotals, Number.isFinite(q.batch) ? q.batch : null]; }""")
            check("a new process starts with no cache-reuse totals; no batch size is made up when the server doesn't report it",
                  fresh == [900, None, None], str(fresh))
            await pg.close()

            mock("/_mock/traffic", {"model": GEMMA, "rate": 2.0})
            pg = await page(f"{PAGE}?server={MOCK}&model={GEMMA}&interval=1000")
            await pg.wait_for_timeout(9000)

            # A quick reload between two polls: no status change, a new port, counters already past the old ones
            t = await pg.evaluate("Date.now()")
            mock("/_mock/restart", {"model": GEMMA, "counters": "higher"})
            await pg.wait_for_timeout(4000)
            rows = await pg.evaluate(ROWS, [GEMMA, t])
            ev = await pg.evaluate(EVENTS, t)
            check("restart with a new port is noticed and named", any("gemma-3-4b-it" in e and "restart" in e for e in ev), str(ev))
            check("restart with a new port adds no spike", not spikes(rows), str(spikes(rows)[:3]))
            check("restart with a new port leaves a gap in the rates", gap_after(rows, t), str(rows[:3]))

            # A restart on the same port with counters from zero: caught by counters going backwards
            await pg.wait_for_timeout(3000)
            t = await pg.evaluate("Date.now()")
            await pg.evaluate("S.per[S.selected].__oldSlots = S.per[S.selected].slotsPrev")
            mock("/_mock/restart", {"model": GEMMA, "counters": "reset", "same_port": True})
            await pg.wait_for_timeout(4000)
            rows = await pg.evaluate(ROWS, [GEMMA, t])
            ev = await pg.evaluate(EVENTS, t)
            check("restart on the same port is noticed and named", any("gemma-3-4b-it" in e and "restart" in e for e in ev), str(ev))
            check("restart on the same port adds no spike or negative value", not spikes(rows), str(spikes(rows)[:3]))
            check("restart on the same port leaves a gap in the rates", gap_after(rows, t), str(rows[:3]))
            await pg.close()

            # --models-max 2: loading a third model evicts the least recently used one (gemma here)
            mock("/models/unload", {"model": EMBED})
            mock("/_mock/traffic", {"model": GEMMA, "rate": 0.0})
            mock("/_mock/traffic", {"model": QWEN, "rate": 5.0})
            await asyncio.sleep(1.5)
            pg = await page(f"{PAGE}?server={MOCK}&interval=1000")
            await pg.wait_for_timeout(4000)
            first = await pg.evaluate("S.selected")
            t_evict = await pg.evaluate("Date.now()")
            mock("/models/load", {"model": LLAMA})
            await pg.wait_for_timeout(4000)
            state = mock("/_mock/state")
            sel = await pg.evaluate("S.selected")
            late = [r for r in await pg.evaluate(ROWS, [GEMMA, t_evict + 2000]) if any(v is not None for v in r[1:])]
            check("eviction: the mock evicted gemma", state[GEMMA]["status"] == "unloaded" and state[QWEN]["status"] == "loaded",
                  f"{state[GEMMA]['status']} {state[QWEN]['status']}")
            check("eviction: the view moves from the evicted model to a loaded one", first == GEMMA and sel in (QWEN, LLAMA), f"{first} -> {sel}")
            check("eviction: the evicted model gets no readings after it is gone", not late, str(late[:3]))

            # gemma comes back (evicting llama); its readings start fresh from the reload, before anyone clicks it
            mock("/_mock/traffic", {"model": LLAMA, "rate": 0.0})
            mock("/_mock/traffic", {"model": QWEN, "rate": 5.0})
            await asyncio.sleep(1)
            t_back = await pg.evaluate("Date.now()")
            mock("/models/load", {"model": GEMMA})
            mock("/_mock/traffic", {"model": GEMMA, "rate": 2.0})
            await pg.wait_for_timeout(2500)
            await pg.evaluate(f"selectModel({json.dumps(GEMMA)})")
            await pg.wait_for_timeout(5000)
            rows = await pg.evaluate(ROWS, [GEMMA, t_back])
            check("eviction: a model that comes back starts fresh, with no spike", rows and not spikes(rows) and gap_after(rows, t_back),
                  f"first rows {rows[:3]}, spikes {spikes(rows)[:3]}")
            check("no page errors", not pg.errors, str(pg.errors[:2]))
            await pg.close()

            state = mock("/_mock/state")
            started = [m for m in NEVER_LOADED if state[m]["instance"]]
            check("polling never loads a model", not started, str(started))
            await browser.close()
    finally:
        stop()
    finish()


if __name__ == "__main__":
    asyncio.run(main())
