# StraTop

A read-only, nvtop-style **Ubuntu terminal UI** for local LLM inference hosts. Run `stratop` on the Ubuntu machine that serves your models and it shows, in one terminal screen:

- **Platforms** running on the host — STRATA, Ollama, llama.cpp, llama-swap, vLLM, SGLang, TGI, LM Studio, KoboldCpp, text-generation-webui, LocalAI, TabbyAPI, Jan, any OpenAI-compatible server, and frontends such as Open WebUI and LiteLLM.
- **Models**: which model each platform serves, whether it is loaded or only installed, its size, context length and which GPU holds it.
- **Hardware**: per-GPU load, VRAM, clocks, temperature, power, PCIe and the processes on each device (NVIDIA via NVML, AMD via amdgpu sysfs), plus host CPU, RAM and disk.

Platforms are **auto-discovered**: StraTop reads the host's own listening sockets from `/proc`, works out which process, systemd unit or container owns each port, and fingerprints it with read-only HTTP `GET`s on loopback. It works whatever ports, services or containers you chose — no config needed.

![Overview: live Ollama host with two NVIDIA GPUs and an AMD iGPU](docs/screenshots/1-overview.png)

*Overview, captured from a live Ubuntu host running Ollama over SSH in Windows Terminal.*

> **Status:** v0.1.0 built and tested on Ubuntu (see *Verified on*).

## Platform support

| | |
| --- | --- |
| **Ubuntu 24.04 LTS or newer (x86-64), Python 3.12+** | Target platform. Runs in any terminal, tmux or SSH session. |
| **Windows** | No install needed. Connect from PowerShell or Windows Terminal over SSH (below). A native Windows build is a possible later release. |
| **WSL2** | Not supported for live monitoring (demo mode only). |

## Install (on the Ubuntu host)

```bash
cd StraTopUI
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'

# Optional: run it from anywhere as `stratop`
mkdir -p ~/.local/bin
ln -s "$PWD/.venv/bin/stratop" ~/.local/bin/stratop
```

Ubuntu adds `~/.local/bin` to `PATH` at login when it exists. If `stratop` is not found, open a new terminal (or run `source ~/.profile`). Because these are links, `git pull` updates are picked up with no reinstall. After that, `stratop` replaces `.venv/bin/stratop` in the commands below.

## Usage

```bash
.venv/bin/stratop                    # live TUI: GPUs + auto-discovered platforms
.venv/bin/stratop --demo             # synthetic fixture, no GPU or platform needed
.venv/bin/stratop --discover         # print what was found on this host, then exit
.venv/bin/stratop --discover --json  # same, as JSON
.venv/bin/stratop --once --json      # one full snapshot as JSON
.venv/bin/stratop --platform ollama  # start with a platform selected (kind or P-label)
.venv/bin/stratop --endpoint ollama=http://127.0.0.1:11434 --no-discover   # pin a platform
.venv/bin/stratop --credential-env strata=STRATA_KEY   # key read from an env var, only for that platform
```

Keys: `1`–`7` views (Overview, Platforms, Requests, Engine, Hardware, Logs, Connect) · `p`/`P` next/previous platform · `[` `]` device · `/` filter · `s` sort · `m` compare models (Requests) · `Enter` row detail · `d` rediscover · `Space` freeze · `r` refresh · `?` help · `q` quit.

Exit codes: `0` ok, `1` fatal runtime error, `2` usage error (bad flag combination, non-loopback endpoint, unset credential variable).

### From Windows PowerShell

```powershell
ssh -t user@gpu-host '~/StraTopUI/.venv/bin/stratop'
```

```powershell
ssh user@gpu-host '~/StraTopUI/.venv/bin/stratop --discover --json' | ConvertFrom-Json | % platforms | ft id,kind,version,port,status,loaded_models
```

`-t` is required for the TUI (it allocates a terminal). Windows Terminal renders the Unicode borders and braille charts; use `--ascii` for older consoles.

## Screenshots

All captured from the live program (Ollama 0.40.21, RTX PRO 6000 + RTX 5070 Ti + AMD iGPU), viewed over SSH in Windows Terminal.

| | |
| --- | --- |
| ![Platforms](docs/screenshots/2-platforms.png) **2 Platforms**: how each platform runs on this host (unit, PID, bind, GPU link, internal runner ports) and every model it serves or has installed. | ![Hardware](docs/screenshots/5-hardware.png) **5 Hardware**: all GPUs with load, VRAM, clocks, temperature, fan, power and the platform/model each one hosts; 120 s history; GPU processes linked to platforms. |
| ![Engine](docs/screenshots/4-engine.png) **4 Engine**: every engine field with its source route, and an explicit reason where the platform does not expose it. | ![Connect](docs/screenshots/7-connect.png) **7 Connect**: data sources, the full discovery decision for every listening port, and ready-to-run commands. |
| ![Requests](docs/screenshots/3-requests.png) **3 Requests**: per-request history for platforms that expose it (llama-swap, STRATA); Ollama does not, and the view says so. | ![Logs](docs/screenshots/6-logs.png) **6 Logs**: discovery scans, platform state changes and collector errors. |

## Which model is shown

- **llama-swap:** the running model comes from `GET /running`, never from the catalogue in `/v1/models`. Stage, decode speed and context use are read from the runner's own loopback port (`/slots`). `/upstream/` and `/unload` are never requested, because they start or stop models.
- **When nothing is running:** the Overview shows the last finished request (model, speed, context, how long ago), labelled as past. While a model is loaded and idle, it shows its GPU memory and the time left before llama-swap unloads it.
- **Generic OpenAI-compatible servers:** if several models are listed without a load status, they are shown as *available*, not loaded, because the API doesn't say which one is running.
- **Switching platforms:** if the platform on screen has no model and another one does, StraTop switches to it. Choosing a platform yourself (`p`, the Platforms table or `--platform`) turns that off for the session.

## Request history and model comparison

llama-swap keeps its last 1,000 requests in memory, and StraTop reads them from `GET /api/metrics/activity`. The history restarts when llama-swap does.

- **3 Requests** lists the model, status, prompt, reused and output tokens, decode speed and duration of each request. The newest 200 are drawn; `/` searches all of them by model, status or start time.
- **`m`** switches to a comparison with one line per model: median decode and prompt-reading speed, slowest–fastest range, typical prompt and reply size, share of prompt reused, failures and last use. `s` changes the sort and `Enter` lists that model's requests. Prompt sizes differ between models, so treat the speeds as a guide, not a benchmark.
- **`--once --json`** includes the newest 100 as `recent_requests`, plus `recent_requests_total` and `model_stats`.

Prompts and replies are never read: captures (`/api/captures/…`) are not requested, and client addresses, session and metadata fields are dropped.

## STRATA snapshot file (`--strata-snapshot PATH`)

For STRATA setups that write their state to a local file instead of serving telemetry, StraTop reads a JSON document (max 2 MiB) on every poll:

```json
{
  "schema_version": 1,
  "sampled_at": "2026-12-05T10:00:00Z",
  "model_id": "qwen3.8-flash-next-unsloth-ud-q4_k_xl",
  "stage": "Generating",
  "active_request_id": "req-0042",
  "output_tokens": 593, "output_limit_tokens": 16384,
  "decode_tok_per_s": 262.5,
  "context_used_tokens": 18432, "context_limit_tokens": 262144,
  "experts_resident": 412, "experts_resident_bytes": 21474836480, "experts_capacity": null,
  "active_requests": 1, "queued_requests": 0,
  "recent_requests": [{"id": "req-0040", "started_at": "2026-12-05T09:58:00Z", "status": "Done",
                       "prompt_tokens": 1200, "reused_tokens": 800, "output_tokens": 400,
                       "decode_tok_per_s": 250.1, "duration_s": 2.1}]
}
```

- `schema_version` must be `1` and `sampled_at` a UTC ISO 8601 time; otherwise the file is rejected.
- `stage` is one of `Generating`, `Reading`, `Queued`, `Loading`, `Loaded`, `Idle`, `Unloaded`, `Error`; anything else shows as `Unknown`.
- Missing or negative numbers show as `N/A`. Only finished requests (`Done`, `Error`, `Cancelled`) are listed, de-duplicated by `id`, newest first.
- A sample older than 3 × the poll interval (minimum 5 s) is marked **Stale**. If the file later becomes unreadable or malformed, the last valid sample stays on screen, marked Stale, with the error.

Example files: `tests/fixtures/strata/`.

## How discovery decides

1. Read TCP listeners from `/proc/net/tcp` and `tcp6`; resolve owners via `/proc/<pid>/fd`, `cgroup` (systemd unit / container) and an allowlist of command-line flags (`--port`, `--host`, `-m`/`--model` basename only — nothing else is read).
2. Skip privileged ports, known non-HTTP services (databases, SSH) and StraTop itself.
3. Fold internal runners: a listener owned by a child of another platform's process (e.g. Ollama's `llama-server` runner on a random port) is shown as *internal*, not as a second platform.
4. Fingerprint each remaining port with a ladder of read-only `GET`s — owner-hinted adapters first, then default-port matches, then the rest, with the generic OpenAI-compatible check always keeping one request in reserve. Limits: 1 s timeout, 256 KiB body cap, 12 requests per port, 10 s total budget, 64 ports.
5. Confidence: **confirmed** (platform-specific response), **likely** (e.g. `Server: llama.cpp` header, or 401 on a STRATA-owned socket), **generic** (OpenAI-compatible, unnamed), **protected** (401/403), **frontend**. A bare 401 never names a platform.
6. Link platforms to GPU processes through the PID descendant tree and shared systemd unit / container.

Never requested: generate, chat, completion, embed, pull, push, load/unload, delete, copy, create, tokenize, `/api/show` — enforced in code and asserted in tests. No credentials are sent while probing.

## Tests

```bash
.venv/bin/python -m pytest -q
```

112 tests: procfs/cgroup/cmdline/unit-file parsers; fingerprint ladder against local fake HTTP and raw-TCP servers (Ollama, STRATA, llama.cpp, llama-swap, vLLM, generic, 401, HTTPS-only, SSH banner, request cap, frontend, forbidden routes); STRATA telemetry mapping; llama-swap request history, model comparison and unload timer; the snapshot-file contract (`tests/fixtures/strata/`); JSON output; CLI exit codes; Textual pilot runs of every view in demo mode.

## Verified on

| | |
| --- | --- |
| OS | Ubuntu 26.04.1, Python 3.14.4 |
| Libraries | Textual 8.2.8, Rich 15.0.0, nvidia-ml-py 13.615.71, pytest 9.2.0 |
| GPUs | NVIDIA RTX PRO 6000 Blackwell + GeForce RTX 5070 Ti (driver 595.99.02), AMD Granite Ridge iGPU |
| Platform | Ollama 0.40.21 as `ollama.service` on `[::]:11434` — confirmed, loaded model, context length, runner process linked to GPU 0, internal runner port folded |
| Platform | llama-swap v285 as `llama-swap.service` on `[::]:8080` with a llama.cpp `llama-server` runner — confirmed, running model, live decode speed and context use, runner linked to GPU 0, request history of 1,000 requests across 16 models |

**Not yet verified against a live server:** STRATA, standalone llama.cpp, vLLM, SGLang, TGI, LM Studio, KoboldCpp, text-generation-webui, LocalAI, TabbyAPI, Jan, Open WebUI, LiteLLM. Their adapters follow published APIs and are covered by fake-server tests only.

## Repository contents

| Path | Purpose |
| --- | --- |
| `src/stratop/` | Application: `collectors/` (host, processes, NVIDIA, AMD), `discovery/` (sockets, HTTP, engine), `platforms/` (one adapter per platform), `tui/`, `cli.py`, JSON output, demo fixture, snapshot-file reader. |
| `tests/` | pytest suite and STRATA snapshot fixtures. |
| `docs/screenshots/` | Screenshots of the live program used in this README. |

## Safety

Monitoring only: no process control, no model loading, no prompts, no credentials sent during discovery, loopback-only probing, terminal escape sequences stripped from all remote text, and no root required.
