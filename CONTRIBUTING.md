# Contributing

Thanks for helping. A few rules keep this tool trustworthy:

1. **Look, don't touch.** A change must not make the dashboard alter server state
   as a side effect of polling: no auto-loading (keep `autoload=false`), no
   `/slots` polling of idle or sleeping models, no writes without a button.
2. **Stay one file, zero dependencies.** No CDNs, no frameworks, no build step.
3. **Every number has a definition.** New metrics go into `docs/METRICS.md` with
   the formula and the llama.cpp source it comes from.
4. **Charts follow the house rules.** One y-axis per chart; color identifies a
   series and is never the only carrier of status (status gets icon + label);
   status colors (`--good/--warning/--critical`) are never used for series.
5. **One button style.** Every button uses `.btn` (the Unload button's style); icon-only buttons add
   `.icon`. No filled-accent or borderless variants.
6. **Run `tests/regressions.py`, `tests/instances.py`, `tests/collector.py` and `tests/background.py`** and test against the mock (`tools/mock_server.py`), including `--no-metrics`,
   `--api-key`, and a stopped server, in both light and dark themes.

Pull requests: describe the operator problem you're solving, attach a screenshot,
and note the llama.cpp build you tested against.
