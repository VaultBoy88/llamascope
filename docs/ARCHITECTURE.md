# Architecture

## Constraints (keep these unless there's a strong reason)

1. **One file.** `llamascope.html` is the product. Anyone can download it, open it, or
   drop it on any static host. No build step, no package manager.
2. **Zero dependencies, zero third-party requests.** No CDN fonts, no chart
   library, no analytics. The page talks only to the llama.cpp server you enter.
   It works offline on a LAN.
3. **Read-only by default.** The dashboard must never change server state as a
   side effect of looking (see `METRICS.md` §3). Actions are explicit buttons.
4. **Evergreen browsers only.** ES2022, `fetch`, `AbortController`,
   `ResizeObserver`, `<dialog>`, CSS `color-mix()`.

If the file outgrows one person's head (~3k lines), split into ES modules under
`src/` with a tiny script that inlines them into `llamascope.html` for releases.
Keep the single-file artifact as the distribution format.

## Code map (search `§` in `llamascope.html`)

| Section | Responsibility |
|---|---|
| §1 config & persistence | defaults, refresh and window choices (`INTERVALS`, `WINDOWS`, read from the Refresh and Window menus, the one list of each), `localStorage` (versioned key `llamascope.v1`), URL params |
| §2 API client | `api()` with timeout (`AbortSignal.timeout`, which a background tab doesn't hold back) and bearer auth; `mq()` builds `?model=…&autoload=false` |
| §3 Prometheus parser | text exposition → `{name: value, _labeled: {...}}`, prefix stripped |
| §4 ring buffer | `Series`: parallel arrays, 24 h retention, `latest()` / `current(f)` (the newest reading, if recent) and `stats()`; `COLUMNS` names every field and its CSV column; `NO_SERIES` stands in for a model never read |
| §5 metrics engine | `derive()` (counters → rates), `slotRates()` (live per-slot speed), `statusOf()` |
| §6 charts | `TimeChart`: canvas, DPR-aware, gaps on missing data, synced crosshair, tooltip; `yScale()` (counts step in whole numbers) |
| §7 rendering | one `render*()` per region, all idempotent, all escape server strings |
| §8 polling | `tick()` loop on the worker clock (`later()`, never overlaps), generation counter to drop stale responses after reconnect; `pollModel()` per model, `slotRow()` for a server without metrics |

## Data flow per tick

```
/health ──► conn state, RTT
   │ ok
/props (on connecting, and again when the server is back) ──► router or single-model mode, build
/models ──► rail, status-change events, new-instance checks, auto-selection (a failed read is logged; the last list stays)
   │ for every model with status "loaded", in parallel (whichever is on screen)
/props?model (every 30 s; 5 s after a failed read) ──► slots, n_ctx
/metrics?model ──► counters ──┐   (a failed read ends this model's poll: no /slots, no row)
/slots?model (only if busy) ──┴─► derive() ──► that model's Series.push()
                                  (metrics off: /slots every poll ──► slotRow())
                                                       │ all done
                                                 renderAll() draws the model on screen
```

## Selection rules

- On connect: `?model=` from the URL if present, otherwise the first model with
  status `loaded`, otherwise the first running, loading, or listed model.
- A model the user clicks stays selected even if it unloads.
- An auto-selected model is replaced by the first loaded one if it stops running.
- Only the user's pick goes in the link (`?model=`). An automatic pick doesn't, so after a reload
  it still follows the first loaded model.
- Selecting only changes what is drawn: every loaded model is collected anyway, so it sends no requests.

## State

Everything lives in the `S` object, with every field declared up front. Per-model state
(`per(id)`) holds its id, the ring buffer, the previous scrape, the last slots read and capability
flags. Everything learned from one process is set in one place, `resetInstance()`, so a new
process starts clean; `breakLine()` does that and breaks the chart lines, and `newInstance()` also
logs a restart. Only polling creates per-model state: render functions read `S.per`
(`selectedState()`), and read `NO_SERIES` for a model that was never read. Every loaded
model is collected, so switching shows a model's full history at once; selection
only decides what is drawn. History is dropped on reconnect. One model's failed
poll is logged and doesn't stop the others.

## Instances

A model's readings only ever come from one process at a time. Rates compare two
readings, so both must come from the same process. A new instance is assumed, and
`resetInstance()` forgets the previous reading, slots and props, when:

- the model's status changes (loaded → unloaded → loading → loaded, sleeping, …);
- its `--port` in `status.args` changes while it stays running. The router gives
  every load a new port, so this catches a quick reload that happened between two
  polls (`newInstance()`: event plus a gap in the history);
- any counter goes back (a restart on the same port). Also `newInstance()`;
- the connection is lost (the server may come back as a new process), or a single-model
  server starts loading its model again.

Separately, readings more than `maxRateSpanMs()` apart (90 s, or three refresh
intervals if longer) give no rate: the next reading becomes the new baseline, and a prompt
read through the silence starts its line fit over (`METRICS.md` §3).
`tests/instances.py` covers these cases against the mock's `/_mock/restart`.

The server itself (`/props`: router or single mode, build) is read on connecting and again
whenever it is back from an outage or a reload, since it may have been upgraded or restarted in
the other mode. Events say so only when the mode or build changed.

## Single-model servers

If `/props` has no `role: "router"`, the dashboard runs in single mode: no
`?model=` parameter, `/models` gives one entry, status is assumed loaded. While a
single-model server loads its model, `/health` answers 503: the connection status says
"Server is loading its model…", not "Unreachable" (nor "Connected" with empty charts, when it
reloads after the dashboard connected). A server that was answering and starts loading again is
a new process, so every model's readings start over (`newInstance()`).

## Design rules

- **One button style, everywhere:** `.btn`, the style of the Unload button: neutral fill
  (`--panel-2`), 1 px `--line` border, 6 px corners, 32 px tall; the border brightens on
  hover; pressed, the fill shifts to `--line` and the button sinks 1 px. Fields (`.field`) and the
  connection status in the top bar use the same box (fill, border, corners, height). Icon-only buttons add
  `.icon` (square), nothing else. Don't add filled-accent, borderless or other button
  variants, including for primary actions.
- **A click is always answered at once.** An action that waits on the server says so on its own
  button ("Loading…", `aria-busy`, `aria-disabled`, still focusable) and ignores further clicks
  until the result shows (`actionShown()`). Load: a `/models` reply asked for after the server
  answered (the router marks the model "loading" before it answers). Unload: the model no longer
  runs; llama.cpp keeps an unloading model "loaded" until its process exits, so the first reply
  after the answer still shows it running (at most 30 s). Meanwhile every other action button is
  `disabled` with a title that says what it waits for: a button that looks ready never ignores a click.

## Rendering rules

- Regions are written with `setHtml()`, which skips the DOM write when the markup
  is unchanged. Never assign `innerHTML` directly in a render function: rebuilding
  a button on every poll loses clicks and keyboard focus.
- Tiles, legends, the sidebar and the slot lanes show the **latest poll**, and only while it is
  recent (`Series.latest()`: within 3 refreshes, at least 10 s), never the last good value. A gap
  (outage, model unloaded, a model that stopped answering) must read as "—" everywhere at once.
  An outage adds one empty row to every history when it starts, so lines break there, and every
  model starts over (`resetInstance()`).
- A loaded model's sidebar row never changes size while it works. Its state next to
  the name has a slot as wide as the longest value (a hidden "Reading prompt" sizes
  it in the reader's font), and the line under the name is one line that ends in
  "…". Rows of other models have no slot, so names get the full width; a row may
  change size only when its model loads or unloads. State and readings are written into the existing row (`railRow()`) after
  `setHtml()`, so polling never rebuilds the buttons.
- Numbers that change every poll inside a rebuilt-on-change region (the sidebar's
  live readout) are written into existing elements after `setHtml()`, compared with
  the last value written, so the surrounding buttons survive.
- Asleep periods (`S.sleep`, from `/models` status) are drawn as a hatched band
  behind the series. "Asleep" and "no data" must look different.

## History and zoom

- Each model's `Series` keeps 24 h (`RETENTION_SEC`) in memory, trimmed in ~5-minute
  batches. About 17 MB per model per day at 1 s polling, 8.5 MB at the default 2 s (19 arrays of
  doubles; measured in Chromium). Nothing is persisted.
- `viewRange()` is the single source of the visible time range: live (last
  `cfg.window`, sliding) or zoomed (`S.view`, fixed). Charts, tiles and the toolbar all
  read it. `setView()` clamps to the last 24 h and a minimum span of 30 s.
- Charts draw only samples in view (binary search). Above ~2 samples per pixel they
  group samples into clock-aligned buckets (`BUCKETS_S`): min–max band plus average line.
  Buckets must be aligned to absolute time, never to pixels: pixel columns slide with
  the live window, and re-grouping on every redraw makes the line wobble.
  Missing polls stay gaps. A gap is more than 3.5 polls (at least 8 s) without a sample,
  judged by each sample's own refresh interval (`Series.iv`), never the current one.
- The y axis has 4 steps from 0 to a round maximum (`yScale()`). A chart of counts (`whole`:
  Concurrency) steps in whole numbers instead: one gridline per unit up to 5, else 4 or 5 steps.
- In dense views the hover tooltip describes the bucket under the pointer (span, average,
  range), so it always matches what the line shows.
- Use `Series.clear()` to empty a history; it keeps the parallel arrays in step.
- History is only appended to, with one exception: prompt-speed readings left blank while a prompt
  couldn't be timed yet are filled in once it is (`fillPromptBlanks()`, see `METRICS.md` §3).

## Robustness rules

- `renderAll()` runs each part of the page through `guard()`: an error is logged to the
  console, reported once in Events, and never stops the other parts. `tick()` schedules the
  next poll before rendering, so nothing in rendering can stop polling.
- Treat every server field as untrusted in type, not just content: `int()` for numbers,
  `arr()` for lists, `esc()` for strings. `tests/hostile_server.py` checks content.
- Saved settings go through `sanitize()`: each field is kept only if valid. A link's `?interval=`
  and `?window=` apply to that page only (`linkOverride`: never saved, so one link can't change the
  user's own settings) until the user picks another value, which then replaces them in the URL and
  in the saved settings (`choose()`).
- `/models` entries without a string `id` are skipped; one bad entry never stops the others.
- Displayed numbers go through `fmtNum()` / `nf()` (the reader's locale), times through the formatters in
  `DTF` (made once; `toLocale*String()` builds a new one on every call). CSV export stays locale-independent.

## Concurrency

- Poll timing comes from a tiny Web Worker built from a Blob (works from `file://`):
  `later(fn, ms)` / `cancel(h)`. Hidden pages' own timers are throttled (Chrome wakes them
  on whole seconds at best, so a 1 s refresh became 2 s; under load or after long
  hiding, much worse). The worker only keeps time; the page does the polling. If the
  worker can't start or fails, page timers take over. A late timer alone isn't a failure
  (after a laptop sleep or a frozen tab every timer is late, the page's own too): the
  watchdog pings the worker and falls back only if the ping goes unanswered for 2 s.
  `tests/background.py` measures this in a real background tab.
- One poll at a time (`S.ticking`). `kick()` during a poll sets `kickPending`.
- Within a tick every loaded model is polled in parallel. The tick waits for them up
  to one interval; a model still waiting (`p.inflight`) is skipped next time rather
  than asked twice, so one hung instance can't stall the rest. The next tick starts one
  interval after the last one started. `Series.push()` refuses a time that isn't newer
  than its last reading, so a late reply can't land out of order. Events names a model whose poll
  has waited more than 5 s at most once a minute per model (`p.slowAt`), however many are slow at
  once: `logEvent()` only drops a repeat of the latest event, which alternating models never are.
- Every request carries the connection generation (`gen`). After a reconnect,
  replies for the old connection come back as `STALE` and are dropped.
- Every per-model reset (`resetInstance()`) bumps that model's `epoch`. A poll checks it after each
  reply and stops if it changed: a reply asked for before a restart, a status change or a lost
  connection may describe the old process, and must never become the new one's first reading.

## Security notes

- Every server value that reaches HTML goes through `esc()` (strings) or `int()`
  (numbers). `tests/hostile_server.py` returns markup in every field to check this.
- The API key lives in memory for the session; it's saved to `localStorage`
  only if the user ticks "Remember". Never put it in the URL. A key entered before any
  server is chosen is kept for the first server connected to.
- The dashboard sends `Authorization` only to the server URL the user entered.
