# Llamascope

A live monitoring dashboard for [llama.cpp](https://github.com/ggml-org/llama.cpp)
servers, built for **router mode** (many models behind one `llama-server`).
One HTML file. No install, no dependencies, nothing sent anywhere except your server.

> **Disclosure:** Llamascope was built with the assistance of AI. The dashboard
> itself sends nothing anywhere except the llama.cpp server you point it at.

| Dark theme | Light theme |
|---|---|
| ![Llamascope, dark theme](docs/dark.png) | ![Llamascope, light theme](docs/light.png) |

- Every model on the router, with load state, in a side rail. Every loaded model
  is recorded all the time (up to 24 h while the page is open), so switching shows
  its full history at once. The first loaded model is shown first.
- Live speed and busy slots for every loaded model, right in the sidebar. Asleep time
  is marked on the charts. CSV export of one model or all of them.
- Golden signals per model: generation and prompt throughput, time per output
  token, busy slots, waiting requests, prompt-cache reuse.
- Live slot lanes: what each slot is doing, how full its context is, its speed.
- Memory per device, launch arguments, build, an event log of status changes.
- Safe to leave open: it never loads a model by looking at it, and it lets idle
  models go to sleep.

## Quick start

1. Start llama-server in router mode **with metrics on**:

   ```sh
   llama-server --models-dir ~/models --metrics --host 0.0.0.0 --port 8080
   ```

2. [Download `llamascope.html`](https://raw.githubusercontent.com/VaultBoy88/llamascope/main/llamascope.html)
   (or grab a release zip from
   [Releases](https://github.com/VaultBoy88/llamascope/releases)), open it in a
   desktop browser (double-click works), enter `http://<server>:8080`, press
   **Enter**.

Link straight to a server and model:
`llamascope.html?server=http://10.0.0.5:8080&model=ggml-org/gemma-3-4b-it-GGUF:Q4_K_M&interval=2000&window=900`

### If it can't connect
- **CORS**: the default `--cors-origins *` works. If you restricted it, add the
  origin you serve the page from (`null` for a file opened from disk).
- **https → http**: a page served over https can't call an http server. Open the
  file locally or serve it over http.
- **API key**: if the server uses `--api-key`, enter it in Settings.

## Development

```sh
python3 tools/mock_server.py --port 8080          # simulated router with live traffic
python3 tools/mock_server.py --port 8081 --no-metrics
python3 tools/mock_server.py --port 8082 --api-key secret
python3 tools/mock_server.py --port 8083 --quiet --long-prompt-every 60   # long prefills only
python3 tools/mock_server.py --port 8084 --models-max 2 --load-seconds 1  # eviction
python3 -m http.server 8000                       # then open http://localhost:8000/llamascope.html
```

Before a release, run the regression suite (needs `pip install playwright && playwright install chromium`):

```sh
python3 tests/regressions.py
python3 tests/instances.py     # restarts, quick reloads, --models-max eviction
python3 tests/collector.py     # every loaded model collected, nothing else touched
xvfb-run -a python3 tests/background.py   # a background tab keeps collecting (needs websockets; xvfb-run only without a desktop)
```

Each suite starts its own servers on its own ports (8786–8799, plus 9333 for Chromium), so suites never collide on a port.
What the suites share (the mock's model ids, helper processes, `check()`) is in `tests/harness.py`.

Read `docs/ARCHITECTURE.md` before changing code and `docs/METRICS.md` before
changing any number. Planned work is in `ROADMAP.md`.

Keyboard: `P` pause, `T` theme, `/` filter models, arrow keys move through the list,
`+` / `−` zoom, `0` or `Esc` back to live.

Charts keep 24 hours of history while the page is open. Drag across a chart to zoom in;
Ctrl or ⌘ + scroll zooms around the pointer, Shift + drag pans, double-click zooms out.

## License

MIT. See `LICENSE`.
