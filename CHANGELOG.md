# Changelog

## 2.0.4 — 2026-12-20
- "Trained context" showed the slot context, so it always matched "context per slot". It was read from `/models`'
  `context_length`, which llama.cpp gives as the slot context (the window a request can use), not the trained one. The
  trained context now comes from `meta.n_ctx_train`, the GGUF's own figure, which llama.cpp reports while the model's
  process runs (loaded, loading or sleeping). A model that isn't running shows no trained context, since llama.cpp
  doesn't report it then. It does show the slot context it will run with, from `context_length`.
- Model details has a "Trained context" row. There and in "Slots", context sizes are exact (32,768 tokens, not 32.8k),
  so the two compare at a glance.
- The mock server reports both as llama.cpp does: `context_length` is the slot context, the trained context is only in a
  running model's `meta`, and `--ctx-size` in its launch arguments is the total (slots × slot context). It had set
  `context_length` to the trained context, the dashboard's mistake, which is why no test caught it.
- 2 new checks in `tests/regressions.py` (`review_2_0_4`), each failing on 2.0.3.

## 2.0.3 — 2026-12-19
Full code review of 2.0.2: bug fixes, cleanup and two speedups. What is collected and how each number is computed are
unchanged, apart from the fixes below.

**Fixes**
- Unload went back to "Unload" as soon as the server answered, while the model was still stopping: llama.cpp keeps an
  unloading model "loaded" until its process exits, which can take seconds for a large one, and a second click got
  "model is not running". The button now says "Unloading…" until the model no longer runs (at most 30 s).
- While one model loaded or unloaded, the other models' Load and Unload buttons looked ready but ignored the click.
  They are disabled now, with a tooltip that says what they wait for.
- After an outage the server's mode and build were never read again: a server that was upgraded kept its old build in
  the sidebar footer, and one restarted in the other mode was still polled the old way, so no model was read. Both are
  read again whenever the server is back; Events says so when either changed.
- A `/models` read that failed (timeout, server error) was ignored without a word while the status said Connected. It is
  in Events now, and the last list stays.
- Two slow models at once filled Events at two lines a second: their warnings alternated, which beat the filter that
  drops repeats. Each model is named at most once a minute.
- A prompt still being read after a long silence (a frozen tab, a sleeping laptop) kept its line fit, whose earlier
  points no longer lined up: 19–34 tok/s in a test of a prompt read at 768. The fit starts over now.
- Without `--metrics`: prompt speed read 0 while a prompt was read; it is blank now and filled in once timed, as with
  metrics. The time-per-token tile said "shows while generating" under a value, and the prompt tile never gave its
  "per 1k tokens" figure. The note under the slots said slot detail is read only while busy, so the model could sleep;
  without metrics it is read on every update, and the note says so.
- A per-model `/props` read that kept failing was tried again on every poll, doubling the requests. It waits 5 s now.
- A model removed from the server while asleep kept an open "Asleep" band.
- The Concurrency axis labelled slot counts 0.63, 1.25, 1.88. Counts step in whole numbers now.
- An error reply whose error is plain text (`{"error": "…"}`, as some proxies send) showed as "HTTP 500". Its text is
  shown now.

**Speed**
- Requests time out through `AbortSignal.timeout()` instead of a page timer, which a background tab can hold back.
- The connection status went over the whole health history twice on every redraw to count the checks and average the
  last five (86,400 entries at a 24 h window and 1 s refresh). One pass from the newest does both.

**Cleanup (no change in behaviour)**
- The refresh and window choices are read from the Refresh and Window menus, the one list of each (the script had a
  second copy).
- `api()` has no controller and timer of its own. The chart's gap test drops its own record of the previous sample. The
  prompt cache reuse tile works out its value one way, live or zoomed. A tick starts its models' polls in one loop.
- `slotRow()` makes the reading of a server without metrics (it was inline in `pollModel()`).
- Removed an element ID nothing used (`main`) and a shadowed variable.

**Tests**
- 12 new checks in `tests/regressions.py` (`review_2_0_3`) cover the fixes above, each failing on 2.0.2, plus one for
  page errors. One also checks that a timeout still reads "timed out" after the `api()` change.

## 2.0.2 — 2026-12-19
- The connection status in the top bar ("Connected · 3 ms") has the same box as the controls next to it: 32 px
  tall with 6 px corners and text at the same size, instead of a smaller pill (28 px, round ends, 12.5 px text).
  A new check in `tests/regressions.py` keeps it in line with the top bar's buttons and fields.

## 2.0.1 — 2026-12-14
Full code review of 2.0.0 before release: bug fixes, cleanup and two speedups. What is collected and how each number is
computed are unchanged, apart from the fixes below.

**Fixes**
- A reply that came back after its model's readings had started over (a restart, a status change, a lost connection)
  became the new process's first reading, so the next rate compared two processes and could spike. Every reset now
  bumps the model's `epoch`, and a poll that sees it change drops what it read.
- A link's `?interval=` and `?window=` were saved as the user's own settings the first time anything was saved
  (connecting saves the server list), so opening one shared link changed the refresh and window for good. They now
  apply to that page only; a value the user picks still replaces them.
- Zooming with no pointer time (a chart not drawn yet) took the time as 1970, and the view jumped 24 h back. It now
  zooms around the middle of the view.
- The sidebar said "Busy" for the first seconds of every prompt, while it couldn't be timed yet, and the slot lanes
  said "Reading prompt". Both say "Reading prompt" now, with the speed once it is measured.
- "Batched per decode step" kept the last busy stretch's figure while the model sat idle or had stopped answering.
  It shows only for a current reading with decode calls; otherwise the tile shows average busy slots.
- The slots panel said "Server unreachable" while connecting and while a single-model server loaded its model, and
  "Slot detail appears when the model is loaded" for a sleeping model. Each now says what is going on; the charts say
  "Connecting…" while connecting.
- A server that never answered was logged as "Lost connection to …". It now says "Can't reach …".
- The speculative decoding summary started with a stray "·" when the draft length wasn't known yet.
- An idle poll and a slot read with the same time would have divided by zero (infinite throughput). Such an
  interval now gives no rate.

**Speed**
- Times are formatted with formatters made once. `toLocaleTimeString()` and its relatives build a new one on every
  call, about 40× slower (56 µs against 1.5 µs in Chromium): every chart frame formats its axis labels, and every new
  event re-renders up to 120 log lines with two formats each (with a full log: 8.2 ms per event before, 1.1 ms now).
- The once-a-second redraw that keeps the live time axis moving is skipped when a poll has just drawn. At a 1 s refresh
  every chart was drawn twice a second.

**Cleanup (no change in behaviour)**
- `derive(p, metrics, t, slots)` takes the metrics directly, and per-model state knows its own id, so the model id
  no longer threads through `derive()` and `newInstance()`.
- `breakLine()` starts a model's readings over after a gap; status changes, restarts and lost connections each had
  their own copy.
- Charts and render functions read an empty history (`NO_SERIES`) for a model never read instead of checking at each
  use, and `Series.current(f)` gives the latest reading's field while it is current (three copies of that rule).
- `api()` parses a reply in one place. `statusOf()` takes the slot count instead of an options object. One helper each
  for status labels, looking up a model, and a refresh or window the user picks (`choose()`).
- The pause button holds both icons and CSS shows the right one; the script had its own copy of both. Static inline
  styles moved to CSS: the status dot in the header chip, the cache swatch in the Slots legend, the memory legend and
  totals, the empty Events message. Two pairs of identical hover rules merged into one each.
- Events name a chart that fails to draw ("Generation throughput chart"), not "chart 1".

**Mock server**
- embeddinggemma reported gemma 3's memory (2.5 GiB of weights instead of 0.33) and image input: its id contains
  "gemma", and "gemma-3" (in "gemma-300M"), which were matched first.
- The list of `/metrics` request times kept for timing tests grew without bound on a long-running mock. It keeps
  the last 10 minutes.
- A POST body that isn't a JSON object gets a 400 instead of a dropped connection. `--no-slots` and
  `--load-seconds` have help text.

**Tests**
- 10 new checks in `tests/regressions.py` (`review_2_0_1`) cover the fixes above, the mock's included. Each fails on 2.0.0.
- `tests/harness.py` holds what the four suites shared by copying: the mock's model ids, helper processes, `check()`
  and the summary. The regression suite's copy of `check()` had drifted: a failed check that returned `None` or `[]`
  crashed the summary instead of counting as a failure.
- The restart checks in `tests/instances.py` failed now and then: a reading of the old process, taken in the few
  milliseconds between the test's timestamp and the restart, was taken for the new process's first. They now look
  for the break and the reading after it.

## 2.0.0 — not released (reviewed and released as 2.0.1)
Every loaded model is now collected all the time, whichever one is on screen.

**Checked against a real server's log**
- The Prompt processing chart now shows prompt speed as llama.cpp's log reports it, and
  never a guessed value. llama.cpp reads a prompt in whole batches (`--ubatch-size`, e.g. 768
  tokens), and a batch can take longer than one refresh, so per-refresh rates swung (768 /
  1,536, or 0 / 770) and spiked at the start and end of each prompt.
  - While a prompt is read: the slope of a line fitted through its batch finish times, once 4
    batches are in. The readings before that are filled in with the speed once it is measured
    (an average over a span that covers them), and settle on the server's own figure when the
    prompt finishes, so the line runs through the whole prompt like the Generation line. Tokens read
    before the prompt was first seen are left out, since when they were read is unknown.
  - When a prompt finishes, and for prompts that come and go between refreshes: the server's
    own measure, Δ`prompt_tokens_total` ÷ Δ`prompt_seconds_total` (the log's "prompt eval time").
    If the rounded counter can't time a prompt that short, the point is blank ("prompt too
    short to time").
  - The chart no longer adds up to the number of prompt tokens read; the CSV's
    `prompt_tokens` column and the cache reuse tile come straight from the counters. A new CSV
    column, `prompt_speed_unknown`, marks blank points (1 = timing, 2 = too short) and points filled
    in once the prompt was timed (3).
- Tokens per step shows two decimals ("2.97 tok/step"), as llama.cpp's "mean len" does.
- New window choice: 1 minute, for watching single requests closely. The − / + buttons and
  keys step down to it as well.
- Prompt cache reuse follows the zoom like the other tiles (it reported the last 2 minutes from
  now). Each refresh's prompt and cached token counts are kept, and in the CSV.

**Collection**
- Every model with status "loaded" is read on every refresh, in parallel. Switching models shows
  its full history at once, and a model loaded while the dashboard is open is collected from its
  first reading. Sleeping, loading and unloaded models still get no requests, and reading
  `/metrics` doesn't keep a model awake or change which model `--models-max` evicts (both checked
  in the llama.cpp source). Cost: one or two small requests per loaded model per refresh.
- A dashboard in a background tab keeps collecting at the refresh interval. Poll timing runs in
  a small Web Worker, which browsers don't throttle like page timers (measured in Chromium: a
  background tab at a 1 s refresh read every 2 s before, every 1 s now). Works when the file is
  opened from disk; falls back to page timers where workers aren't available or stop answering.
  A background tab collects but doesn't draw; it draws when shown again.
- One hung model no longer holds up the others: a refresh waits for the models at most one
  interval, a model whose last poll is still waiting isn't asked again, and Events names a model
  that takes more than 5 s to answer. Refreshes are timed from the start of the previous one.

**Correct data through restarts**
- A model restart between two polls is now noticed. The router starts every instance on a new
  port, so a new `--port` in the model's launch arguments, or counters going back, means a new
  process: the model's readings start over after a gap, and Events says it restarted. Before, a
  quick reload could be compared with the old process and show a false spike (prompt speeds above
  what the model can do), with no event.
- Rates are never computed across more than 90 s without seeing the model (or three refresh
  intervals, if longer). Late replies can't go back in time.
- After a lost connection, every model starts fresh, not only the one on screen.
- History older than 24 h is dropped for every model, including ones that stopped reporting.

**On screen**
- The sidebar shows what each loaded model is doing. Next to the name: Generating, Reading
  prompt, Busy or Idle. On the line under it, separated by small dots: the speed (output tokens
  while generating, prompt tokens while reading a prompt), busy slots, waiting requests when there
  are any, then quant and org; other models show their router status there as before. A loaded
  model's row never changes size while it works: its state has a slot as wide as the longest
  state, and the line under the name never wraps (it ends in "…", with the full text on hover).
  Rows of models that aren't loaded have no slot, so their names get the full width.
- Speculative decoding (MTP, n-gram, draft models). For a model that uses it, a Speculative
  decoding row spans the full width under Generation and Prompt processing (Concurrency stays; the
  chart's legend ends at the chart's right edge, not the row's), laid out the way vLLM, SGLang and NVIDIA's
  AIPerf present it: tokens per verification step (mean accepted length, llama.cpp's "mean len")
  leads. The chart plots it over time under a dashed "Most possible" line (1 + drafted tokens per step,
  for the same finished requests: it moves when methods mix, e.g. `draft-mtp,ngram-mod`, where
  n-gram matches draft dozens of tokens), against "nothing accepted 1" (1 token per step is slower
  than not drafting, since checking drafts costs time) and "guide 2" (left out when the most
  possible is 2). Reference labels that would overlap are left out. The ceiling is drawn only
  beside values from the same finished requests, and nothing is drawn while the model is idle
  (no flat line from requests long finished). Beside the chart, under "Average per step": the latest value "of N possible",
  the share of drafted tokens accepted, and drafted tokens wasted per step. Next to them on a wide screen (under the chart on
  a narrower one): acceptance by draft position as bars, with the acceptance given the position before (the figure for tuning
  `--spec-draft-n-max`), and a histogram of drafts accepted per step, which an average hides
  (positions under 2% fold into one note: llama.cpp reports as many positions as the largest
  possible draft, often 64). The tooltip adds the share of output that came from drafts
  and where the value came from. llama.cpp adds a request's draft counts only when it finishes, so
  while requests generate, tokens per step is estimated live from decode calls (tokens ÷ decode
  calls × busy slots, 10 s window); each finished request's exact value replaces it, and the last
  value is kept while requests run (the header keeps it while the model is idle; the chart doesn't). Draft length is drafted tokens per step, measured. Drafted
  and wasted tok/s (per second of the finished requests' generation time) are in the CSV. The sidebar shows the mean accepted length in place
  of busy slots, Model details lists the method, and the CSV has four new columns. Models without speculative
  decoding keep the Concurrency chart. Detection doesn't rely on `/props`, which always says
  "none" (llama.cpp fills it from the sampling defaults only): it reads `--spec-type` or a draft
  model in the launch arguments, then the slots (`speculative`, each request's
  `speculative.types`), then the draft counters. Rows are updated in
  place, so focus and clicks are never lost to a refresh. The default sidebar width is now 340 px
  (was 290) to make room; a width you set is kept.
- Charts mark the time a model was asleep with a hatched "Asleep" band; hovering it says the
  model was asleep, not "no data".
- The download button opens a menu: this model's history, or all models in one CSV file with a
  `model` column, sorted by time. Text cells can't start a spreadsheet formula.

**Release review**
Fixes:
- Chart legends and the sidebar kept showing a model's last reading after it stopped answering (the tiles
  already showed "—"); the sidebar could say "Generating" for up to 90 s. Tiles, legends, the sidebar and the
  slot lanes now share one rule: the latest reading counts only while it is recent (3 refreshes, at least 10 s).
- After a laptop sleep or a frozen tab, the background clock could be dropped for good (every timer is late
  then, and that was taken as a dead worker), so a background tab went back to throttled page timers. The
  clock now asks the worker to answer first and falls back only if it stays silent.
- One malformed entry in `/models` (null, or no id) made every poll fail, so no model was ever read. Such
  entries are now skipped.
- A `/metrics` read that failed (timeout, server error) was followed by a `/slots` read, which can wake a
  sleeping model and resets its idle timer. A failed read now ends that model's poll.
- A single-model server that is still loading its model (503) showed as "Unreachable" with a critical
  notice. It now says "Server is loading its model…".
- An unloaded model on screen got an empty history row every refresh (memory and CSV noise). It now gets none.
- Picking a model polled every loaded model again at once. Selection now only changes what is drawn.
- The automatic choice of model was written into the link, so after a reload it counted as the user's own
  pick and stopped following the first loaded model. Only a pick the user makes goes in the link.
- A link's `?interval=` or `?window=` overrode the user's later choice on every reload. Picking a value now
  replaces it in the link.
- An API key entered in Settings before choosing a server was dropped on connect. It is now used for the
  first server connected to.
- After a restart, the prompt cache reuse tile could show the old process's token counts.
- "Batched per decode step" read 0.00 on servers that don't report `n_busy_slots_per_decode`; it's now left out.
- Server numbers shown in the sidebar header, header chips, model details and memory bars are checked as
  numbers (a non-numeric `max_instances` was printed as is).
- Model details show mean accepted length with two decimals like everywhere else ("3.00", not "3"). Zoomed
  ranges under a minute read in seconds ("30 s", not "1 min"). P and T work with Caps Lock on.
- A Load or Unload reply arriving after a switch to another server no longer logs "Couldn't load …: superseded".
- Buttons gave no sign of being clicked. Now they look pressed while held down (the fill shifts and the
  button sinks a pixel), and Load / Unload say "Loading…" / "Unloading…" from the click until the new
  status shows, keep keyboard focus, and ignore repeat clicks (three quick clicks sent three requests).
- Layout: Slots now sit right under the throughput charts (and under Speculative decoding for models that use it),
  above Concurrency and Time per output token. The order is the same for every model, so switching models
  never moves a chart.
- The download menu's buttons used the browser's default text colour (pure white or black) instead of the theme's,
  unlike every other button.

Cleanup (no change in behaviour):
- One place sets up everything learned from a model's process (`resetInstance`), so the defensive
  fallbacks scattered through the engine are gone. Render functions no longer create per-model state.
- One table names every recorded field and its CSV column; one list each for refresh and window choices;
  one launch-argument reader for `--port`, `--spec-type`, draft models and draft length.
- `slotRates()` returns the summed prompt rate and the mean decode speed instead of lists every caller
  summed again; prompt-speed logic in `derive()` is one chain instead of two; one print-precision helper.
- Chart redraws after a resize go through the same once-per-frame, error-guarded path as every other redraw.
- Removed unused code: `VERSION` (now shown on the logo's tooltip), `slotsAt`, `lastStatus`, an unused
  status case, an unused colour token, a duplicate CSS rule, the mock's `START` and `t_start`.
- Tests: 13 new checks for the fixes above; `tests/instances.py` moved to ports 8786–8787 (it shared 8796
  with `tests/regressions.py`); a stale selector removed from `tests/background.py`.
- Docs: retention (24 h, not 1 h), memory (about 17 MB per model per day at 1 s, measured; was 3.5 MB),
  how draft acceptance is computed, and the rules above are now in `docs/ARCHITECTURE.md` and `docs/METRICS.md`.

**Final review**
- The sidebar footer shows Llamascope's version after the server's build ("Router · build b1-a96a04d · Llamascope 2.0.0").

Fixes:
- Generation throughput lost the first and last tokens of every request: only tokens of a request running in both
  of two slot reads counted, so against the mock under load at a 2 s refresh the chart added up to 74–80% of the
  tokens generated. Every token decoded since the last reading now counts: a request that started, one that
  finished, one that came and went (93–95% in the same test; what is still missed is in `docs/METRICS.md`).
- An idle model read 0 tok/s when requests came and went between two polls (slots aren't read while idle). That
  interval now uses the finished-request counters, which are exact then.
- A lost connection only dropped each model's previous reading: prompt-speed fits, cache-reuse totals, props and
  live estimates from before the outage carried over, though the server may come back as a new process. Every
  model now starts over, as the 2.0 notes above already said.
- A single-model server that reloaded its model after the dashboard connected showed "Connected" with empty charts.
  It now says "Server is loading its model…", and its readings start over.
- A reading was timed before the `/props` read (every 30 s), so a slow `/props` skewed the rates of two intervals
  (1.5 s off in the test). Slot reads were timed when their reply was handled, so a busy page shortened the next
  interval and inflated its rates. Both are now timed when asked.
- The prompt cache reuse tile kept showing token counts after its model stopped answering (the value showed "—").

Cleanup (no change in behaviour):
- Charts read each theme colour once per frame instead of on every use (dozens of style lookups per redraw).
- Removed: the "serious" status level, which nothing produced (its colour token, icon and style); a condition in
  `slotRates()` that was always true; a fallback that repeated its own result; a stale comment saying speculative
  decoding replaces Concurrency; a CSS rule that repeated the default; an unused grid column; the unused `.code`
  selector; two element IDs nothing used; the mock's unused `sleep_after` parameter. The per-position counter's
  pattern is built once per read instead of once per entry.
- Tests: 6 new checks in `tests/regressions.py` (`review_final`), each failing on the code before these fixes; the
  stale-reading check covers the cache tile; the eviction check in `tests/instances.py` now prints the rows that
  spiked when it fails (it printed the first three rows, which hid the cause).

**Development**
- Mock server: a new port per load, `--models-max` eviction (least recently used),
  `--load-seconds`, an unloading model stays loaded until its process exits, a loading model
  answers 503, and `/_mock/` controls (restart, traffic, stall, request counts and times).
- New test suites: `tests/instances.py` (restarts, quick reloads, eviction),
  `tests/collector.py` (every model collected, nothing else touched, sidebar, asleep bands, CSV,
  worker clock) and `tests/background.py` (a real background tab in Chromium).
- The all-models overview planned for 2.0 moved to 2.1.

## 1.1.0 — 2026-12-11
- The model sidebar is resizable: drag its right edge, or focus the edge and use
  ← → (Shift for bigger steps), Home, End, Enter to reset; double-click resets.
  The width is remembered. It stops at 200 px and at half the window (max 640 px).
- Long model names wrap at - _ . / instead of being cut off, so the part that tells
  similar models apart (version, date) stays visible. Long organization names wrap too.
- Sleeping models have their own icon (half-filled dot); it looked like Loading before.
- No Connect button: type a server URL and press Enter, or pick a saved server from the
  field's list. While the field holds a URL that isn't the one in use, the status pill says
  "Press Enter to connect"; Esc puts the current URL back. Enter on the server already in use
  polls it again instead of reconnecting, so its history is kept (before, reconnecting wiped it).
- The status pill sizes itself to its text, keeps it centered, and is never squeezed by the top bar.
- One button style everywhere, the Unload button's: neutral fill, hairline border. Load model and
  Save settings lose their solid blue fill; the top-bar icon buttons and Clear get the same frame.
  The other button styles are removed, and the rule is in docs/ARCHITECTURE.md and CONTRIBUTING.md.
- Full code review before release:
  - Fix (serious): one rendering error stopped polling for good. A server field with an
    unexpected type (e.g. a model's aliases sent as text instead of a list) froze the page
    silently. Each part of the page now renders on its own; an error is reported once in
    Events and nothing else stops. Server lists are only used when they are lists.
  - Fix: damaged saved settings crashed startup on every load. Saved settings are now checked
    field by field and anything malformed falls back to its default.
  - Fix: the "server response time" warning in Settings did nothing. The status pill now turns
    amber and says "Slow to respond" when the last 5 checks average above it.
  - Fix: numbers mixed separators in some locales (German showed 1.234 for 1,234 but 12.5 for
    twelve and a half). All displayed numbers now use the reader's locale consistently.
  - Fix: Ctrl/⌘ + scroll barely zoomed in Firefox, which reports scrolling in lines.
  - Fix: selecting a model with Enter sent keyboard focus to the top of the page.
  - Fix: a restart event could name the wrong model if you switched models mid-poll; the status
    pill's tooltip stayed stale after disconnecting; events from an earlier day now show their date.
- The sidebar's sticky offset follows the top bar's real height.
- Mock server: added a model with a long organization name.
- History: 24 hours are kept in memory per model while the page is open (was 1 hour).
  New window choices: 2, 4, 8 and 24 hours. Nothing is saved when the browser closes.
- Zoom: drag across any chart to zoom into that span (all charts follow); Ctrl or ⌘ +
  scroll (or pinch) zooms around the pointer; Shift + drag pans; double-click zooms out.
  Toolbar: − and + zoom, "Back to live". Keys: + and −, 0 or Esc for live. While live,
  + and − step through the window choices. While zoomed, the charts stay put, collection
  continues, and the tiles' avg/peak use the zoomed range.
- Long ranges draw fast: with more than ~2 samples per pixel, samples are grouped into
  clock-aligned buckets (1 s to 1 h, the smallest at least a pixel wide). Each bucket shows
  its min–max range as a light band and its average as a line, so spikes stay visible and
  trends stay readable. 24 h of 1 s samples draws all four charts in about 9 ms.
- Fix: from about 1 hour up, the live charts wobbled on every redraw. Samples were grouped
  by pixel column, which slides with the live window, so groups kept changing. Buckets are
  now fixed to the clock, so the drawn line holds still. Covered by a regression test.
- Fix: time per token started each burst of generation with a spike (about 2× too high).
  The first interval of a request is partly prompt reading, so tokens ÷ interval understated
  the speed. That interval no longer gives a per-request speed; throughput is unchanged.
- Chart legends show a missing value as a muted word ("idle" for time per token while
  nothing is generating, "no data" otherwise) instead of a bold dash that looked like a line.
- Review fixes before release:
  - Hover in long views described one raw sample while the line showed bucket averages, so
    the dot sat off the line. It now shows the bucket under the pointer: its time span,
    average and min–max range, with the dot on the line.
  - Changing the refresh interval rewrote how older history looked: after going from 30 s
    to 1 s, earlier data became scattered dots; going the other way hid short outages.
    Each sample now records the interval it was taken at, and gaps are judged by that.
  - Double-click while live zoomed out but froze the chart. It now steps to the next
    window and stays live, like the − button; when zoomed it still zooms out around the pointer.
- Fix: the last time label and threshold labels near the top could be cut off.

## 1.0.0 — 2026-12-07
Renamed the page to `llamascope.html`. Fixes from the pre-1.0 code review:
- Security: model status, slot IDs, task IDs and slot counts from the server were
  inserted into the page unescaped, so a hostile server could run script in it
  (and read saved API keys). All server values are now escaped or coerced to numbers.
- During an outage, tiles and legends kept showing the last healthy values and
  slots kept showing "Generating". They now show dashes and "unknown".
- Rail and action buttons were rebuilt on every poll, so a click could be lost.
  Regions now update only when their content changes.
- Time per token showed the previous request's speed while a new request was
  still reading its prompt. It now shows only while tokens are being generated.
- Switching servers mid-poll could mix replies from the old server into the new
  connection and run two polls at once. Replies are now tied to their connection.
- Enter in Settings cancelled instead of saving. The warning threshold can no
  longer be set above the critical one.
- A model that reloads (for example after enabling metrics in its preset) is
  re-detected instead of keeping its old props and capabilities.
- A busy model is never treated as asleep because of a stale `is_sleeping`.
- "Pause while in the background" could miss a poll that was already running.
- Picking a model with a long refresh interval waited up to two intervals for data.
- A `/models` reply that isn't a model list no longer wipes the model rail.
- Screen readers no longer announce the response time on every poll.
- Settings checkbox labels no longer break into columns.
- Added `tests/regressions.py` and `tests/hostile_server.py`.

## 0.1.1 — 2026-12-07
- Fix: Prompt processing showed 0 during a long prefill, then one spike at the end.
  llama.cpp only adds prompt tokens to its counter when a batch produces output, so
  the speed now comes live from each slot and is reconciled with the counter.
- Slot rows show prompt speed while a slot reads its prompt.
- Mock server: prompt metrics flush like llama.cpp; new `--long-prompt-every SEC`
  and `--quiet` options to reproduce long prefills.

## 0.1.0 — 2026-12-07
First version.
- Router-mode model rail with status, auto-selection of the first loaded model.
- Six signal tiles, four time-series charts with synced crosshair, slot lanes,
  model details with per-device memory, event log.
- Counter-based rates (unaffected by other scrapers), live generation speed from slots.
- Never auto-loads; reads `/slots` only while busy so idle models can sleep.
- API key support, light and dark themes, CSV export, deep links.
- Mock router server for development.
