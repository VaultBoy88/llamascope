#!/usr/bin/env python3
"""
Regression tests for Llamascope. Each check is a bug found in a release review (1.0, 1.1, 2.0, 2.0 final, 2.0.1, 2.0.3, 2.0.4).

  pip install playwright && playwright install chromium
  python3 tests/regressions.py

Starts its own mock servers and a static file server on ports 8790-8796 (8797 is only ever answered by the browser).
"""
import asyncio
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from playwright.async_api import async_playwright

import harness
from harness import EMBED, GEMMA, LLAMA, QWEN, check, finish, mock_client, open_page, start, stop

PAGE = "http://127.0.0.1:8790/llamascope.html"
MOCK = "http://127.0.0.1:8791"


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch()

        page = lambda url: open_page(browser, url)

        # Server strings are shown as text, never run as markup
        pg = await page(f"{PAGE}?server=http://127.0.0.1:8793&interval=1000")
        await pg.wait_for_timeout(4000)
        ran = await pg.evaluate("window.__xss || []")
        check("hostile server strings are escaped", not ran, f"ran: {sorted(set(ran))}")
        cap = await pg.inner_text("#railCap")
        check("a non-numeric max_instances isn't printed", "<" not in cap and "max" not in cap, cap)
        await pg.close()

        pg = await page(f"{PAGE}?server=http://127.0.0.1:8791&interval=1000")
        await pg.wait_for_timeout(3000)

        # Buttons survive polls, so a click can't land on a replaced element
        await pg.evaluate("window.__btn = document.querySelector('.model-item'); window.__act = document.querySelector('#heroActions button')")
        await pg.wait_for_timeout(2500)
        kept = await pg.evaluate("[window.__btn.isConnected, !!window.__act && window.__act.isConnected]")
        check("rail and action buttons are not rebuilt by polling", all(kept), str(kept))

        # Sidebar: drag to resize, limits hold, width survives a reload, double-click resets
        rail_w = lambda: pg.evaluate("Math.round(document.getElementById('rail').getBoundingClientRect().width)")
        h = await pg.locator("#railResizer").bounding_box()
        await pg.mouse.move(h["x"] + 4, 400); await pg.mouse.down(); await pg.mouse.move(h["x"] + 124, 400, steps=6); await pg.mouse.up()
        widened = await rail_w()
        await pg.reload(); await pg.wait_for_timeout(1500)
        kept_w = await rail_w()
        h = await pg.locator("#railResizer").bounding_box()
        await pg.mouse.move(h["x"] + 4, 400); await pg.mouse.down(); await pg.mouse.move(5, 400, steps=4); await pg.mouse.up()
        min_w = await rail_w()
        await pg.dblclick("#railResizer"); await pg.wait_for_timeout(200)
        check("sidebar resizes, keeps its width after reload, stops at 200 px, resets to 340 px on double-click",
              widened > 380 and kept_w == widened and min_w == 200 and await rail_w() == 340, f"{widened} {kept_w} {min_w}")
        await pg.wait_for_timeout(1500)

        # 24 h history and zoom: a synthetic day draws fast, gaps stay gaps, drag zooms, keys and "Back to live" work
        await pg.click("#pauseBtn")
        await pg.evaluate("""() => { const p = S.per[S.selected], s = p.series, now = Date.now();
            s.clear();
            for (let i = 86400; i > 0; i--) { const h = (86400 - i) / 3600; s.push(now - i * 1000, h > 10 && h < 12 ? {} : { gen: 50 + (i % 9), busy: i % 4, deferred: 0, capacity: 4, tpot: 20, prefill: 900 }); } }""")
        await pg.select_option("#windowSel", "86400"); await pg.wait_for_timeout(300)
        draw_ms = await pg.evaluate("() => { const t = performance.now(); for (let k = 0; k < 5; k++) CHARTS.forEach(c => c.draw()); return (performance.now() - t) / 5; }")
        check("24 h of 1 s samples draws in under 100 ms", draw_ms < 100, f"{draw_ms:.0f} ms")
        bb = await pg.locator("#ch-gen canvas").bounding_box(); y = bb["y"] + bb["height"] / 2
        await pg.mouse.move(bb["x"] + 60, y); await pg.mouse.down(); await pg.mouse.move(bb["x"] + 260, y, steps=5); await pg.mouse.up()
        span_h = await pg.evaluate("S.view && (S.view.t1 - S.view.t0) / 3600000")
        await pg.keyboard.press("-"); out_h = await pg.evaluate("(S.view.t1 - S.view.t0) / 3600000")
        await pg.keyboard.press("0"); live = await pg.evaluate("S.view === null")
        check("drag zooms in, − zooms out, 0 returns to live", span_h and 0 < span_h < 24 and abs(out_h - 2 * span_h) < 0.01 and live, f"{span_h} {out_h} {live}")
        # Long windows hold still: with no new data, the value drawn for a fixed moment must not move between redraws
        moved = await pg.evaluate("""() => {
            const realNow = Date.now.bind(Date); let off = 0; Date.now = () => realNow() + off;
            setWindow(3600); const c = CHARTS[0], ctx = c.ctx, col = css("--s-gen");
            const cap = () => { const paths = []; let cur = []; const o = { b: ctx.beginPath, m: ctx.moveTo, l: ctx.lineTo, s: ctx.stroke };
              ctx.beginPath = function () { cur = []; return o.b.call(this); };
              ctx.moveTo = function (x, y) { cur.push([x, y]); return o.m.call(this, x, y); };
              ctx.lineTo = function (x, y) { cur.push([x, y]); return o.l.call(this, x, y); };
              ctx.stroke = function () { if (this.strokeStyle.toLowerCase() === col.toLowerCase() && this.lineWidth >= 1.5) paths.push(cur); return o.s.call(this); };
              c.draw(); Object.assign(ctx, { beginPath: o.b, moveTo: o.m, lineTo: o.l, stroke: o.s });
              const { l, w, t0, t1 } = c.geo; return paths.flat().map(([x, y]) => [t0 + ((x - l) / w) * (t1 - t0), y]).sort((a, b) => a[0] - b[0]); };
            const at = (p, T) => { let lo = 0, hi = p.length - 1; while (lo < hi - 1) { const m = (lo + hi) >> 1; if (p[m][0] <= T) lo = m; else hi = m; }
              return p[hi][0] === p[lo][0] ? p[lo][1] : p[lo][1] + ((T - p[lo][0]) / (p[hi][0] - p[lo][0])) * (p[hi][1] - p[lo][1]); };
            const a = cap(), g = c.geo; off = 1000; const b = cap(); Date.now = realNow;
            let tot = 0; for (let j = 0; j < 200; j++) { const T = g.t0 + (g.t1 - g.t0) * (0.2 + 0.6 * j / 200); tot += Math.abs(at(a, T) - at(b, T)); }
            return tot / 200; }""")
        check("1 h window holds still between redraws (no flicker)", moved < 0.05, f"{moved:.2f} px")
        await pg.select_option("#windowSel", "900"); await pg.click("#pauseBtn"); await pg.wait_for_timeout(1500)

        # Gaps are judged by each sample's own refresh interval, so changing the interval doesn't rewrite history
        segs = await pg.evaluate("""() => { const s = S.per[S.selected].series, now = Date.now(); s.clear();
            const c = CHARTS[0], ctx = c.ctx, col = css("--s-gen");
            const count = () => { let n = 0; const o = ctx.stroke; ctx.stroke = function () { if (this.strokeStyle.toLowerCase() === col.toLowerCase() && this.lineWidth >= 1.5) n++; return o.call(this); }; c.draw(); ctx.stroke = o; return n; };
            for (let i = 7200; i > 3600; i -= 30) s.push(now - i * 1000, { gen: 50, busy: 1 }, 30000);      // an hour at 30 s
            for (let i = 3600; i > 0; i -= 1) if (i < 1800 || i > 1820) s.push(now - i * 1000, { gen: 60, busy: 1 }, 1000);  // an hour at 1 s, with a 20 s outage
            const iv = cfg.interval; cfg.interval = 1000; setWindow(7200); const at1s = count();
            cfg.interval = 30000; c.draw(); const at30s = count(); cfg.interval = iv;
            return [at1s, at30s]; }""")
        # want 2 pieces either way: everything before the 20 s outage, and everything after it
        # (old behavior: ~120 pieces at 1 s, every 30 s sample isolated; 1 piece at 30 s, the outage bridged)
        check("changing the refresh interval keeps old data a line and short outages a gap", segs == [2, 2], f"line pieces at 1 s / 30 s: {segs}")

        # Prompt speed: a blank while a prompt is timed breaks the line (no join), and the next stretch of data
        # rises from 0 at its first point, so it never starts in mid-air.
        rise = await pg.evaluate("""() => { const s = S.per[S.selected].series, now = Date.now(), c = CHARTS[1], ctx = c.ctx, col = css("--s-prefill");
            const iv = cfg.interval; cfg.interval = 1000; setWindow(300); s.clear(); let k = 120;
            for (; k > 90; k--) s.push(now - k * 1000, { prefill: 0, busy: 0 }, 1000);
            for (; k > 84; k--) s.push(now - k * 1000, { prefill: NaN, pfUnknown: 1, busy: 1 }, 1000);
            for (; k > 60; k--) s.push(now - k * 1000, { prefill: 1050, busy: 1 }, 1000);
            const paths = []; let cur = []; const o = { b: ctx.beginPath, m: ctx.moveTo, l: ctx.lineTo, s: ctx.stroke };
            ctx.beginPath = function () { cur = []; return o.b.call(this); };
            ctx.moveTo = function (x, y) { cur.push([x, y]); return o.m.call(this, x, y); };
            ctx.lineTo = function (x, y) { cur.push([x, y]); return o.l.call(this, x, y); };
            ctx.stroke = function () { if (this.strokeStyle.toLowerCase() === col.toLowerCase() && this.lineWidth >= 1.5) paths.push(cur); return o.s.call(this); };
            c.draw(); Object.assign(ctx, { beginPath: o.b, moveTo: o.m, lineTo: o.l, stroke: o.s }); cfg.interval = iv;
            const bottom = Math.max(...paths[0].map(p => p[1]));
            return [paths.length, paths[1] ? Math.abs(paths[1][0][1] - bottom) < 0.5 && Math.abs(paths[1][0][0] - paths[1][1][0]) < 0.5 : null]; }""")
        check("prompt speed: a stretch that was never timed breaks the line, and the next stretch rises from 0", rise == [2, True], f"pieces, second starts at 0: {rise}")

        # Hover in a dense view describes the bucket the line shows, and the dot sits on the line
        await pg.evaluate("""() => { const s = S.per[S.selected].series, now = Date.now(); s.clear();
            let seed = 5; const r = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
            for (let i = 3600; i > 0; i -= 2) s.push(now - i * 1000, { gen: 40 + 60 * r(), busy: 1 }, 2000); setWindow(3600); }""")
        bb = await pg.locator("#ch-gen canvas").bounding_box()
        await pg.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + 60); await pg.wait_for_timeout(150)
        tip = " ".join((await pg.locator("#ch-gen .tooltip").inner_text()).split())
        check("dense hover shows the bucket average and range", " to " in tip and "average" in tip and "range" in tip, tip)
        await pg.mouse.move(5, 5)

        # Double-click while live steps out and stays live
        await pg.evaluate("setWindow(900)")
        await pg.mouse.dblclick(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2); await pg.wait_for_timeout(150)
        check("double-click while live zooms out and stays live", await pg.evaluate("S.view === null && cfg.window === 1800"))
        await pg.evaluate("setWindow(900)")

        # Time per token: the interval where generation starts (partly prompt reading) gives no speed reading
        first = await pg.evaluate("""() => { const p = per("unit/first"), slot = n => [{ id: 0, id_task: 5, is_processing: true, n_prompt_tokens_processed: 3000, next_token: [{ n_decoded: n }] }];
            const t = Date.now() - 10000, f = x => Number.isFinite(x) ? x : null;
            slotRates(p, slot(0), t); const a = slotRates(p, slot(20), t + 2000), b = slotRates(p, slot(100), t + 4000); return [f(a.decodeSpeed), a.genRate, f(b.decodeSpeed)]; }""")
        check("no per-request speed from the interval where generation starts", first == [None, 10, 40], str(first))

        # No Connect button: Enter connects, an unapplied edit is flagged, Escape restores, Enter on the same server keeps history
        no_btn = await pg.locator("#serverForm button").count() == 0
        await pg.fill("#serverInput", "127.0.0.1:9"); pend = (await pg.inner_text("#connText"), await pg.get_attribute("#conn", "data-state"))
        await pg.press("#serverInput", "Escape"); restored = await pg.input_value("#serverInput")
        base = await pg.evaluate("S.baseUrl"); rows = await pg.evaluate("S.per[S.selected].series.t.length")
        await pg.press("#serverInput", "Enter"); await pg.wait_for_timeout(1500)
        kept = await pg.evaluate("S.per[S.selected] ? S.per[S.selected].series.t.length : 0")
        check("Enter connects; edits show 'Press Enter to connect'; Escape restores; Enter on the same server keeps history",
              no_btn and pend == ("Press Enter to connect", "pending") and restored == base and kept >= rows > 0, f"{no_btn} {pend} {restored} {rows}->{kept}")
        # the connection status fits its text exactly, with the content centered
        fit = await pg.evaluate("""() => { const el = document.getElementById("conn"), r = el.getBoundingClientRect();
            const kids = [...el.children].map(k => k.getBoundingClientRect()), a = Math.min(...kids.map(k => k.left)), z = Math.max(...kids.map(k => k.right));
            return { overflow: el.scrollWidth > el.clientWidth + 0.5, left: +(a - r.left).toFixed(1), right: +(r.right - z).toFixed(1) }; }""")
        check("connection status fits its text and keeps it centered", not fit["overflow"] and abs(fit["left"] - fit["right"]) <= 1, str(fit))

        # A part of the page that throws is reported once and never stops polling or the other parts
        res = await pg.evaluate("""async () => { const orig = renderSlots; renderSlots = () => { throw new Error("boom"); };
            const n0 = S.conn.health.length; await new Promise(r => setTimeout(r, 3500)); const n1 = S.conn.health.length;
            renderSlots = orig; return { polls: n1 - n0, reported: S.events.some(e => e.msg.includes("(slots) couldn't be drawn")), tiles: document.querySelectorAll(".kpi").length }; }""")
        check("a rendering error never stops polling or the rest of the page", res["polls"] >= 2 and res["reported"] and res["tiles"] == 6, str(res))
        odd = await pg.evaluate("""() => { const keep = [S.models, S.selected];
            S.models = [{ id: "odd/model", status: { value: "loaded" }, aliases: "not-a-list", architecture: { input_modalities: "text" }, memory: { effective: { devices: {} } } }];
            S.selected = "odd/model"; renderFailed.clear(); renderAll(); const failed = [...renderFailed]; [S.models, S.selected] = keep; renderAll(); return failed; }""")
        check("server fields with unexpected types don't break any part of the page", odd == [], str(odd))

        # The response-time warning setting is used: a slow server shows in the status pill
        await pg.evaluate("cfg.thresholds.rttWarn = 0.001"); await pg.wait_for_timeout(4500)
        slow = (await pg.get_attribute("#conn", "data-state"), await pg.inner_text("#connText"))
        await pg.evaluate("cfg.thresholds.rttWarn = 500"); await pg.wait_for_timeout(1500)
        check("a slow server turns the pill amber with 'Slow to respond'", slow == ("slow", "Slow to respond"), str(slow))

        # Keyboard: selecting a model with Enter keeps focus on it
        await pg.focus(".model-item >> nth=1"); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(1500)
        check("keyboard focus stays on the model picked with Enter", await pg.evaluate("document.activeElement.classList.contains('model-item')"))

        # Ctrl + scroll zooms at a usable speed when the browser reports lines (Firefox), not pixels
        notch = await pg.evaluate("""() => { const c = CHARTS[0].canvas; S.view = { t0: Date.now() - 3600000, t1: Date.now() }; const b = S.view.t1 - S.view.t0;
            c.dispatchEvent(new WheelEvent("wheel", { deltaY: -3, deltaMode: 1, ctrlKey: true, clientX: 600, clientY: 400, bubbles: true, cancelable: true }));
            const f = (S.view.t1 - S.view.t0) / b; goLive(); return f; }""")
        check("one Firefox scroll notch zooms noticeably", notch < 0.95, f"{notch:.3f}")

        # One button style everywhere: every button looks like the Unload button
        odd_btns = await pg.evaluate("""() => { const key = b => { const c = getComputedStyle(b); return [c.backgroundColor, c.borderTopColor, c.borderTopWidth, c.borderRadius, c.height, c.fontWeight].join("|"); };
            const btns = [...document.querySelectorAll("button")].filter(b => !b.classList.contains("model-item"));
            const ref = document.querySelector('[data-act="unload"]') || btns.find(b => b.classList.contains("btn"));
            return btns.filter(b => !b.classList.contains("btn") || key(b) !== key(ref)).map(b => b.id || b.textContent.trim() || b.className); }""")
        check("every button uses the Unload button's style", odd_btns == [], str(odd_btns))
        # the connection status was a smaller pill (28 px, round ends) among the top bar's 32 px, 6 px-corner controls
        boxes = await pg.evaluate("""() => { const key = el => { const c = getComputedStyle(el); return [c.backgroundColor, c.borderTopColor, c.borderTopWidth, c.borderRadius, c.height].join("|"); };
            const ref = key(document.getElementById("settingsBtn"));
            return ["conn", "intervalSel", "windowSel", "pauseBtn"].filter(id => key(document.getElementById(id)) !== ref); }""")
        check("the connection status has the same box as the top bar's buttons and fields", boxes == [], str(boxes))

        # Enter in Settings saves; Escape discards
        await pg.click("#settingsBtn"); await pg.fill("#tpotWarn", "77"); await pg.press("#tpotWarn", "Enter"); await pg.wait_for_timeout(300)
        check("Enter in Settings saves", await pg.evaluate("cfg.thresholds.tpotWarn") == 77)
        await pg.click("#settingsBtn"); await pg.fill("#tpotWarn", "5"); await pg.keyboard.press("Escape"); await pg.wait_for_timeout(300)
        check("Escape in Settings discards", await pg.evaluate("cfg.thresholds.tpotWarn") == 77)

        # Switching servers mid-poll: no reply from the old server leaks into the new one
        for target in ["127.0.0.1:8792", "127.0.0.1:8791", "127.0.0.1:8792"]:
            await pg.fill("#serverInput", target); await pg.press("#serverInput", "Enter"); await pg.wait_for_timeout(120)
        await pg.wait_for_timeout(4000)
        st = await pg.evaluate("({ base: S.baseUrl, cap: S.per[S.selected]?.caps.metrics, ticking: S.ticking })")
        check("reconnect ends on the last server with its own state", st["base"].endswith(":8792") and st["cap"] is False and not st["ticking"], str(st))

        # During an outage nothing stale is shown
        await pg.fill("#serverInput", "127.0.0.1:8794"); await pg.press("#serverInput", "Enter"); await pg.wait_for_timeout(4000)
        harness.procs[-1].terminate()
        await pg.wait_for_timeout(6000)
        tiles = await pg.locator(".kpi .k-value").all_inner_texts()
        check("tiles show dashes while the server is unreachable", all(t.startswith("—") for t in tiles), str(tiles))
        check("no slot claims to be working while unreachable", await pg.locator(".lane:not(.head)").count() == 0)
        check("no page errors", not pg.errors, str(pg.errors[:2]))
        await pg.close()

        # Damaged saved settings fall back to defaults instead of breaking the page
        pg = await page(PAGE)
        await pg.evaluate("localStorage.setItem('llamascope.v1', JSON.stringify({ servers: 'oops', apiKeys: null, thresholds: 5, interval: 'x', lastServer: 'http://127.0.0.1:8791' }))")
        await pg.reload(); await pg.wait_for_timeout(2500)
        check("damaged saved settings don't break the page", not pg.errors and await pg.inner_text("#connText") == "Connected", f"{pg.errors[:1]} {await pg.inner_text('#connText')}")
        await pg.evaluate("localStorage.removeItem('llamascope.v1')"); await pg.close()
        ctx = await browser.new_context(locale="de-DE"); pg = await ctx.new_page(); await pg.goto(PAGE); await pg.wait_for_timeout(400)
        de = await pg.evaluate("[fmtNum(1234), fmtNum(12.5), fmtNum(12500), fmtSpan(5400), fmtSpan(30), nfx(3, 2)]")
        check("numbers follow the reader's locale consistently (German: 1.234 / 12,5); short spans in seconds; fixed decimals stay",
              de == ["1.234", "12,5", "12,5k", "1,5 h", "30 s", "3,00"], str(de))
        await ctx.close()

        await review_2_0(browser)
        await review_final(browser)
        await review_2_0_1(browser)
        await review_2_0_3(browser)
        await review_2_0_4(browser)

        # Long prefill on an idle server: live prompt speed, no false latency
        pg = await page(f"{PAGE}?server=http://127.0.0.1:8795&interval=1000&model={QWEN}")
        speeds, tpots = [], []
        for _ in range(100):  # wait for the next long prompt, then follow it to the end
            await pg.wait_for_timeout(1000)
            lane = await pg.locator(".lane:not(.head)").first.inner_text()
            if "Reading prompt" in lane:
                speeds.append(await pg.evaluate("S.per[S.selected].series.v.prefill.at(-1)"))
                tpots.append(await pg.evaluate("S.per[S.selected].series.v.tpot.at(-1)"))
            elif len(speeds) > 6:
                break
        live = [v for v in speeds[1:] if v == v]
        tp = await pg.locator("#lg-tpot").inner_text()
        check("time-per-token legend says idle or shows ms, never a bare dash", tp.strip() != "—" and ("idle" in tp or "ms" in tp or "no data" in tp), repr(tp))
        check("prompt speed is live during a long prefill", len(live) >= 5 and min(live) > 300, f"{[round(v) for v in live]}")
        # the mock reads prompts in 768-token batches at ~1,100 tok/s, so raw per-poll rates swing 768 / 1,536
        steady = sorted(live[1:])
        mid = steady[len(steady) // 2] if steady else 0
        check("prompt speed during a long prefill is steady and near the real rate (not the 768 / 1,536 batch swing)",
              steady and 850 <= mid <= 1300 and (steady[-1] - steady[0]) / mid < 0.3, f"median {round(mid)}, {[round(v) for v in live]}")
        check("time per token is empty while only reading a prompt", all(v != v for v in tpots), str(tpots[:5]))
        await pg.close()

        # A slower server (480 tok/s: one 768-token batch every ~1.6 s) leaves some polls with no new batch.
        # The chart must never show a wrong speed, and its line must not break: the readings taken before the
        # prompt could be timed are filled in (flagged 3) once it is, all near 480, with no spike when it ends.
        pg = await page(f"{PAGE}?server=http://127.0.0.1:8796&interval=1000&model={QWEN}")
        seen = False
        for _ in range(110):
            await pg.wait_for_timeout(1000)
            lane = await pg.locator(".lane:not(.head)").first.inner_text()
            if "Reading prompt" in lane: seen = True
            elif seen: await pg.wait_for_timeout(2500); break
        got = await pg.evaluate("""() => { const s = S.per[S.selected].series, v = s.v.prefill, f = s.v.pfUnknown;
            const i0 = f.findIndex(x => x === 1 || x === 3); if (i0 < 0) return null;
            return v.slice(i0).map((x, k) => [x === x ? Math.round(x) : null, f[i0 + k] || 0]); }""")
        vals = [v for v, f in (got or []) if v is not None and v > 0]
        filled_ok = bool(got) and all(v is not None for v, f in got) and all(f == 3 for v, f in got[:4])
        check("a prompt read slower than one batch per refresh: an unbroken line (the start filled in once timed), within 15% of 480, no end spike",
              filled_ok and len(vals) >= 10 and min(vals) >= 408 and max(vals) <= 552, str(got))
        await pg.close()
        await browser.close()


async def review_2_0(browser):
    """Bugs found in the 2.0 release review."""
    ctx = await browser.new_context(viewport={"width": 1500, "height": 1000})
    pg = await ctx.new_page(); errors = []; pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&model={GEMMA}"); await pg.wait_for_timeout(2500)

    # a model that stopped answering reads as "—" in the tiles, legends and sidebar alike (legends and the sidebar kept old readings)
    await pg.click("#pauseBtn"); await pg.wait_for_timeout(1500)  # let a poll already under way finish
    stale = await pg.evaluate("""() => { const m = S.models.find(x => x.id === S.selected), s = S.per[m.id].series; s.clear();
        s.push(Date.now() - 30000, { gen: 50, prefill: 0, busy: 1, deferred: 0, capacity: 4, tpot: 20 }); renderAll();
        return [document.getElementById('lg-gen').textContent.trim(), document.querySelector('.kpi .k-value').textContent, railRow(m).state,
          document.querySelectorAll('.kpi')[5].querySelector('.k-sub').textContent]; }""")
    check("a reading 30 s old shows as no data everywhere: tiles (cache reuse's token counts too), legends, sidebar",
          stale == ["no data", "—tok/s", "", "no data"], str(stale))
    await pg.click("#pauseBtn")

    # selecting a model only changes what is drawn: no extra round of requests. A 30 s refresh keeps scheduled polls out of the way.
    await pg.select_option("#intervalSel", "30000"); await pg.wait_for_timeout(1500)
    sent = []; on_request = lambda rq: sent.append(rq.url); pg.on("request", on_request)
    await pg.evaluate(f"selectModel({json.dumps(QWEN)}); selectModel({json.dumps(GEMMA)});"); await pg.wait_for_timeout(600)
    pg.remove_listener("request", on_request)
    check("picking a model sends no requests", not sent, f"{len(sent)} requests: {sent[:2]}")
    await pg.select_option("#intervalSel", "1000")

    # an unloaded model on screen collects nothing (it got an empty row every refresh)
    await pg.evaluate(f"selectModel({json.dumps(LLAMA)})"); await pg.wait_for_timeout(3500)
    rows = await pg.evaluate(f"S.per[{json.dumps(LLAMA)}]?.series.t.length || 0")
    check("an unloaded model on screen gets no rows", rows == 0, f"{rows} rows")

    # an automatic pick stays automatic after a reload (it was written into the link, so a reload made it the user's pick)
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000"); await pg.wait_for_timeout(2000)
    url = pg.url; await pg.reload(); await pg.wait_for_timeout(1500)
    check("an automatic pick isn't put in the link, so it keeps following the first loaded model after a reload",
          "model=" not in url and await pg.evaluate("S.userPicked") is False, url)

    # the user's refresh and window choices win over the link's on the next reload
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&window=300"); await pg.wait_for_timeout(1000)
    await pg.select_option("#intervalSel", "5000"); await pg.select_option("#windowSel", "3600")
    await pg.reload(); await pg.wait_for_timeout(1000)
    kept = await pg.evaluate("[cfg.interval, cfg.window]")
    check("refresh and window chosen after opening a link survive a reload", kept == [5000, 3600], str(kept))
    await pg.select_option("#intervalSel", "1000"); await pg.select_option("#windowSel", "900")
    await ctx.close()

    # an API key typed in Settings before choosing a server is used for that server
    ctx = await browser.new_context(); pg = await ctx.new_page(); await pg.goto(PAGE); await pg.wait_for_timeout(400)
    await pg.click("#settingsBtn"); await pg.fill("#apiKey", "secret"); await pg.press("#apiKey", "Enter"); await pg.wait_for_timeout(200)
    await pg.fill("#serverInput", MOCK); await pg.press("#serverInput", "Enter"); await pg.wait_for_timeout(300)
    check("an API key entered before connecting is used", await pg.evaluate("S.apiKey") == "secret")
    await ctx.close()

    # a /models list with a bad entry: the others are still shown and read (every poll failed, nothing was ever read)
    ctx = await browser.new_context(); pg = await ctx.new_page()
    async def bad_entry(route):
        resp = await route.fetch(); body = await resp.json(); body["data"][1:1] = [None, {"name": "no id"}, 7]
        await route.fulfill(response=resp, json=body)
    await pg.route("**/models", bad_entry)
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000"); await pg.wait_for_timeout(3000)
    got = await pg.evaluate("""[S.models.length, Object.values(S.per).reduce((a, p) => a + p.series.v.busy.filter(Number.isFinite).length, 0),
        S.events.filter(e => e.msg.includes('poll failed')).length]""")
    check("bad entries in /models are skipped; the other models are listed and read", got[0] == 6 and got[1] > 0 and got[2] == 0, str(got))
    await ctx.close()

    # a /metrics read that fails isn't followed by /slots (which can wake a model and resets its idle timer)
    ctx = await browser.new_context(); pg = await ctx.new_page(); urls = []
    pg.on("request", lambda rq: urls.append(rq.url))
    async def metrics_500(route):
        if "/metrics" in route.request.url: return await route.fulfill(status=500, body="boom")
        await route.continue_()
    await pg.route(f"{MOCK}/**", metrics_500)
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&model={GEMMA}"); await pg.wait_for_timeout(3500)
    slots = sum(1 for u in urls if "/slots" in u)
    check("no /slots reads after a failed /metrics read", slots == 0, f"{slots} /slots reads")
    await ctx.close()

    # a single-model server still loading its model (503 everywhere) isn't "Unreachable"
    ctx = await browser.new_context(); pg = await ctx.new_page()
    async def loading(route):
        await route.fulfill(status=503, json={"error": {"code": 503, "message": "Loading model"}}, headers={"Access-Control-Allow-Origin": "*"})
    await pg.route("http://127.0.0.1:8797/**", loading)
    await pg.goto(f"{PAGE}?server=http://127.0.0.1:8797&interval=1000"); await pg.wait_for_timeout(2500)
    st = await pg.evaluate("[S.conn.state, document.getElementById('connText').textContent, document.querySelectorAll('.notice[data-level=critical]').length]")
    check("a single-model server that is loading says so, with no 'can't reach' alarm", st == ["loading", "Server is loading its model…", 0], str(st))
    await ctx.close()
    # a click is seen: buttons look pressed while held, and Load says so at once and takes one click only
    ctx = await browser.new_context(viewport={"width": 1500, "height": 1000}); pg = await ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000"); await pg.wait_for_timeout(1500)
    look = "(() => { const c = getComputedStyle(document.getElementById('clearEvents')); return [c.transform, c.backgroundColor]; })()"
    await pg.locator("#clearEvents").scroll_into_view_if_needed(); box = await pg.locator("#clearEvents").bounding_box()
    await pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    up = await pg.evaluate(look); await pg.mouse.down(); await pg.wait_for_timeout(150)
    down = await pg.evaluate(look); await pg.mouse.up()
    check("a button looks pressed while held down (sinks 1 px, fill changes)", down[0] == "matrix(1, 0, 0, 1, 0, 1)" and down[1] != up[1], f"{up} -> {down}")
    posts = []
    async def slow_load(route):  # answered here after 1 s, so nothing is really loaded
        cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "*"}
        if route.request.method == "OPTIONS": return await route.fulfill(status=204, headers=cors)
        posts.append(route.request.url); await asyncio.sleep(1.0)
        await route.fulfill(json={"success": True}, headers=cors)
    await pg.route("**/models/load", slow_load)
    await pg.evaluate(f"selectModel({json.dumps(LLAMA)})"); await pg.wait_for_timeout(300)
    await pg.focus("[data-act=load]"); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(150)
    busy = await pg.evaluate("(() => { const b = document.querySelector('[data-act=load]'); return [b && b.textContent, b && b.getAttribute('aria-busy'), document.activeElement === b]; })()")
    await pg.evaluate("for (let i = 0; i < 2; i++) document.querySelector('[data-act=load]').click()")  # impatient repeat clicks
    await pg.wait_for_timeout(2500)
    after = await pg.evaluate("[S.busyAct, document.querySelector('[data-act=load]')?.textContent]")
    check("Load says 'Loading…' at once, keeps keyboard focus, sends one request for three clicks, and is back once the server has answered",
          busy == ["Loading…", "true", True] and len(posts) == 1 and after == [None, "Load model"], f"{busy}, {len(posts)} request(s), {after}")
    await ctx.close()
    check("no page errors in the 2.0 review checks", not errors, str(errors[:2]))


async def review_final(browser):
    """Bugs found in the final 2.0 code review."""
    errors = []
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(PAGE); await pg.wait_for_timeout(400)

    # Generation throughput counts every token decoded since the last reading. Only tokens of a request running in both
    # reads were counted, so a request's first and last tokens were lost (the chart added up to 74–80% of the output, in the mock at a 2 s refresh).
    got = await pg.evaluate("""() => {
        const p = per("unit/gen-all"), t = Date.now() - 10000;
        const sl = (task, dec, busy, id = 0) => ({ id, id_task: task, is_processing: busy, n_prompt_tokens_processed: 100, next_token: [{ n_decoded: dec }] });
        slotRates(p, [sl(5, 40, true)], t);                        // a request generating
        const a = slotRates(p, [sl(5, 60, false)], t + 1000);      // it finished: its last 20 tokens
        const b = slotRates(p, [sl(9, 30, true)], t + 2000);       // a new one started: its first 30
        const c = slotRates(p, [sl(12, 50, false)], t + 3000);     // one that came and went: all 50
        const q = per("unit/gen-idle");                            // after idle polls that didn't read the slots:
        slotRates(q, [sl(5, 60, false), sl(6, 0, false, 1)], t);
        q.lastIdleT = t + 8000;
        const d = slotRates(q, [sl(9, 50, false), sl(11, 40, true, 1)], t + 10000); // a finished one may be in their counters already
        return [a.genRate, b.genRate, c.genRate, Number.isFinite(b.decodeSpeed) ? b.decodeSpeed : null, d.genRate]; }""")
    check("throughput counts a request's first and last tokens, and one that came and went; nothing twice after idle polls",
          got == [20, 30, 50, None, 20], str(got))
    # an idle model whose slots aren't read: requests that came and went between two polls count, from the counters (they read 0)
    got = await pg.evaluate("""() => {
        const p = per("unit/gen-counters"), t = Date.now() - 5000;
        const met = n => ({ requests_processing: 0, requests_deferred: 0, prompt_tokens_total: 0, tokens_predicted_total: n,
          tokens_predicted_seconds_total: n / 50, n_decode_total: n });
        derive(p, met(1000), t, IDLE_SLOTS);
        return derive(p, met(1120), t + 2000, IDLE_SLOTS).gen; }""")
    check("an idle model's throughput counts requests that came and went between polls", got == 60, str(got))
    await ctx.close()

    # a lost connection starts every model over: the server may come back as a new process (only the previous reading was dropped)
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e))); down = {"on": False}
    async def health(route):
        if down["on"]: return await route.abort()
        await route.continue_()
    await pg.route("**/health", health)
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000"); await pg.wait_for_timeout(3500)
    down["on"] = True; await pg.wait_for_timeout(1800)
    fresh = await pg.evaluate("""Object.values(S.per).length > 0 && Object.values(S.per).every(p => p.prev === null && p.slotsPrev === null
        && p.props === null && p.cacheTotals === null && !p.win.length && !Object.keys(p.pfAcc).length)""")
    down["on"] = False; await pg.wait_for_timeout(2500)
    back = await pg.evaluate("[S.conn.state, S.events.filter(e => e.msg.startsWith('Reconnected')).length]")
    check("a lost connection starts every model over, and reconnecting is logged once", fresh and back == ["up", 1], f"{fresh} {back}")
    await ctx.close()

    # a single-model server that reloads after the dashboard connected says it is loading (it said "Connected", with no data)
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e))); srv = {"loading": False}
    H = {"Access-Control-Allow-Origin": "*"}
    async def single(route):
        u = route.request.url.split("?")[0]
        if srv["loading"]: return await route.fulfill(status=503, json={"error": {"code": 503, "message": "Loading model"}}, headers=H)
        if u.endswith("/health"): return await route.fulfill(json={"status": "ok"}, headers=H)
        if u.endswith("/props"): return await route.fulfill(json={"total_slots": 1, "default_generation_settings": {"n_ctx": 4096}}, headers=H)
        if u.endswith("/models"): return await route.fulfill(json={"data": [{"id": "single.gguf"}]}, headers=H)
        if u.endswith("/metrics"): return await route.fulfill(headers=H, body="llamacpp:requests_processing 0\nllamacpp:requests_deferred 0\n"
            "llamacpp:prompt_tokens_total 10\nllamacpp:tokens_predicted_total 10\nllamacpp:n_decode_total 10\n")
        await route.fulfill(status=404, headers=H)
    await pg.route("http://127.0.0.1:8797/**", single)
    await pg.goto(f"{PAGE}?server=http://127.0.0.1:8797&interval=1000"); await pg.wait_for_timeout(2500)
    up = await pg.evaluate("[S.mode, S.conn.state]")
    srv["loading"] = True; await pg.wait_for_timeout(2000)
    st = await pg.evaluate("[S.conn.state, document.getElementById('connText').textContent, S.events.some(e => e.msg.includes('restarted'))]")
    check("a single-model server reloading after connect says it is loading, and its readings start over",
          up == ["single", "up"] and st == ["loading", "Server is loading its model…", True], f"{up} {st}")
    await ctx.close()

    # a reading's time is when /metrics is asked, not before a slow /props (every 30 s), which skewed two intervals' rates
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e))); asked = []
    target = "model=" + urllib.parse.quote(GEMMA, safe="")
    async def slow_props(route):
        await asyncio.sleep(1.5); await route.continue_()
    async def metrics_time(route):
        asked.append(time.time() * 1000); await route.continue_()
    await pg.route(lambda u: "/props?" in u and target in u, slow_props)
    await pg.route(lambda u: "/metrics?" in u and target in u, metrics_time)
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&model={GEMMA}"); await pg.wait_for_timeout(4000)
    first = await pg.evaluate(f"S.per[{json.dumps(GEMMA)}]?.series.t[0]")
    lag = round(asked[0] - first) if asked and first else None
    check("a reading is timed when /metrics is asked, not before a slow /props", lag is not None and abs(lag) < 500, f"{lag} ms")
    await ctx.close()
    check("no page errors in the final review checks", not errors, str(errors[:2]))


async def review_2_0_1(browser):
    """Bugs found in the 2.0.1 code review. Each JS check returns its error as text, so it fails rather than stops the run."""
    errors = []
    ctx = await browser.new_context(viewport={"width": 1500, "height": 1000}); pg = await ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    js = lambda body: pg.evaluate(f"async () => {{ try {{ {body} }} catch (e) {{ return 'error: ' + e.message; }} }}")

    # a link's refresh and window applied to that page, and were also saved, so they became the user's own for good
    await pg.goto(f"{PAGE}?server={MOCK}&interval=5000&window=300"); await pg.wait_for_timeout(1500)
    used = await pg.evaluate("[cfg.interval, cfg.window]")
    await pg.click("#themeBtn"); await pg.click("#themeBtn")  # anything that saves the settings
    saved = await pg.evaluate("(c => [c.interval, c.window])(JSON.parse(localStorage.getItem('llamascope.v1')))")
    await pg.goto(PAGE); await pg.wait_for_timeout(1500)
    after = await pg.evaluate("[cfg.interval, cfg.window]")
    check("a link's refresh and window apply to that page only; the saved ones are kept for the next visit",
          used == [5000, 300] and saved == [2000, 900] and after == [2000, 900], f"link {used}, saved {saved}, next visit {after}")

    # a reply asked for before a model's readings started over (a restart, a status change, an outage) became the
    # baseline of the next process, which could then show a false spike
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&model={GEMMA}"); await pg.wait_for_timeout(2500)
    await pg.click("#pauseBtn"); await pg.wait_for_timeout(1500)  # let a poll already under way finish
    late = await js(f"""const m = S.models.find(x => x.id === {json.dumps(GEMMA)}), p = S.per[m.id], real = api; let release;
        const held = new Promise(r => {{ release = r; }});
        api = async (path, o) => {{ const r = await real(path, o); if (path.startsWith("/metrics")) await held; return r; }};
        try {{
          const poll = pollModel(m, S.gen); await new Promise(r => setTimeout(r, 400));
          resetInstance(p); p.series.push(Date.now(), {{}});     // its readings start over while the reply is on its way
          const n = p.series.t.length; release(); await poll;
          return [p.prev === null, p.series.t.length === n];
        }} finally {{ api = real; }}""")
    check("a reply asked for before a model's readings started over is dropped, never the new process's first reading",
          late == [True, True], str(late))

    # the sidebar said "Busy" for the first seconds of every prompt, while the prompt couldn't be timed yet
    row = await js("""const m = { id: "org/unit-timing:Q4", status: { value: "loaded" } }, s = per(m.id).series;
        s.push(Date.now(), { gen: 0, prefill: NaN, pfUnknown: 1, busy: 1, capacity: 2 }); const r = railRow(m);
        return r.state + " | " + r.text.join(" · ");""")
    check("the sidebar says Reading prompt (with no speed) while a prompt is still being timed", row == "Reading prompt | 1 of 2 busy · Q4 · org", row)

    # the slots panel said "Waiting for slot information…" for a sleeping model, and "Server unreachable" while connecting
    slots = await js(f"""const keep = S.selected; selectModel({json.dumps(EMBED)}, false); const asleep = document.getElementById("slots").textContent;
        S.conn.state = "connecting"; renderSlots(); const connecting = document.getElementById("slots").textContent;
        S.conn.state = "up"; selectModel(keep, false); return [asleep, connecting];""")
    check("the slots panel says a sleeping model is asleep, and says Connecting… while connecting",
          isinstance(slots, list) and "asleep" in slots[0] and slots[1] == "Connecting…", str(slots))

    # "batched per decode step" kept the last busy stretch's figure while the model sat idle
    batch = await js("""const p = per("unit/batch"), t = Date.now() - 5000;
        const met = (dec, avg) => ({ requests_processing: 0, requests_deferred: 0, prompt_tokens_total: 0, tokens_predicted_total: 0,
          n_decode_total: dec, n_busy_slots_per_decode: avg });
        derive(p, met(100, 1), t); derive(p, met(200, 1.5), t + 1000); const busy = p.batch;
        derive(p, met(200, 1.5), t + 2000); return [busy, Number.isFinite(p.batch) ? p.batch : null];""")
    check("batch size per decode step is shown for intervals with decode calls only", batch == [2, None], str(batch))

    # the speculative summary began with a stray separator when the draft length wasn't known yet
    sub = await js("""const keep = S.selected, id = "org/unit-sub:Q4", p = per(id);
        p.slots = [{ id: 0, speculative: true }]; p.specNow = { len: 2.5, t: Date.now(), live: true };
        S.selected = id; renderSpec(); const text = document.querySelector("#specPos .spec-head > div:nth-of-type(2)").textContent.trim();
        S.selected = keep; renderAll(); return text;""")
    check("the speculative summary has no stray separator when the draft length is unknown", sub == "live estimate", sub)

    # zooming around an unknown pointer time (null: a chart not drawn yet) took it as 1970, so the view jumped 24 h back
    zoom = await js("""goLive(); const r = viewRange(); zoomBy(0.5, null); const v = S.view; goLive();
        return Math.round(Math.abs((v.t0 + v.t1) / 2 - (r.t0 + r.t1) / 2) / 1000);""")
    check("zooming without a pointer time zooms around the middle of the view", zoom == 0, f"center moved {zoom} s")

    # an idle poll and a slot read with the same time divided by zero (infinite throughput)
    inf = await js("""const p = per("unit/dt0"), t = Date.now() - 5000;
        const sl = (task, dec) => [{ id: 0, id_task: task, is_processing: true, n_prompt_tokens_processed: 10, next_token: [{ n_decoded: dec }] }];
        slotRates(p, sl(5, 10), t - 2000); p.lastIdleT = t; const r = slotRates(p, sl(6, 20), t);
        return r === null ? "none" : Number.isFinite(r.genRate) ? r.genRate : String(r.genRate);""")
    check("no infinite throughput from a zero-length interval", inf == "none" or isinstance(inf, (int, float)), str(inf))
    await ctx.close()

    # a server that never answered was reported as a lost connection
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(f"{PAGE}?server=http://127.0.0.1:9&interval=1000"); await pg.wait_for_timeout(2500)
    ev = await pg.evaluate("S.events.map(e => e.msg)")
    check("a server that never answered is reported as unreachable, not as a lost connection",
          any(e.startswith("Can't reach") for e in ev) and not any("Lost connection" in e for e in ev), str(ev[:3]))
    await ctx.close()

    # the mock: embeddinggemma had gemma 3's memory (2.5 GiB of weights) and image input; a bad POST body dropped the connection
    with urllib.request.urlopen(f"{MOCK}/models", timeout=5) as r:
        entry = next(m for m in json.loads(r.read())["data"] if m["id"] == EMBED)
    gib = sum(d["model"] for d in entry["memory"]["effective"]["devices"]) / 1024 ** 3
    try:
        urllib.request.urlopen(urllib.request.Request(f"{MOCK}/models/load", data=b"[1]", method="POST"), timeout=5); code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    except OSError as e:  # the connection was dropped
        code = type(e).__name__
    mods = entry["architecture"]["input_modalities"]
    check("mock: embeddinggemma has its own weights and no image input; a POST body that isn't a JSON object gets a 400",
          gib < 1 and mods == ["text"] and code == 400, f"{gib:.2f} GiB, {mods}, {code}")
    check("no page errors in the 2.0.1 review checks", not errors, str(errors[:2]))


async def review_2_0_3(browser):
    """Bugs found in the 2.0.3 code review. Each fails on 2.0.2. JS checks return their error as text, so they fail rather than stop the run."""
    errors = []
    ctx = await browser.new_context(viewport={"width": 1500, "height": 1000}); pg = await ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    js = lambda body: pg.evaluate(f"async () => {{ try {{ {body} }} catch (e) {{ return 'error: ' + e.message; }} }}")
    await pg.goto(PAGE); await pg.wait_for_timeout(400)  # not connected: these checks drive the code directly, with a stand-in server and clock
    stub = """const real = api, realNow = Date.now; let t = realNow() - 60000; Date.now = () => t;
        const restore = () => { api = real; Date.now = realNow; };"""

    # metrics turned off: prompt speed read 0 while a prompt was read, instead of blank and filled in once timed
    got = await js(stub + """const m = { id: "unit/no-metrics", status: { value: "loaded" } }, p = per(m.id); let proc = 0;
        api = async path => path.startsWith("/metrics") ? { ok: false, status: 501, data: null, error: "off" }
          : path.startsWith("/slots") ? { ok: true, status: 200, data: [{ id: 0, id_task: 7, is_processing: true, n_prompt_tokens_processed: proc, next_token: [{ n_decoded: 0 }] }] }
          : { ok: true, status: 200, data: { total_slots: 1 } };
        try { for (let k = 0; k < 9; k++) { proc = 768 * k; await pollModel(m, S.gen); t += 1000; } } finally { restore(); }
        return p.series.v.prefill.map((v, i) => [Number.isFinite(v) ? Math.round(v) : null, p.series.v.pfUnknown[i] || 0]);""")
    check("metrics off: a prompt's speed is blank while it can't be timed and filled in once it is, never 0",
          got == [[768, 3]] * 4 + [[768, 0]] * 4, str(got))

    # a /props read that keeps failing was tried again on every poll (twice the requests)
    got = await js(stub + """const m = { id: "unit/props-fail", status: { value: "loaded" } }; let props = 0;
        api = async path => { if (path.startsWith("/props")) props++; return { ok: false, status: 500, data: null, error: "HTTP 500" }; };
        try { for (let k = 0; k < 4; k++) { await pollModel(m, S.gen); t += 1000; } } finally { restore(); }
        return props;""")
    check("a failing /props is tried again after a pause, not on every poll", got == 1, f"{got} /props reads in 4 polls")

    # a prompt read through a long silence (a frozen tab) kept its line fit, whose earlier points no longer lined up: far too slow
    got = await js("""const p = per("unit/pf-silence"), t0 = Date.now() - 300000, out = [];
        const sl = proc => [{ id: 0, id_task: 9, is_processing: true, n_prompt_tokens_processed: proc, next_token: [{ n_decoded: 0 }] }];
        for (let k = 0; k <= 6; k++) slotRates(p, sl(768 * k), t0 + k * 1000);   // 768 tok/s, timed
        const g = 126; slotRates(p, sl(768 * g), t0 + g * 1000);                   // 120 s unseen, still reading
        for (let k = g + 1; k <= g + 6; k++) { const r = slotRates(p, sl(768 * k), t0 + k * 1000); out.push(Number.isFinite(r?.prefillRate) ? Math.round(r.prefillRate) : null); }
        return out;""")
    check("a prompt read through a long silence is timed afresh (no speed until 4 new batches, then the real 768)",
          got == [None, None, None, None, 768, 768], str(got))

    # a model removed from the server while asleep kept an open asleep band
    got = await js("""updateModels([{ id: "unit/asleep", status: { value: "sleeping" } }]); updateModels([]);
        const s = S.sleep["unit/asleep"]; return !!s && s.length === 1 && s[0][1] !== null;""")
    check("a model removed while asleep has its asleep period closed", got is True, str(got))

    # Concurrency labelled slot counts 0.63, 1.25, 1.88
    got = await js("""const keep = S.selected, id = "unit/axis", p = per(id); p.props = { total_slots: 2 };
        p.series.push(Date.now() - 1000, { busy: 1, deferred: 0, capacity: 2 }); S.selected = id;
        const c = CHARTS.find(x => x.host.id === "ch-conc"), ctx = c.ctx, o = ctx.fillText, labels = [];
        ctx.fillText = function (s, x, y) { if (this.textAlign === "right") labels.push(s); return o.call(this, s, x, y); };
        try { c.draw(); } finally { ctx.fillText = o; S.selected = keep; } return labels;""")
    check("the Concurrency axis steps in whole slots", got == ["0", "1", "2", "3"], str(got))

    # while one model loads or unloads, another model's button looked ready but ignored the click
    got = await js("""const keep = [S.mode, S.models, S.selected, S.busyAct];
        S.mode = "router"; S.models = [{ id: "a/one", status: { value: "loaded" } }, { id: "b/two", status: { value: "unloaded" } }];
        S.busyAct = { id: "a/one", act: "unload", doneAt: 0 }; S.selected = "b/two"; renderHero();
        const b = document.querySelector("#heroActions button"), out = [b.textContent, b.disabled, b.title];
        [S.mode, S.models, S.selected, S.busyAct] = keep; renderAll(); return out;""")
    check("while another model loads or unloads, a button that can't act now is disabled and says why",
          got == ["Load model", True, "Waiting for one to unload"], str(got))

    # metrics off: the slots note said slot detail refreshes only while busy, so the model could sleep (it is read every poll)
    got = await js("""const keep = [S.models, S.selected, S.conn.state, S.baseUrl], id = "unit/slots-note", p = per(id);
        S.baseUrl = "http://127.0.0.1:8797"; S.conn.state = "up"; S.models = [{ id, status: { value: "loaded" } }]; S.selected = id;
        p.caps.metrics = false; p.caps.slots = true; p.slots = [{ id: 0, n_ctx: 100, is_processing: false }];
        renderSlots(); const note = document.getElementById("slotsNote").textContent;
        [S.models, S.selected, S.conn.state, S.baseUrl] = keep; renderAll(); return note;""")
    check("metrics off: the slots note says slot detail is read on every update and keeps the model awake",
          got.startswith("Without metrics") and "from going to sleep" in got, got)

    # an error reply whose error is plain text (some proxies) showed as "HTTP 500"; and a timeout still reads "timed out"
    async def odd(route):
        if route.request.url.endswith("/slow"): await asyncio.sleep(1.5)
        try: await route.fulfill(status=500, json={"error": "quota exceeded"}, headers={"Access-Control-Allow-Origin": "*"})
        except Exception: pass  # the page gave up on /slow already

    await pg.route("http://127.0.0.1:8797/**", odd)
    got = await js("""S.baseUrl = "http://127.0.0.1:8797"; try { return [(await api("/x")).error, (await api("/slow", { timeout: 300 })).error]; }
        finally { S.baseUrl = ""; }""")
    check("an error given as plain text is shown as is; a timeout reads 'timed out'", got == ["quota exceeded", "timed out"], str(got))
    await ctx.close()

    # after an outage the server's mode and build were never read again (an upgrade kept the old build); a /models that
    # failed was ignored without a word
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e)))
    srv = {"down": False, "build": "b1", "models_fail": False}; H = {"Access-Control-Allow-Origin": "*"}
    async def single(route):
        u = route.request.url.split("?")[0]
        if u.endswith("/health"): return await (route.abort() if srv["down"] else route.fulfill(json={"status": "ok"}, headers=H))
        if u.endswith("/props"): return await route.fulfill(json={"total_slots": 1, "default_generation_settings": {"n_ctx": 4096}, "build_info": srv["build"]}, headers=H)
        if u.endswith("/models"):
            if srv["models_fail"]: return await route.fulfill(status=500, json={"error": {"code": 500, "message": "boom"}}, headers=H)
            return await route.fulfill(json={"data": [{"id": "single.gguf"}]}, headers=H)
        if u.endswith("/metrics"): return await route.fulfill(headers=H, body="llamacpp:requests_processing 0\nllamacpp:requests_deferred 0\n"
            "llamacpp:prompt_tokens_total 10\nllamacpp:tokens_predicted_total 10\nllamacpp:n_decode_total 10\n")
        await route.fulfill(status=404, headers=H)
    await pg.route("http://127.0.0.1:8797/**", single)
    await pg.goto(f"{PAGE}?server=http://127.0.0.1:8797&interval=1000"); await pg.wait_for_timeout(2000)
    connected = "(() => S.events.filter(e => e.msg.startsWith('Connected to')).length)()"
    for build in ("b1", "b2"):  # back with the same build, then upgraded
        srv["down"] = True; await pg.wait_for_timeout(1800)
        srv["build"], srv["down"] = build, False; await pg.wait_for_timeout(2200)
        if build == "b1": same = await pg.evaluate(connected)
    got = await pg.evaluate(f"[{connected}, document.getElementById('railFoot').textContent.includes('build b2'), S.conn.state]")
    check("back after an outage, the server's mode and build are read again (logged only when they changed)",
          same == 1 and got == [2, True, "up"], f"after same build: {same}; after upgrade: {got}")
    srv["models_fail"] = True; await pg.wait_for_timeout(1800)
    ev = await pg.evaluate("S.events.map(e => e.msg)")
    check("a /models reply that fails is reported", any("model list (boom)" in e for e in ev), str(ev[:3]))
    await ctx.close()

    # two slow models at once: their warnings alternated, which beat the repeat filter, so Events filled at two lines a second
    mock = mock_client(MOCK)
    ctx = await browser.new_context(); pg = await ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&model={GEMMA}"); await pg.wait_for_timeout(2500)
    for m in (GEMMA, QWEN): mock("/_mock/stall", {"model": m, "seconds": 7, "for": 9})
    await pg.wait_for_timeout(9500)
    slow = await pg.evaluate("S.events.filter(e => e.msg.includes('slow to answer')).map(e => e.msg)")
    check("two slow models are each named once a minute, not on every refresh",
          len(slow) == 2 and any("gemma-3-4b-it" in e for e in slow) and any("Qwen3-30B" in e for e in slow), f"{len(slow)} events: {slow[:4]}")
    await pg.wait_for_timeout(7500)  # let the stalled replies come back

    # Unload: llama.cpp keeps an unloading model "loaded" until its process exits; the button offered Unload again meanwhile
    pg.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
    cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "*"}
    async def accepted(route):  # the server says yes, and the model keeps running (still exiting)
        if route.request.method == "OPTIONS": return await route.fulfill(status=204, headers=cors)
        await route.fulfill(json={"success": True}, headers=cors)
    await pg.route("**/models/unload", accepted)
    await pg.click("[data-act=unload]"); await pg.wait_for_timeout(3000)
    held = await pg.evaluate("(b => [b?.textContent, b?.getAttribute('aria-busy')])(document.querySelector('#heroActions button'))")
    await pg.unroute("**/models/unload")
    await pg.evaluate("S.busyAct = null; renderAll();")
    await pg.click("[data-act=unload]"); await pg.wait_for_timeout(3000)  # a real unload: the mock's process exits after 0.5 s
    done = await pg.evaluate("[S.busyAct, document.querySelector('#heroActions button')?.textContent]")
    check("Unload says 'Unloading…' until the model has stopped running, then offers Load",
          held == ["Unloading…", "true"] and done == [None, "Load model"], f"while exiting {held}, after {done}")
    await ctx.close()
    check("no page errors in the 2.0.3 review checks", not errors, str(errors[:2]))


async def review_2_0_4(browser):
    """Bugs found after 2.0.3. Each fails on 2.0.3."""
    errors = []
    ctx = await browser.new_context(viewport={"width": 1500, "height": 1000}); pg = await ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(f"{PAGE}?server={MOCK}&interval=1000&model={QWEN}"); await pg.wait_for_timeout(2500)
    chips = "document.getElementById('heroChips').innerText.replace(/\\s+/g, ' ').trim()"

    # "trained context" came from /models' context_length, which llama.cpp gives as the slot context: both chips showed
    # the same number. The trained context is meta.n_ctx_train, reported while the model runs.
    loaded = await pg.evaluate(chips)
    details = await pg.evaluate("[...document.querySelectorAll('#details dt')].map(dt => dt.textContent + ': ' + dt.nextElementSibling.textContent).join('; ')")
    await pg.evaluate(f"selectModel({LLAMA!r})"); await pg.wait_for_timeout(300)
    unloaded = await pg.evaluate(chips)
    check("a loaded model shows its slot context and its trained context, each from its own field",
          "32.8k context per slot" in loaded and "262.1k trained context" in loaded
          and "Slots: 2 × 32,768 tokens" in details and "Trained context: 262,144 tokens" in details,
          f"{loaded!r}; details: {details[:240]!r}")
    check("a model that isn't running shows the slot context it will run with, and no trained context (llama.cpp doesn't report it)",
          "8,192 context per slot" in unloaded and "trained" not in unloaded, repr(unloaded))
    await ctx.close()
    check("no page errors in the 2.0.4 review checks", not errors, str(errors[:2]))


if __name__ == "__main__":
    start("-m", "http.server", "8790", "--bind", "127.0.0.1")
    start("tools/mock_server.py", "--port", "8791")
    start("tools/mock_server.py", "--port", "8792", "--no-metrics")
    start("tests/hostile_server.py", "8793")
    start("tools/mock_server.py", "--port", "8795", "--quiet", "--long-prompt-every", "60")
    start("tools/mock_server.py", "--port", "8796", "--quiet", "--long-prompt-every", "120", "--prefill-tps", "480")
    start("tools/mock_server.py", "--port", "8794")   # stopped mid-test to simulate an outage
    time.sleep(1.5)
    try:
        asyncio.run(main())
    finally:
        stop()
    finish()
