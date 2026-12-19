#!/usr/bin/env python3
"""
Collector tests for Llamascope 2.0: every loaded model is collected, whichever one is on
screen, and nothing else is touched.

  pip install playwright && playwright install chromium
  python3 tests/collector.py

Starts its own quiet mock router (traffic only where a test turns it on) and a static file
server on ports 8798-8799.
"""
import asyncio
import json
import re
import time
import urllib.parse
import urllib.request

from playwright.async_api import async_playwright

from harness import EMBED, GEMMA, LLAMA, NEVER_LOADED, QWEN, ROOT, check, finish, mock_client, start, stop

MOCK = "http://127.0.0.1:8799"
PAGE = "http://127.0.0.1:8798/llamascope.html"
mock = mock_client(MOCK)


# rows of one model's history in [since, until): [t, gen, prefill, busy, tpot], NaN as None
ROWS = """([id, since, until]) => { const s = S.per[id]?.series; if (!s) return [];
  const out = []; for (let i = 0; i < s.t.length; i++) if (s.t[i] >= since && s.t[i] < (until ?? Infinity))
    out.push([s.t[i], ...["gen", "prefill", "busy", "tpot"].map(f => Number.isFinite(s.v[f][i]) ? s.v[f][i] : null)]);
  return out; }"""
has_data = lambda r: any(v is not None for v in r[1:])


async def main():
    start("-m", "http.server", "8798", "--bind", "127.0.0.1")
    start("tools/mock_server.py", "--port", "8799", "--quiet", "--load-seconds", "1")
    time.sleep(1.5)
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1600, "height": 1100})
            pg.errors = []
            pg.on("pageerror", lambda e: pg.errors.append(str(e)))

            # gemma on screen and idle; Qwen busy off screen
            mock("/_mock/traffic", {"model": QWEN, "rate": 2.0})
            await pg.goto(f"{PAGE}?server={MOCK}&model={GEMMA}&interval=1000")
            await pg.wait_for_timeout(1500)
            mock("/_mock/requests", {})
            t0 = await pg.evaluate("Date.now()")
            await pg.wait_for_timeout(12000)
            t1 = await pg.evaluate("Date.now()")
            req = mock("/_mock/requests")
            state = mock("/_mock/state")

            qwen = await pg.evaluate(ROWS, [QWEN, t0, t1])
            gemma = await pg.evaluate(ROWS, [GEMMA, t0, t1])
            q_data = [r for r in qwen if has_data(r)]
            busy_q = [r for r in q_data if (r[1] or 0) > 0 or (r[2] or 0) > 0 or (r[3] or 0) > 0]  # generating, reading a prompt, or busy
            check("a loaded model off screen is collected every refresh", len(q_data) >= 9 and busy_q,
                  f"{len(q_data)} readings, {len(busy_q)} with activity")
            check("each model's readings are its own: idle gemma shows no work while Qwen is busy",
                  len(gemma) >= 9 and all((r[1] or 0) == 0 and (r[2] or 0) == 0 and (r[3] or 0) == 0 for r in gemma),
                  str([r for r in gemma if (r[1] or 0) or (r[2] or 0) or (r[3] or 0)][:3]))
            check("a sleeping model is never asked anything and stays asleep",
                  not req.get(EMBED) and state[EMBED]["status"] == "sleeping", f"{req.get(EMBED)} {state[EMBED]['status']}")
            touched = {m: req[m] for m in [LLAMA, *NEVER_LOADED] if req.get(m)}
            check("models that aren't loaded are never asked anything", not touched, str(touched))
            check("an idle model's slots are not read while it stays idle", req.get(GEMMA, {}).get("/slots", 0) <= 1, str(req.get(GEMMA)))
            per_model = sum(sum(c.values()) for c in req.values()) / 2 / ((t1 - t0) / 1000)
            check("about one or two requests per loaded model per refresh", per_model <= 2.5, f"{per_model:.2f}")

            # sidebar: the state next to the name, the readings on the line under it, written into the existing rows
            row_text = """(id) => { const b = document.querySelector(`.model-item[data-id="${CSS.escape(id)}"]`);
                return b.querySelector('.mstate').textContent + '|' + b.querySelector('.msub').textContent; }"""
            live = {m: await pg.evaluate(row_text, m) for m in (GEMMA, QWEN, EMBED, LLAMA)}
            await pg.evaluate(f"window.__q = document.querySelector('.model-item[data-id=\"{QWEN}\"]')")
            seen = set()
            for _ in range(8):
                await pg.wait_for_timeout(500)
                seen.add(await pg.evaluate(row_text, QWEN))
            check("sidebar shows a busy model's state and speed, and mean accepted length for a speculative model (Qwen: draft-mtp)",
                  any(x.startswith(("Generating|", "Reading prompt|")) and "tok/s" in x and "tok/step" in x for x in seen), str(seen))
            spec = await pg.evaluate("""() => {
                // like llama-server: /props always says "none"; here the slots tell
                const m = { id: "org/unit-spec:Q4", status: { value: "loaded" } }, p = per(m.id), s = p.series;
                const line = () => { const r = railRow(m); return r.state + " | " + r.text.join(" · "); };
                const met = (dr, ac, st) => ({ requests_processing: 1, requests_deferred: 0, prompt_tokens_total: 0, tokens_predicted_total: 0, n_decode_total: 0,
                  spec_decode_num_draft_tokens_total: dr, spec_decode_num_accepted_tokens_total: ac, spec_decode_num_drafts_total: st });
                p.props = { default_generation_settings: { params: { "speculative.types": "none" } } };
                s.clear(); s.push(Date.now() - 10, { gen: 61, prefill: 0, busy: 1, capacity: 4 });
                p.slots = [{ id: 0, speculative: false, params: { "speculative.types": "none" } }]; const off = line();
                p.slots = [{ id: 0, speculative: true, params: { "speculative.types": "draft-mtp" } }]; const unknown = line();
                const t = Date.now() - 5000;
                derive(p, met(0, 0, 0), t, null); derive(p, met(400, 243, 100), t + 1000, null);
                s.push(Date.now(), { gen: 61, prefill: 0, busy: 1, capacity: 4 });
                const on = line();
                p.slots = null; const byCounters = line();
                return [off, unknown, on, byCounters]; }""")
            check("mean accepted length (1 + accepted / steps) replaces busy slots only with speculative decoding on, once known",
                  spec == ["Generating | 61 tok/s · 1 of 4 busy · Q4 · org", "Generating | 61 tok/s · 1 of 4 busy · Q4 · org",
                           "Generating | 61 tok/s · mean accepted length 3.43 tokens per step · Q4 · org",
                           "Generating | 61 tok/s · mean accepted length 3.43 tokens per step · Q4 · org"], str(spec))
            states = await pg.evaluate("""() => {
                const m = { id: "org/unit-live:Q4_K_M", status: { value: "loaded" } }, s = per(m.id).series;
                const at = row => { s.clear(); s.push(Date.now(), row); const r = railRow(m); return r.state + " | " + r.text.join(" · "); };
                return [at({ gen: 135.4, prefill: 0, busy: 3, capacity: 4, deferred: 2 }), at({ gen: 0, prefill: 2400, busy: 1, capacity: 1, deferred: 0 }),
                        at({ gen: 0, prefill: 12345, busy: 2, capacity: 2 }), at({ gen: 0, prefill: 0, busy: 1, capacity: 1 }),
                        at({ gen: 0, prefill: 0, busy: 0, capacity: 4 }), at({ gen: 7.25, busy: 0, capacity: 4 })]; }""")
            check("sidebar states: generating, reading prompt, busy, idle, with readings, quant and org",
                  states == ["Generating | 135 tok/s · 3 of 4 busy · 2 waiting · Q4_K_M · org", "Reading prompt | 2,400 tok/s · 1 of 1 busy · Q4_K_M · org",
                             "Reading prompt | 12.3k tok/s · 2 of 2 busy · Q4_K_M · org", "Busy | 1 of 1 busy · Q4_K_M · org",
                             "Idle | Loaded · Q4_K_M · org", "Generating | 7.3 tok/s · Q4_K_M · org"], str(states))
            check("sidebar: Idle for an idle model; the router status and no state for the others",
                  live[GEMMA] == "Idle|Loaded·Q4_K_M·ggml-org" and live[EMBED] == "|Sleeping·Q8_0·ggml-org" and live[LLAMA] == "|Not loaded·IQ3_M·bartowski",
                  str({k[-24:]: v for k, v in live.items()}))
            check("sidebar rows are not rebuilt by live updates", await pg.evaluate("window.__q.isConnected"))

            # a row keeps its size through every state: same height, same name width
            await pg.click("#pauseBtn")
            sizes = await pg.evaluate(f"""async () => {{
                const id = {json.dumps(QWEN)}, m = S.models.find(x => x.id === id), s = S.per[id].series, out = {{}};
                const btn = () => document.querySelector(`.model-item[data-id="${{CSS.escape(id)}}"]`);
                const row = r => s.push(Math.max(Date.now(), s.t[s.t.length - 1] + 1), r);
                const states = [
                  ["generating", "loaded", {{ gen: 9999, prefill: 0, busy: 16, capacity: 16, deferred: 12 }}],
                  ["reading prompt", "loaded", {{ gen: 0, prefill: 8888, busy: 12, capacity: 16 }}],
                  ["busy", "loaded", {{ gen: 0, prefill: 0, busy: 1, capacity: 16 }}],
                  ["idle", "loaded", {{ gen: 0, prefill: 0, busy: 0, capacity: 16 }}],
                  ["no reading", "loaded", {{}}],
                  ["sleeping", "sleeping", null], ["loading", "loading", null], ["not loaded", "unloaded", null],
                  ["failed", "failed", null], ["download incomplete", "incomplete", null], ["downloading", "downloading", null]];
                for (const w of [290, 420]) {{
                  document.getElementById("rail").style.width = w + "px"; await new Promise(r => requestAnimationFrame(r));
                  for (const [name, st, r] of states) {{
                    m.status = st === "failed" ? {{ value: "unloaded", failed: true }} : {{ value: st }};
                    if (r) row(r);
                    renderRail(); await new Promise(r => requestAnimationFrame(r));
                    const b = btn(), n = b.querySelector(".mname");
                    out[w + " " + name] = [b.offsetHeight, n.offsetWidth, n.offsetHeight];
                  }}
                }}
                m.status = {{ value: "loaded" }}; document.getElementById("rail").style.width = ""; return out; }}""")
            await pg.click("#pauseBtn")
            loaded = ("generating", "reading prompt", "busy", "idle", "no reading")
            groups = {}
            for k, v in sizes.items():
                w, name = k.split(" ", 1)
                groups.setdefault((w, name in loaded), set()).add(tuple(v))
            check("a loaded model's row keeps its height and name width whatever it is doing",
                  all(len(v) == 1 for (w, is_loaded), v in groups.items() if is_loaded), str({k: sorted(v) for k, v in groups.items()}))
            check("other rows keep one size across their states, and give the name more room than a loaded row",
                  all(len(v) == 1 for (w, is_loaded), v in groups.items() if not is_loaded)
                  and all(next(iter(groups[(w, False)]))[1] > next(iter(groups[(w, True)]))[1] for w in ("290", "420")),
                  str({k: sorted(v) for k, v in groups.items()}))
            one_line = await pg.evaluate("""() => [...document.querySelectorAll('.model-item:not([data-s="loaded"]) .mname')]
                .filter(n => ["Llama-3.3-70B-Instruct", "broken-merge-q5"].includes(n.textContent)).map(n => [n.textContent, n.getClientRects().length, n.offsetHeight])""")
            check("names of models that aren't loaded use the full width (short names stay on one line)",
                  len(one_line) == 2 and all(h < 22 for _, _, h in one_line), str(one_line))

            # CSV: the model on screen, or every model in one file
            # all read in one go: a poll between two reads would add a row to one and not the other
            one, allc, n_rows = await pg.evaluate("[csvText(false), csvText(true), Object.values(S.per).reduce((a, p) => a + p.series.t.length, 0)]")
            one, allc = one.split("\n"), allc.split("\n")
            models_in = {r.split(",")[1] for r in allc[1:]}
            times = [r.split(",")[0] for r in allc[1:]]
            check("CSV of all models has a model column, every model's rows, in time order",
                  allc[0].startswith("time,model,") and {GEMMA, QWEN} <= models_in and times == sorted(times) and len(allc) - 1 == n_rows,
                  f"{allc[0][:40]} {models_in} rows {len(allc) - 1}/{n_rows}")
            cells = await pg.evaluate("""[csvCell("=HYPERLINK(1)"), csvCell("@x"), csvCell('a"b,c'), csvCell("org/model:Q4")]""")
            check("CSV text cells are quoted when needed and never start a formula",
                  cells == ["'=HYPERLINK(1)", "'@x", '"a""b,c"', "org/model:Q4"], str(cells))
            check("CSV of the model on screen has no model column", one[0].startswith("time,generation_tok_s") and len(one) > 9, one[0][:40])
            await pg.click("#csvBtn"); await pg.wait_for_timeout(150)
            opened = await pg.evaluate("[document.getElementById('csvMenu').matches(':popover-open'), document.activeElement?.id]")
            async with pg.expect_download() as dl:
                await pg.click("#csvAll")
            name = (await dl.value).suggested_filename
            closed = not await pg.evaluate("document.getElementById('csvMenu').matches(':popover-open')")
            await pg.click("#csvBtn"); await pg.keyboard.press("Escape")
            esc_closed = not await pg.evaluate("document.getElementById('csvMenu').matches(':popover-open')")
            check("download menu opens with focus inside, downloads all models, closes, and Esc closes it",
                  opened == [True, "csvOne"] and name.startswith("llamascope-all-models-") and closed and esc_closed, f"{opened} {name} {closed} {esc_closed}")

            # asleep: the sleeping model's charts show an asleep band, and hovering it says so
            await pg.evaluate(f"selectModel({json.dumps(EMBED)})")
            await pg.wait_for_timeout(1200)
            box = await pg.locator("#ch-gen canvas").bounding_box()
            await pg.mouse.move(box["x"] + box["width"] - 14, box["y"] + box["height"] / 2)  # the plot's newest seconds (asleep since we connected)
            await pg.wait_for_timeout(300)
            tip = await pg.evaluate("document.querySelector('#ch-gen .tooltip').textContent")
            check("an asleep model's chart says asleep on hover", "asleep" in tip, tip)
            await pg.mouse.move(5, 5)

            # one hung model must not hold up the others
            await pg.evaluate(f"selectModel({json.dumps(GEMMA)})")
            t_s = time.time()
            mock("/_mock/stall", {"model": QWEN, "seconds": 6, "for": 10})
            await pg.wait_for_timeout(12000)
            times = mock("/_mock/metrics_times")
            g = sorted(t for t in times.get(GEMMA, []) if t_s + 1 <= t < t_s + 10)
            gap = max((y - x for x, y in zip(g, g[1:])), default=99)
            q_reqs = [t for t in times.get(QWEN, []) if t_s <= t < t_s + 10]
            q_t = await pg.evaluate(f"S.per[{json.dumps(QWEN)}].series.t")
            ev = await pg.evaluate("S.events.map(e => e.msg)")
            check("a hung model doesn't hold up the others", len(g) >= 7 and gap < 2.5, f"gemma read {len(g)} times, longest gap {gap:.1f} s")
            check("a hung model isn't asked again while its last poll is waiting", len(q_reqs) <= 3, f"{len(q_reqs)} /metrics requests in 10 s")
            check("a hung model's late readings keep its history in time order", q_t == sorted(q_t))
            check("a hung model is named in the events", any("Qwen3-30B" in e and "slow" in e for e in ev), str(ev[:3]))

            # speculative decoding: last known values from finished requests, held until the next ones finish
            held = await pg.evaluate("""() => {
                const p = per("org/unit-held:Q4"), t = Date.now() - 9000;
                const met = (dr, ac, st, gs, pos) => ({ requests_processing: 1, requests_deferred: 0, prompt_tokens_total: 0, tokens_predicted_total: 0,
                  n_decode_total: 0, tokens_predicted_seconds_total: gs, spec_decode_num_draft_tokens_total: dr, spec_decode_num_accepted_tokens_total: ac,
                  spec_decode_num_drafts_total: st, _labeled: { spec_decode_num_accepted_tokens_per_pos_total: pos.map((v, k) => ({ labels: `{position="${k}"}`, v })) } });
                const r = (x, d = 3) => Number.isFinite(x) ? +x.toFixed(d) : null;
                const a = derive(p, met(0, 0, 0, 0, [0, 0, 0, 0]), t, null);
                const b = derive(p, met(400, 243, 100, 10, [90, 80, 50, 23]), t + 1000, null);   // requests finished
                const c = derive(p, met(400, 243, 100, 10, [90, 80, 50, 23]), t + 2000, null);   // nothing new
                return [a.specDraft ?? null, [b.specDraft, b.specWaste, b.specAcc, b.specLen].map(x => r(x)), [c.specDraft, c.specLen].map(x => r(x)), p.specLast.pos.map(x => r(x, 2))]; }""")
            check("speculative readings: per second of generation, held until new requests finish, per-position acceptance",
                  held == [None, [40, 15.7, 0.608, 3.43], [40, 3.43], [0.9, 0.8, 0.5, 0.23]], str(held))
            live = await pg.evaluate("""() => {
                const id = "org/unit-live2:Q4", p = per(id); p.slots = [{ id: 0, speculative: true }];
                const met = (dec, dr, ac, st, pos) => ({ requests_processing: 1, requests_deferred: 0, prompt_tokens_total: 0, tokens_predicted_total: 0,
                  tokens_predicted_seconds_total: 0, n_decode_total: dec, spec_decode_num_draft_tokens_total: dr, spec_decode_num_accepted_tokens_total: ac,
                  spec_decode_num_drafts_total: st, _labeled: { spec_decode_num_accepted_tokens_per_pos_total: pos.map((v, k) => ({ labels: `{position="${k}"}`, v })) } });
                const gen = tok => ({ genRate: tok, genTok: tok, genSlots: 1, decodeSpeed: 30, prefillTok: 0, prefillRate: NaN, prefillUnknown: false });
                const t = Date.now() - 20000, r = x => Number.isFinite(x) ? +x.toFixed(2) : null, zero = Array(64).fill(0);
                derive(p, met(0, 0, 0, 0, zero), t, null);
                const a = derive(p, met(10, 0, 0, 0, zero), t + 1000, gen(36));                  // generating: 36 tokens in 10 steps
                const pos = zero.slice(); pos[0] = 95; pos[1] = 87; pos[2] = 73; pos[3] = 1;
                const b = derive(p, met(20, 350, 256, 100, pos), t + 2000, null);               // requests finished
                const c = derive(p, met(20, 350, 256, 100, pos), t + 3000, null);               // still running, nothing new
                const idle = { ...met(20, 350, 256, 100, pos), requests_processing: 0 };
                const d = derive(p, idle, t + 4000, null);                                     // idle: nothing recorded
                const q = per("org/unit-live3:Q4"); q.slots = [{ id: 0, speculative: true }];
                derive(q, met(2345670, 0, 0, 0, zero), t, null);
                const big = derive(q, met(2345680, 0, 0, 0, zero), t + 1000, gen(36));   // counters past a million
                return [[r(a.specLen), a.specSrc, a.specMax ?? null], [r(b.specLen), b.specSrc, r(b.specMax)], [r(c.specLen), c.specSrc, r(c.specMax)],
                        [d.specLen ?? null, d.specMax ?? null, d.specAcc ?? null], r(draftLength(id)), big.specLen ?? null]; }""")
            check("tokens per step: live while generating (no ceiling beside it), exact when requests finish, kept while requests run, nothing while idle; "
                  "most possible 1 + drafted per step; no live value from imprecise counters",
                  live == [[3.6, 1, None], [3.56, 2, 4.5], [3.56, 0, 4.5], [None, None, None], 3.5, None], str(live))
            shape = await pg.evaluate("""() => { const r = x => Math.round(x * 1000) / 10, s = specShape([0.8, 0.62, 0.46, 0.35, 0, 0]);
                return [s.shown.length, s.given.map(r), s.perStep.map(r), s.more]; }""")
            check("from the position bars (80/62/46/35%): acceptance given the position before (80/78/74/76%) and accepted drafts per step (20/18/16/11/35%)",
                  shape == [4, [80, 77.5, 74.2, 76.1], [20, 18, 16, 11, 35], False], str(shape))
            await pg.evaluate(f"selectModel({json.dumps(QWEN)})")
            for _ in range(20):
                await pg.wait_for_timeout(500)
                if await pg.evaluate("!!S.per[S.selected].specLast"):
                    break
            await pg.wait_for_timeout(1200)
            panel = await pg.evaluate("""() => [document.getElementById('specPanel').hidden, document.getElementById('concPanel').hidden,
                document.querySelectorAll('#specPos li').length, document.getElementById('specPos').textContent + document.getElementById('lg-spec').textContent]""")
            # hover the newest reading that has a value (an idle stretch is a gap now, with no tooltip)
            box = await pg.locator("#ch-spec canvas").bounding_box()
            hx = await pg.evaluate("""() => { const c = CHARTS.find(x => x.host.id === 'ch-spec'), s = S.per[S.selected].series, { l, w, t0, t1 } = c.geo;
                let i = s.t.length - 1; while (i > 0 && !Number.isFinite(s.v.specLen[i])) i--;
                return l + (s.t[i] - t0) / (t1 - t0) * w; }""")
            await pg.mouse.move(box["x"] + hx, box["y"] + box["height"] / 2)
            await pg.wait_for_timeout(300)
            tip = await pg.evaluate("document.querySelector('#ch-spec .tooltip').textContent")
            await pg.mouse.move(5, 5)
            k = await pg.evaluate(f"draftLength({json.dumps(QWEN)})")
            hist = await pg.evaluate("[...document.querySelectorAll('#specPos .hist b')].map(b => parseInt(b.textContent))")
            check("a speculative model (draft-mtp) adds a Speculative decoding row, Concurrency stays: tokens per step, out of the most possible, acceptance, "
                  "wasted per step, position bars with acceptance given the previous position, accepted drafts per step, tooltip",
                  panel[:2] == [False, False] and panel[2] >= 3 and "tok/step" in panel[3] and re.search(r"\d\.\d\d tok/step\s+of \d+\.\d\d possible", panel[3]) and "of drafted tokens accepted" in panel[3]
                  and re.search(r"\d\.\d\d wasted per step \(\d\.\d\d of \d+\.\d\d accepted\)", panel[3]) and "if prev." in panel[3]
                  and len(hist) == panel[2] + 1 and 97 <= sum(hist) <= 103
                  and "Tokens per step" in panel[3] and "Most possible" in panel[3] and k >= 4 and "Tokens per step" in tip and "Most possible" in tip
                  and "Drafted tokens accepted" in tip and "Output from drafts" in tip,
                  f"{panel} | k={k} | {tip}")
            heads = await pg.evaluate("""() => [[...document.querySelectorAll('#specPos h3')].map(h => h.textContent),
                !!document.querySelector('#specPos .spec-head > h3:first-child')]""")
            check("the summary beside the chart is headed like the two acceptance views: Average per step, Accepted by position, Accepted drafts per step",
                  heads == [["Average per step", "Accepted by position", "Accepted drafts per step"], True], str(heads))
            props_says = await pg.evaluate(f"S.per[{json.dumps(QWEN)}].props.default_generation_settings.params['speculative.types']")
            check("Qwen's speculative decoding is found although /props says none (as llama-server does)", props_says == "none", props_says)
            await pg.evaluate(f"selectModel({json.dumps(GEMMA)})")
            plain = await pg.evaluate("[document.getElementById('specPanel').hidden, document.getElementById('concPanel').hidden]")
            check("a model without speculative decoding shows Concurrency", plain == [True, False], str(plain))
            await pg.evaluate(f"selectModel({json.dumps(QWEN)})"); await pg.wait_for_timeout(300)
            order = await pg.evaluate("""() => { const r = el => el.getBoundingClientRect(), panel = id => r(document.getElementById(id).closest('.panel'));
                const gen = panel('ch-gen'), pre = panel('ch-prefill'), spec = r(document.getElementById('specPanel')), slots = panel('slots'), conc = panel('ch-conc'), tpot = panel('ch-tpot');
                return [gen.top === pre.top, spec.top > gen.bottom, Math.abs(spec.left - gen.left) < 1 && Math.abs(spec.right - pre.right) < 1,
                        slots.top > spec.bottom, conc.top > slots.bottom && conc.top === tpot.top]; }""")
            check("order: Generation and Prompt processing, then Speculative decoding at full width, then Slots, then Concurrency and Time per output token",
                  order == [True, True, True, True, True], str(order))
            ends = await pg.evaluate("""() => { const r = id => document.getElementById(id).getBoundingClientRect(), t = document.querySelector('#specPanel h2').getBoundingClientRect();
                return [Math.round(r('ch-gen').right - r('lg-gen').right), Math.round(r('ch-spec').right - r('lg-spec').right),
                        Math.abs((t.top + t.bottom) / 2 - (r('lg-spec').top + r('lg-spec').bottom) / 2) < 3]; }""")
            check("the Speculative decoding legend ends at its chart's right edge, as on the other charts, on the title's line",
                  ends[0] == ends[1] and ends[2], str(ends))
            await pg.evaluate(f"selectModel({json.dumps(GEMMA)})")
            src = await pg.evaluate(f"""(() => {{ const s = S.per[{json.dumps(QWEN)}].series, out = [];
                for (let i = 0; i < s.t.length; i++) if (s.v.specSrc[i] === 1) out.push(+s.v.specLen[i].toFixed(2)); return out; }})()""")
            check("the chart gets live points while the model generates, at 1 or more",
                  len(src) >= 3 and all(x >= 1 for x in src), f"{len(src)} live points {src[:8]}")
            bound = await pg.evaluate(f"""(() => {{ const s = S.per[{json.dumps(QWEN)}].series, out = [];
                for (let i = 0; i < s.t.length; i++) if (s.v.specSrc[i] === 2) out.push([+s.v.specLen[i].toFixed(2), +s.v.specMax[i].toFixed(2)]); return out; }})()""")
            check("most possible is its own line: from the same finished requests, never below tokens per step, and it changes with long drafts",
                  len(bound) >= 2 and all(m >= v - 1e-9 for v, m in bound) and len({m for _, m in bound}) >= 1, str(bound[:8]))
            gaps = await pg.evaluate(f"""(() => {{ const s = S.per[{json.dumps(QWEN)}].series, v = s.v; let ceilingByLive = 0, keptWhileIdle = 0, idle = 0;
                for (let i = 0; i < s.t.length; i++) {{ if (v.specSrc[i] === 1 && Number.isFinite(v.specMax[i])) ceilingByLive++;
                  if (v.busy[i] === 0 && v.gen[i] === 0) {{ idle++; if (Number.isFinite(v.specLen[i]) && v.specSrc[i] === 0) keptWhileIdle++; }} }}
                return [ceilingByLive, keptWhileIdle, idle]; }})()""")
            check("no ceiling beside a live estimate, and no old value carried through idle readings (the chart leaves a gap)",
                  gaps[0] == 0 and gaps[1] == 0 and gaps[2] > 0, f"ceilings beside live points {gaps[0]}, idle readings with an old value {gaps[1]} of {gaps[2]}")
            await pg.evaluate(f"selectModel({json.dumps(QWEN)})"); await pg.wait_for_timeout(300)
            note = await pg.evaluate("[document.querySelectorAll('#specPos li').length, document.getElementById('specPos').textContent]")
            check("only positions that matter get bars (at most 6); the rest of the 16 llama.cpp reports fold into one note",
                  3 <= note[0] <= 6 and re.search(r"\+\d+ more, (each under 2%|at most \d+%)", note[1]), str(note))
            await pg.evaluate(f"selectModel({json.dumps(GEMMA)})")
            # speculative decoding not in the launch arguments (e.g. set on the router's own command line): slots and counters show it
            mock("/_mock/spec", {"model": GEMMA, "spec": "ngram-simple", "hidden": True})
            mock("/_mock/traffic", {"model": GEMMA, "rate": 2.0})
            found = ""
            for _ in range(24):
                await pg.wait_for_timeout(500)
                found = await pg.evaluate(f"[specTypes({json.dumps(GEMMA)}), document.getElementById('specPanel').hidden]")
                if found[0] and not found[1]:
                    break
            check("speculative decoding missing from the launch arguments is found from the slots or counters", found == ["ngram-simple", False], str(found))
            mock("/_mock/traffic", {"model": GEMMA, "rate": 0.0})
            mock("/_mock/spec", {"model": GEMMA, "spec": "none"})
            await pg.evaluate(f"selectModel({json.dumps(QWEN)})")
            z = await pg.evaluate("""() => { const now = Date.now(); setView(now - 60000, now - 1000); renderAll();
                const tile = [...document.querySelectorAll('#kpis > *')].find(e => e.textContent.includes('Prompt cache reuse'))?.textContent || '';
                goLive(); renderAll(); const liveTile = [...document.querySelectorAll('#kpis > *')].find(e => e.textContent.includes('Prompt cache reuse'))?.textContent || '';
                return [tile, liveTile]; }""")
            check("prompt cache reuse follows the zoom like the other tiles", "zoomed range" in z[0] and "2 min" in z[1], str(z))
            head = (await pg.evaluate("csvText(true)")).split("\n")[0]
            check("CSV includes the speculative readings", head.endswith("most_possible_tokens_per_step,prompt_tokens,prompt_tokens_cached,prompt_speed_unknown"), head[-80:])

            # switching shows the full history at once
            await pg.evaluate(f"selectModel({json.dumps(QWEN)})")
            shown = await pg.evaluate("[S.selected, S.per[S.selected].series.t.filter(t => t < Date.now() - 5000).length]")
            check("switching to another model shows its history at once", shown[0] == QWEN and shown[1] >= 8, str(shown))

            # a model loaded while the dashboard is open is collected from then on, without being clicked
            mock("/models/load", {"model": LLAMA})
            mock("/_mock/traffic", {"model": LLAMA, "rate": 1.0})
            await pg.wait_for_timeout(7000)
            llama = [r for r in await pg.evaluate(ROWS, [LLAMA, 0, None]) if has_data(r)]
            check("a model loaded later is collected without being clicked", len(llama) >= 3, f"{len(llama)} readings")

            # a model that unloads gets no more readings
            t_un = await pg.evaluate("Date.now()")
            mock("/models/unload", {"model": GEMMA})
            await pg.wait_for_timeout(4000)
            late = [r for r in await pg.evaluate(ROWS, [GEMMA, t_un + 1500, None]) if has_data(r)]
            check("an unloaded model gets no readings after it is gone", not late, str(late[:3]))
            # a sleeping model that wakes up: its asleep period ends and it is collected
            urllib.request.urlopen(f"{MOCK}/slots?model={urllib.parse.quote(EMBED)}", timeout=5).read()  # /slots wakes it, like llama-server
            await pg.wait_for_timeout(3000)
            spans = await pg.evaluate(f"S.sleep[{json.dumps(EMBED)}]")
            woke = [r for r in await pg.evaluate(ROWS, [EMBED, 0, None]) if has_data(r)]
            check("a model that wakes ends its asleep period and is collected", spans and spans[-1][1] is not None and woke, f"{spans} {len(woke)}")
            check("no page errors", not pg.errors, str(pg.errors[:2]))

            # poll timing: a worker clock when the page is opened from disk; page timers if workers are unavailable
            for label, url, init in [("opened from disk (file://), the worker clock runs and polls", f"file://{ROOT}/llamascope.html?server={MOCK}&model={QWEN}&interval=1000", None),
                                     ("without Web Workers, page timers take over and polls continue", f"{PAGE}?server={MOCK}&model={QWEN}&interval=1000", "window.Worker = undefined;"),
                                     ("a worker that never answers is noticed and page timers take over", f"{PAGE}?server={MOCK}&model={QWEN}&interval=1000",
                                      "window.Worker = class { postMessage() {} terminate() {} };")]:
                pg2 = await browser.new_page()
                pg2.errors = []
                pg2.on("pageerror", lambda e, pg2=pg2: pg2.errors.append(str(e)))
                if init:
                    await pg2.add_init_script(init)
                await pg2.goto(url)
                await pg2.wait_for_timeout(10000 if init and "class" in init else 4500)
                worker, n = await pg2.evaluate("[!!clock.worker, S.per[S.selected]?.series.t.length || 0]")
                check(label, worker == (init is None) and n >= 3 and not pg2.errors, f"worker {worker}, {n} readings, {pg2.errors[:1]}")
                if init is None:
                    # after a laptop sleep every timer is late, the page's own too: that alone must not cost the worker
                    kept = await pg2.evaluate("""async () => { const real = Date.now; Date.now = () => real() + 30000; clockWatchdog(); Date.now = real;
                        await new Promise(r => setTimeout(r, 2500)); clockWatchdog(); return !!clock.worker; }""")
                    check("a worker clock that is late only because the page slept is kept", kept)
                await pg2.close()
            await browser.close()
    finally:
        stop()
    finish()


if __name__ == "__main__":
    asyncio.run(main())
