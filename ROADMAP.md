# Roadmap

Ordered by value to operators. Items marked **upstream** need llama.cpp changes.

## Known issues
- [ ] Firefox and Safari are untested (only Chromium is available to the test suite).
- [ ] A tab the browser freezes or discards (Chrome's Memory Saver, Energy Saver, a
      sleeping laptop) stops collecting; the hole shows as a gap.
- [ ] Generation tile "avg" includes idle time. Plan: show speed while generating
      plus busy share, time-weight averages. (Counting the first and last poll of
      each request from `n_decoded` shipped in 2.0.)

## 2.0 — collect every loaded model (done)
- [x] Reproduce the model-swap bug in the mock (`--models-max` eviction, fast
      unload/load); start a fresh instance view when status, port (`status.args`)
      or counters going backwards show a new process. Tests first.
- [x] Poll every loaded model in parallel each tick, whichever one is on screen.
      No setting to limit it. Never poll sleeping models; `/slots` only while busy.
- [x] Sleeping time shows as an "asleep" span on the charts.
- [x] Sidebar shows live tok/s and busy slots for each loaded model.
- [x] Switching models shows full history at once.
- [x] CSV: the model on screen, or all models in one file.
- [x] Background worker drives polling so hidden tabs keep collecting.

## 2.1 — all-models overview
- [ ] Overview panel: one row per loaded model with name, a mini chart of
      generation over the window, busy and waiting slots, and time per token,
      so models can be compared side by side without switching.
      Moved out of 2.0 to keep its scope down.

## Later — depth on one server
- [ ] **Synthetic probe** (opt-in): a 16-token streaming chat request every N
      seconds to the selected model, measuring real TTFT and inter-token latency.
      Uses `?autoload=false`; off by default because it adds load.
- [ ] Live model events from `GET /models/sse` (instant load/unload/sleep),
      with fallback to polling. Needs `fetch` streaming so the API key header works.
- [ ] Per-chart "show data" table view (accessibility) next to CSV export.
- [ ] Persist history in IndexedDB so a reload doesn't blank the charts.
- [ ] Slot lane drill-down: sampling params, prompt preview when `--slots-debug` is on.
- [x] Draft acceptance by position (`spec_decode_num_accepted_tokens_per_pos_total`). Shipped in 2.0.

## Later — fleet
- [ ] Several servers at once: overview grid, one row per server/model
      (builds on the 2.1 overview).
- [ ] Router capacity view: loaded vs `max_instances`, memory per device across models,
      LRU order.

## Later — alerting & sharing
- [ ] Browser notifications on state changes (server down, model failed, queue saturated).
- [ ] Shareable view links (server, model, window) and a read-only kiosk mode.
- [ ] Built-in demo mode (simulated data in the page) for a GitHub Pages preview.
- [ ] Exportable Grafana dashboard JSON with the same panels and formulas.

## Upstream proposals (llama.cpp)
- [ ] `llamacpp:requests_total{status}` — request rate and error rate.
- [ ] TTFT and end-to-end latency histograms.
- [ ] KV cache usage gauge.
- [ ] Expose `Process-Start-Time-Unix` via `Access-Control-Expose-Headers`.
- [ ] Router-level aggregate `/metrics` with a `model` label (ggml-org/llama.cpp#19197).
- [ ] Print `/metrics` counters at full precision: they use the stream default of 6
      significant digits, so counters past a million lose their small changes.
- [ ] `/props` `speculative.types` always says `none` (`get_res_props()` copies only the
      sampling settings); report the server's real speculative settings.
- [ ] Live speculative counters (or per-slot draft stats in `/slots`); today they move
      only when a request finishes.

## Housekeeping
- [x] Playwright regression suite (`tests/regressions.py`).
- [ ] Run the four suites in CI (GitHub Actions). Each uses its own ports.
- [x] Screenshot in README.
- [ ] GitHub Pages deployment.
- [ ] Track llama.cpp API changes: re-check `docs/METRICS.md` against `tools/server` on each release.
- [ ] Keep history in typed arrays (Float64 time, Float32 values): about 17 MB per model per day at
      1 s today, about 7 MB that way. Needs `Series` accessors in place of direct array access.
