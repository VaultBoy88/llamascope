# Metrics reference

How Llamascope reads llama.cpp, what each number on screen means, and why it's
computed the way it is. Verified against `ggml-org/llama.cpp` `tools/server`
at commit `aa16847` (7 Dec 2026). When llama.cpp changes, update this file first.

## 1. What llama.cpp exposes

### Endpoints used

| Endpoint | Router mode | Used for | Side effects |
|---|---|---|---|
| `GET /health` | router itself, public (no API key) | liveness, round-trip time | none |
| `GET /props` | router-level: `role`, `max_instances`, `models_autoload`, `build_info` | mode detection | none |
| `GET /models` | list with `status.value`, `status.args`, `memory`, `context_length` (the slot context, in every load state), `meta.n_ctx_train` (the trained context, only while the model runs), `architecture` | model rail, selection, memory, context sizes | none (`?reload=1` rescans disk, never sent) |
| `GET /props?model=X&autoload=false` | instance props: `total_slots`, `default_generation_settings.n_ctx`, `model_path`, `modalities`, `is_sleeping` | slot count, context size | none (bypasses sleep) |
| `GET /metrics?model=X&autoload=false` | Prometheus text | all rates | **resets the `*_tokens_seconds` gauges** (see §3) |
| `GET /slots?model=X&autoload=false` | per-slot JSON | slot lanes, live generation speed | **wakes a sleeping instance and resets its idle timer** |
| `POST /models/load`, `/models/unload` | | explicit buttons only | loads/unloads a model |

`autoload=false` is mandatory on every per-model GET. Without it the router
loads the model to answer, so a dashboard that just *looks* at an unloaded model
would load it (and possibly evict another one under `--models-max`).

Server flags that matter:

- `--metrics` — off by default. Without it `/metrics` answers `501`. In router
  mode, children inherit the router's arguments, so start the router with it (or
  set it per preset).
- `--slots` / `--no-slots` — on by default.
- `--api-key` — every endpoint except `/health` needs `Authorization: Bearer <key>`.
- `--cors-origins` — default `*`. A page opened from `file://` sends `Origin: null`.
- `--sleep-idle-seconds` — instances sleep when idle; `/models` reports `sleeping`.

### Prometheus metrics (`llamacpp:` prefix)

| Metric | Type | Meaning | Updated |
|---|---|---|---|
| `prompt_tokens_total` | counter | prompt tokens processed (excluding cache hits) | **only when a batch produces output, or all slots go idle** |
| `prompt_tokens_cached_total` | counter | prompt tokens reused from the KV cache | when a slot starts a task |
| `prompt_seconds_total` | counter | wall time spent in prompt batches | same as `prompt_tokens_total` |
| `tokens_predicted_total` | counter | generated tokens | **when a request finishes** |
| `tokens_predicted_seconds_total` | counter | summed per-request generation time | **when a request finishes** |
| `n_decode_total` | counter | `llama_decode()` calls | every decode |
| `n_tokens_max` | counter* | longest sequence seen (prompt + generation) | every decode |
| `spec_decode_num_draft_tokens_total` | counter | speculative draft tokens | request end |
| `spec_decode_num_accepted_tokens_total` | counter | accepted draft tokens | request end |
| `spec_decode_num_drafts_total` | counter | verification steps | request end |
| `spec_decode_num_accepted_tokens_per_pos_total{position}` | counter | acceptance by draft position | request end |
| `prompt_tokens_seconds` | gauge | prompt tok/s **since the previous `/metrics` read** | reset by scrape |
| `predicted_tokens_seconds` | gauge | generation tok/s **since the previous `/metrics` read** | reset by scrape |
| `requests_processing` | gauge | busy slots | live |
| `requests_deferred` | gauge | requests waiting for a slot | live |
| `n_busy_slots_per_decode` | gauge | lifetime average busy slots per decode | live |

\* typed as counter, behaves as a high-water mark.

The response also carries a `Process-Start-Time-Unix` header, but it isn't in
`Access-Control-Expose-Headers`, so browsers can't read it. Restarts are detected
by counters going backwards instead.

### Slot JSON (`/slots`)

`id`, `n_ctx`, `is_processing`, `speculative`, and for the current or previous
task: `id_task`, `n_prompt_tokens` (all tokens in the slot's context, generated
ones included), `n_prompt_tokens_processed`, `n_prompt_tokens_cache`,
`params`, `next_token[0].{n_decoded, n_remain, has_next_token}`.

## 2. What's on screen and how it's computed

All rates come from the difference between two consecutive reads (Δ), divided by
wall time between them (Δt).

| On screen | Formula | Golden signal |
|---|---|---|
| **Generation** (tok/s) | Tokens decoded since the last poll ÷ Δt, from slot `n_decoded`: the Δ of a request running in both reads, all of a request that started since (new `id_task`), and the last tokens of one that finished since (same `id_task`, slot now idle). If `/slots` isn't read (idle, or the read failed): Δ`tokens_predicted_total` / Δt, which is exact while idle: anything generated since the last poll has finished | Traffic |
| **Prompt processing** (tok/s) | Prompt speed, as the log reports it. When the counters move: Δ`prompt_tokens_total` / Δ`prompt_seconds_total` (prompts that finished). While a prompt is read: slope of a line fitted through its batch finish times (from `/slots` `n_prompt_tokens_processed`), once 4 batches are in; the readings before that are filled in with it once known (`pfUnknown` = 3). Blank only when never timed. See §3. | Traffic |
| … *about N per 1k tokens* | 1000 / prompt speed. Speed = sum of live per-slot prompt rates while a slot is reading a prompt, else Δ`prompt_tokens_total` / Δ`prompt_seconds_total`. Excludes queueing | Latency proxy |
| **Time per token** (ms) | 1000 / per-request decode speed. Speed = mean live per-slot rate while generating, else Δ`tokens_predicted_total` / Δ`tokens_predicted_seconds_total` from requests that finished. Shown only while generation is observed (live slot speed, or a request finished in the interval); a slot still reading its prompt doesn't count | Latency |
| **Busy slots** | `requests_processing` of `total_slots` | Utilization |
| … *batched per decode step* | (B₂·D₂ − B₁·D₁) / (D₂ − D₁), B = `n_busy_slots_per_decode`, D = `n_decode_total` — windowed batch size recovered from a lifetime average. Not shown when the server doesn't send B, or for an interval with no decode calls (idle): the tile shows average busy slots then | Utilization |
| **Waiting requests** | `requests_deferred` | Saturation |
| **Prompt cache reuse** (%) | ΣΔcached / (ΣΔcached + ΣΔprocessed) over the last 2 min | Efficiency |
| **Draft acceptance** | Δaccepted / Δdrafted of the requests that finished in the latest poll where any did, held until the next ones finish (§3, *Speculative decoding*) | Efficiency |
| **Connection** | `/health` round-trip time; share of successful checks in the window | Availability |

Status levels (icon + label, never color alone):

| Signal | Good | Warning | Critical |
|---|---|---|---|
| Time per token | < 100 ms | ≥ 100 ms | ≥ 250 ms |
| Waiting requests | 0 | ≥ 1 | ≥ number of slots |
| Busy slots | — | all slots busy | — |

Thresholds are configurable. The defaults follow the reading-speed target used in
serving research (50–100 ms per token for fluent chat output).

## 3. Design decisions and why

**Counters over gauges.** llama.cpp's `prompt_tokens_seconds` and
`predicted_tokens_seconds` average over the window *between two `/metrics`
reads*, then reset. With Prometheus and Llamascope both scraping, each shortens
the other's window. Llamascope never uses those gauges, so its numbers stay
right whatever else is scraping. Your Prometheus gauges will be noisier while
the dashboard is open; use `rate()` over the counters in Prometheus too.

**Live generation from slots.** `tokens_predicted_total` only moves when a request
*finishes*, so a 2-minute generation shows as one spike at the end. Slot
`n_decoded` moves every token, so it's used for the live rate. Every token decoded since
the last poll counts, including the first ones of a request that started and the last
ones of a request that finished in between. Before 2.0 both were left out: against the
mock under load at a 2 s refresh, the chart added up to 74–80% of the tokens generated;
it now adds up to 93–95%. What is still missed: a request that finished and whose slot
already took the next request by the following reading (its last tokens since the previous
reading), and one that came and went in a slot that was reused again before the reading.
The counters could fill that in, but they are printed with 6 significant digits, which on a
long-running server would add more noise than they recover. A request seen in a slot for the
first time, already finished, after polls that didn't read slots (idle) is left out on
purpose: it may have finished before them, and their counters already hold it.

**Prompt speed: the counter when it moves, slots while it doesn't.** llama.cpp
queues prompt metrics and adds them to `prompt_tokens_total` and `prompt_seconds_total`
only when a batch asks for output (the last batch of a prompt, or any batch that also
decodes another slot) or when every slot goes idle (`metrics_post_decode` and
`metrics_flush_idle` in `server-context.cpp`). A long prompt on an otherwise idle
server is many output-less batches, so both counters stay flat for the whole prefill and
then jump. When they move, their ratio is the server's own timing, the same figure as the
log's "prompt eval time" line, and the chart shows it. While they're flat, the speed comes
from slots (below).

**Read `/slots` only while busy.** `GET /slots` runs through the task queue: it
wakes a sleeping instance and resets the idle timer. Polling it every 2 s would
stop `--sleep-idle-seconds` from ever triggering. Llamascope reads `/metrics`
first (which skips the idle timer) and only reads `/slots` when
`requests_processing + requests_deferred > 0`, plus once on the first idle poll
to capture each slot's final counts. This is a setting. A poll whose `/metrics` read
fails (timeout, error) reads nothing else and records nothing.

**Without `--metrics`, the slots are the only source**, so `/slots` is read on every poll
(the note under the slots says so: such a model can't go to sleep while the dashboard is open). Generation
throughput and time per token come from `n_decoded` as above, busy slots from `is_processing`,
and prompt speed from the same line fit, blank and flagged until it can be timed and then filled
in, but with no counters to end on: the blanks keep the fit's last estimate. Waiting requests,
prompt cache reuse and speculative decoding need the counters and stay empty.

**Never auto-load.** Every per-model GET carries `autoload=false`. Loading and
unloading only happen from the explicit buttons, and unload asks first.

**Speculative decoding.** Whether a model uses it, and which method (`draft-mtp`,
`ngram-simple`, …), comes from, in order: `--spec-type` or a draft-model option in
`status.args`; the slots (`speculative`, and `params["speculative.types"]` of each
request); draft counters that have moved. Not from `/props`: its
`default_generation_settings.params["speculative.types"]` is built from the sampling
defaults only (`get_res_props()`), so it always says `none`. The counters move only when a request ends
(`metrics_on_prediction()`), so each poll in which they move gives new **last known
values**. They are recorded in the history while requests are still running, so the line carries
on through a generation, and not while the model is idle: the chart leaves a gap there rather than
a flat line from requests long finished (the panel's header keeps the last value, with its time):

| Reading | Formula (deltas since the previous poll) |
|---|---|
| Drafted tok/s | Δ`spec_decode_num_draft_tokens_total` ÷ Δ`tokens_predicted_seconds_total` |
| Wasted tok/s | (Δdrafted − Δ`spec_decode_num_accepted_tokens_total`) ÷ Δ`tokens_predicted_seconds_total` |
| Acceptance rate | Δaccepted ÷ Δdrafted |
| Mean accepted length | 1 + Δaccepted ÷ Δ`spec_decode_num_drafts_total` (llama.cpp's "mean len") |
| Acceptance at position k | Δ`spec_decode_num_accepted_tokens_per_pos_total{position="k"}` ÷ Δsteps = share of steps that accepted at least k drafts |
| … given position k − 1 was accepted | acceptance at k ÷ acceptance at k − 1 (a step's accepted drafts are always a prefix of its draft). Flat means the drafter holds up at depth: the figure for tuning `--spec-draft-n-max` |
| Steps that accepted exactly j drafts | acceptance at j − acceptance at j + 1 (acceptance at 0 = 1); the last bucket is "j or more". Averages hide that steps tend to accept all or nothing |
| Wasted per step | (Δdrafted − Δaccepted) ÷ Δsteps: drafted tokens checked and thrown away |

On screen, tokens per step leads the summary beside the chart, "Average per step" (as vLLM, SGLang and AIPerf present it): it is the speed
number. The acceptance rate is drafter quality and falls as the draft gets longer even when
speed rises, so it is secondary. The chart's scale ends at the most possible value, draft
length + 1; draft length is the per-position counter's size, or `--spec-draft-n-max`.
Drafted and wasted tok/s are in the CSV only. "Most possible" = 1 + Δdrafted ÷ Δsteps for
the same finished requests, drawn as its own line: with combined methods it changes from
request to request (checked against a server running `draft-mtp,ngram-mod`, whose log showed
mean lengths of 2.8 to 13 per request). It is drawn only beside a value from those same
requests, never beside a live estimate, which covers other steps (the two could cross).

The line at 1 is labelled "nothing accepted", not break-even: checking drafts costs time, so
1 token per step is slower than not drafting at all. The real break-even is a speedup of 1×
in tok/s against the same model run with `--spec-type none`, which `/metrics` can't give.
`/metrics` also has no per-method breakdown (its only label is `position`), so with combined
methods (`draft-mtp,ngram-mod`) every figure here is their blend; llama.cpp prints per-method
statistics in its log only.

Live estimate while requests generate (the counters above move only when requests
finish): each decode call (`n_decode_total`) is one verification step for every busy
slot, so tokens per step ≈ Σ slot Δ`n_decoded` ÷ (Δ`n_decode_total` × busy slots),
counted only over intervals where the same requests generate throughout (no prompt
reading), summed over 10 s. Draft length = Δdrafted ÷ Δsteps (not the size of the
per-position counter, which llama.cpp sizes by the largest possible draft). CSV column
`mean_accepted_length_source`: 1 live estimate, 2 finished requests, 0 last value (kept while
requests run).

**Counter precision.** llama.cpp prints `/metrics` values with 6 significant digits, so a
counter past 1,000,000 changes in steps of 10 (100 past 10 million, …). The live estimate
waits for 20 steps' worth of decode calls before it shows a value; past 10 million calls it
shows only exact values from finished requests. Other rates lose precision the same way on
long-running servers.

Speeds are per second of generation time of the requests that finished, not per poll,
so one finished request isn't a spike. The counters are totals for the model's process:
when several methods are combined they can't be told apart.

**Live prompt speed is a line fit, shown only once it can be trusted.** llama.cpp reads
prompts in whole `--ubatch-size` batches, so `n_prompt_tokens_processed` moves a batch at a
time, and a reading only shows that a batch finished somewhere since the previous reading.
When a batch takes longer than the refresh (768 tokens at ~500 tok/s is 1.5 s), any rate over
one or two intervals can be off by up to half (a simulation of 20,000 prompts at that timing:
±54% after two batches). Each batch is placed at the middle of the interval it finished in,
and the speed is the slope of a line fitted through those points; with 4 or more batches it is
unbiased and within about ±15% at worst, ±10% by 9 s. Before that the point is blank and
flagged (`pfUnknown` = 1; CSV `prompt_speed_unknown`). The speed measured next is an average over
a span that covers those blanks (the fit runs from the prompt's first sight; the counters, when the
prompt finishes, cover all of it), so it fills them in (`pfUnknown` = 3): they follow the estimate
as it improves and end on the counters' figure, the server's own, when the prompt finishes. The line
therefore runs through the whole prompt and shows only measured speeds. This is the one place where
history is changed after the fact (`fillPromptBlanks()`). A prompt that is never timed (unloaded
mid-read, say) stays blank: the line breaks there, the tooltip says why, and the next stretch of data
rises from 0 at its first point. Tokens read before the prompt was first seen are left out: when they were read is unknown.
For the same reason, a prompt still being read after a silence longer than the rate span (90 s, or
three refreshes: a frozen tab, a sleeping laptop) starts its fit over, as if first seen then: the
batches read during the silence weren't seen, so the earlier points no longer line up with the new
ones (kept, they pulled the speed far down: 19–34 tok/s for a prompt read at 768).
Seconds are printed with 6 significant digits, so on a long-running server a very short
prompt can't be timed from the counter (Δ seconds below 20× the print step): that point is
blank too (`pfUnknown` = 2). The chart is a speed, so it doesn't add up to prompt tokens; the
CSV's `prompt_tokens` column and the cache reuse tile come from the counters.

**Collect every loaded model, touch nothing else.** The rail's status comes from one
`/models` call. Every model with status `loaded` is then read in parallel, whichever
one is on screen: `/metrics` every refresh, `/props` every 30 s, `/slots` only as above.
Sleeping, loading and unloaded models get no requests at all. Reading `/metrics` and
`/props` doesn't reset a model's idle timer (`task_resets_idle_timer()` skips metrics
tasks; both endpoints bypass the sleep wait), and the router doesn't count GETs
toward least-recently-used eviction, so collecting doesn't keep models awake or change
which one is evicted. Cost: one or two small requests per loaded model per refresh.

**One instance at a time.** Rates compare two readings of the same process. A status
change, a new `--port` in `status.args` (the router gives every load a new port), a
counter going back, a lost connection, or a single-model server loading its model again
starts the model's readings over after a gap. Readings more than
90 s apart (or three refresh intervals) give no rate.

## 4. Gaps (what llama.cpp doesn't expose yet)

| Missing | Effect | Possible fix |
|---|---|---|
| Request counter | no requests/s, no error rate | upstream `llamacpp:requests_total{status}` |
| TTFT / e2e latency histograms | no p50/p95/p99 | upstream histograms; or client-side synthetic probe (roadmap) |
| Error counter | errors invisible | upstream counter; meanwhile watch the router log |
| KV cache usage % | only per-slot context fill | upstream gauge |
| Router-level aggregate metrics | one scrape per model | upstream discussion ggml-org/llama.cpp#19197 |
| Exposed `Process-Start-Time-Unix` | uptime unknown in browsers | add to `Access-Control-Expose-Headers` |

## 5. Background reading

- Google SRE book, *Monitoring Distributed Systems* — the four golden signals.
- Tom Wilkie, *The RED method*; Brendan Gregg, *The USE method*.
- Grafana, *Dashboard best practices* — RED for symptoms, USE for causes; alert on symptoms.
- NVIDIA, *LLM inference benchmarking metrics* — TTFT, ITL/TPOT, TPS definitions.
- vLLM, *Metrics design* — server-level metrics explain request-level metrics.
- Stephen Few, *Information Dashboard Design* — context for every number, restrained color.
