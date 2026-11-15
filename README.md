# LM Runner

A local LLM studio built around one idea: go from a raw Hugging Face repo to a quantized
GGUF that actually fits *your* machine, without leaving the app.

LM Runner downloads llama.cpp binaries, clones HF repos, converts them to F16 GGUF,
quantizes to any bit size, serves the model behind an OpenAI-compatible API, and puts a
web UI, a desktop window and a CLI on top. Long work (downloads, conversions, chats) runs
as persistent background jobs you can pause, stop the server for, and resume later.

> Requires **Python 3.11+**. Inference runs through
> [llama.cpp](https://github.com/ggml-org/llama.cpp), which LM Runner downloads on demand
> — you never compile anything by hand.

---

## Highlights

- **Hardware-aware downloads.** Before cloning, LM Runner reads GGUF metadata (or
  estimates from parameter count), computes the weights + KV-cache footprint for your
  context size, and rates the model `excellent` / `ok` / `slow` / `blocked` against your
  VRAM and RAM. Blocked repos are refused unless you explicitly opt in.
- **Full quantization pipeline.** `safetensors` → F16 GGUF (`convert_hf_to_gguf.py`) →
  `llama-quantize`, with optional `llama-imatrix` calibration. 15 quant targets from
  `IQ2_XXS` to `Q8_0`, each with a size estimate before you commit.
- **Resumable jobs.** Every download, conversion and generation is a persisted job with a
  live progress bar. Kill the server mid-job and it comes back as `interrupted`, ready to
  resume.
- **OpenAI-compatible API.** `/v1/chat/completions`, `/v1/completions`, `/v1/models`,
  `/v1/embeddings` — point any OpenAI client at `http://127.0.0.1:8765/v1`.
- **Agentic chat.** A prompt-based `tool_call` loop that works with weak local models *and*
  external APIs, with file, shell, RAG, skill and web tools.
- **Local RAG.** BM25 retrieval over your documents — no embedding model required.
- **Skills.** Markdown files with frontmatter that inject standing instructions into a
  chat, invocable as slash commands.
- **External providers too.** OpenAI-compatible, OpenRouter, Anthropic and Gemini
  endpoints can drive the same agent/RAG UI.
- **Runs like a desktop app.** Edge app-mode window, `.lnk` shortcut, Start Menu autostart
  and a Windows tray icon — no installer.

---

## Install

```bash
git clone https://github.com/VathanarubanShayarukshan/LM-Runner.git
cd LM-Runner
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux / macOS

pip install -e .
```

Then fetch a llama.cpp runtime — CPU is enough to start:

```bash
lmrunner backend install cpu            # or: vulkan | cuda
lmrunner backend toolchain install      # only needed for HF -> GGUF conversion
```

Runtimes come from official `ggml-org/llama.cpp` GitHub releases and land in
`data/bin/<release-tag>-<variant>/`. The conversion toolchain is the llama.cpp *source*
archive plus a private virtualenv under `data/toolchain/`, kept isolated so its
dependencies never collide with LM Runner's own.

## Quick start

```bash
lmrunner open        # start the background server and open the app window
```

| URL | What |
| --- | --- |
| `http://127.0.0.1:8765` | Web UI — chat, models, quantize, jobs, knowledge, skills, settings |
| `http://127.0.0.1:8765/docs` | Interactive OpenAPI docs |
| `http://127.0.0.1:8765/redoc` | ReDoc |

A short tour:

```bash
lmrunner status
lmrunner search "qwen2.5 coder" --gguf
lmrunner pull Qwen/Qwen2.5-Coder-7B-Instruct --quant Q4_K_M
lmrunner quantize ./my-f16-model --quant Q3_K_M --imatrix
lmrunner chat
```

---

## CLI

`lmrunner` is an HTTP client for the local server; any command that needs one starts it in
the background automatically.

| Command | Purpose |
| --- | --- |
| `lmrunner serve [--host --port --api-key --reload --tray]` | Run the server in the foreground |
| `lmrunner open` | Ensure the server is up, open the app window |
| `lmrunner status` / `lmrunner stop` | Server + hardware info / shut it down |
| `lmrunner search <query> [--gguf] [--limit]` | Search Hugging Face |
| `lmrunner pull <url\|org/repo> [--file --quant --mode --force]` | Hardware-check, then download a GGUF or clone a repo |
| `lmrunner quantize <id\|path\|url> [--quant --imatrix --calibration --name]` | Convert and/or quantize |
| `lmrunner models list\|import\|load\|unload\|remove\|export` | Manage the local library |
| `lmrunner jobs list\|show\|pause\|resume\|cancel [id]` | Inspect and steer background jobs |
| `lmrunner backend status\|install\|toolchain` | Manage llama.cpp binaries and the converter |
| `lmrunner desktop install\|remove\|autostart\|open\|icon` | Windows integration |
| `lmrunner chat [model]` / `lmrunner run "<prompt>"` | Streaming terminal chat / one-shot prompt |

`pull --mode convert` clones the raw repo and quantizes it yourself; `--mode full` just
downloads an already-quantized GGUF file.

---

## How quantization works

Models ship at 16-bit weights. `llama-quantize` drops precision per weight, trading size
and speed against accuracy:

```
HF repo (safetensors, 16-bit)
   └─ convert_hf_to_gguf.py ─► F16 GGUF ─► llama-quantize ─► Q4_K_M / IQ3_S / …
                                             └─ llama-imatrix (optional calibration)
```

Built-in targets: `Q2_K`, `Q3_K_S`, `Q3_K_M`, `Q3_K_L`, `IQ2_XXS`, `IQ2_XS`, `IQ2_S`,
`IQ3_XXS`, `IQ3_S`, `IQ3_M`, `IQ4_XS`, `Q4_K_M`, `Q5_K_M`, `Q6_K`, `Q8_0`.

The `IQ*` formats compress harder but lean heavily on importance matrices, so pass
`--imatrix` (or tick it in the UI) when using them. Without your own calibration file, LM
Runner builds one from the enabled RAG documents and falls back to bundled sample text.

Because conversions are jobs, the UI shows download, extraction and per-phase conversion
progress, and you can pause or resume at any point.

---

## HTTP API

`/api/*` is LM Runner-specific, `/v1/*` is OpenAI-shaped.

| Area | Routes |
| --- | --- |
| System | `GET /api/health` · `GET /api/system` · `GET\|PATCH /api/settings` · `GET /api/logs` · `GET /api/events` (SSE) |
| Models | `GET /api/models` · `GET /api/models/{id}` · `GET /api/models/{id}/check` · `POST /api/models/import\|upload\|scan` · `POST /api/models/{id}/load\|unload` · `DELETE /api/models/{id}` · `POST /api/models/{id}/export` |
| Hugging Face | `GET /api/hf/search` · `GET /api/hf/model` · `POST /api/hf/resolve` · `GET /api/hf/check` · `POST /api/hf/download` |
| Quantize / backend | `GET /api/quantize/options` · `POST /api/quantize` · `POST /api/backend/install` · `GET\|POST /api/backend/toolchain` · `GET /api/backend/logs` |
| Chat & jobs | `POST /api/chat` · `GET\|POST /api/chats` · `GET\|PATCH\|DELETE /api/chats/{id}` · `POST /api/chats/{id}/resume` · `GET /api/jobs` · `GET /api/jobs/{id}` · `POST /api/jobs/{id}/pause\|resume\|cancel` |
| RAG & skills | `GET\|POST /api/rag/kbs` · `POST /api/rag/kbs/{id}/upload\|ingest` · `POST /api/rag/search` · `GET\|POST\|PUT\|DELETE /api/skills` |
| Extras | `POST /api/attachments` · `POST /api/websearch` · `POST /api/fetch` · `POST /api/providers/test` · `POST /api/desktop/shortcut\|autostart` · `POST /api/open-folder` |

OpenAI-compatible example:

```bash
curl http://127.0.0.1:8765/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your key>" \
  -d '{"model": "<model id>", "messages": [{"role":"user","content":"hi"}], "stream": true}'
```

Any OpenAI client works unchanged — set the base URL to `http://127.0.0.1:8765/v1`. The
`model` field accepts a bare id, `local:<id>`, or `ext:<provider>:<model>` to route
through an external provider. If an API key is set in Settings, every `/api` and `/v1`
request must present it as `X-API-Key` or `Authorization: Bearer <key>`.

---

## Agent mode

The agent uses a prompt-based tool protocol rather than native function calling, so it
works with small local models that only emit text. It answers with:

```text
<tool_call>{"name": "web_search", "arguments": {"query": "latest llama.cpp release"}}</tool_call>
```

LM Runner runs the tool, appends a `TOOL RESULT` message and loops until the model answers
normally or hits the step budget (`agent_max_steps`, default **6**). The parser is
 forgiving: it accepts raw blocks, fenced JSON and OpenAI-style `tool_calls`.

| Tool | What it does |
| --- | --- |
| `current_time` | Local date and time |
| `list_files` / `read_file` / `write_file` | Browse and edit the workspace folder |
| `run_command` | Execute a shell command |
| `rag_search` | Query attached knowledge bases |
| `use_skill` | Pull in a named skill's instructions |
| `web_search` / `fetch_url` | Live search and page fetch, when web access is on |

File tools are sandboxed to `data/workspace/`. `web_search` defaults to DuckDuckGo and
needs no key; Tavily, Brave and Serper work when you add one in Settings.

---

## RAG and skills

**RAG** is lexical, not vector: documents are chunked (~900 characters with 140 of
overlap) and scored with Okapi BM25, so there is no embedding model to configure and
retrieval stays fully offline. Ingested formats include `.txt`, Markdown, source code,
CSV/TSV, HTML, XML, `.docx` and PDF. Chunks live in SQLite; originals are copied under
`data/knowledge/`.

**Skills** are plain Markdown files in `skills/` with two frontmatter fields:

```markdown
---
name: Code Reviewer
description: Review code for bugs, security issues and maintainability.
---

- Start with correctness and security; then performance; then style.
```

Enable a skill per chat to inject it as standing context, or call it inline as a slash
command. Three examples ship with the repo: `code-reviewer`, `web-researcher` and
`tamil-writer`.

---

## External providers

Local GGUF models are not the only option. Settings → Providers registers remote backends
typed `openai` (any OpenAI-compatible `base_url`), `openrouter`, `anthropic` or `gemini`.
Chat and agent runs pick one with `ext:<provider>:<model>`, so an agent can plan with a
strong hosted model and answer with a local one. `POST /api/providers/test` verifies a key
before you save it.

---

## Desktop mode (Windows)

- `lmrunner open` launches the server detached with `pythonw.exe` and opens an
  **Edge app-mode window** (`msedge --app=http://127.0.0.1:8765`) with its own profile in
  `data/browser-profile/`. If Edge is missing it falls back to the default browser.
- `lmrunner desktop install` writes an `.lnk` to the Desktop (registry-resolved, so it
  follows OneDrive redirection); `desktop autostart on` drops one in
  `Start Menu\Programs\Startup`.
- Background launches get a **tray icon** — open the window, reveal the models folder, or
  quit. `desktop icon` regenerates the `assets/lmrunner.ico` derivative.

On Linux and macOS the server, CLI, API and jobs all work; `desktop install` and the tray
are Windows-only, and `open` uses your default browser.

---

## Configuration

Settings persist in SQLite and are editable from the UI or `PATCH /api/settings`. The
ones that change behaviour most:

| Key | Default | Meaning |
| --- | --- | --- |
| `host` / `port` | `127.0.0.1` / `8765` | Bind address. `0.0.0.0` exposes the API to your LAN — set `api_key` first |
| `api_key` | *(empty)* | Required on `/api` and `/v1` when set |
| `gpu_only` | `true` | Refuse CPU backends and offload nothing to system RAM |
| `backend_preference` | `auto` | `auto` / `cpu` / `vulkan` / `cuda` |
| `context_size` | `4096` | Drives the KV-cache half of every compatibility estimate |
| `hf_token` | *(empty)* | Only needed for gated or private repos |
| `allow_unsafe_download` | `false` | Lets `--force` override a `blocked` verdict |
| `agent_max_steps` | `6` | Tool-call budget per turn |
| `rag_top_k` | `5` | Chunks injected into a prompt |
| `auto_load_last` | `false` | Reload the previous model at startup |

Three environment variables relocate storage — `LMRUNNER_HOME`, `LMRUNNER_DATA` and
`LMRUNNER_MODELS`. Set `LMRUNNER_MODELS` to a shared path to point two installs at one
model library.

---

## Project layout

```
lmrunner/
  api.py             FastAPI app: every live route, SSE progress, static UI
  cli.py             argparse CLI, job progress bars
  config.py          paths, defaults, env overrides
  store.py           SQLite schema and access layer
  jobs.py            persistent job manager (pause / resume / cancel)
  job_runners.py     per-type job implementations
  llama_backend.py   release download, extraction, llama-server lifecycle
  quantizer.py       toolchain bootstrap, F16 conversion, quantization, imatrix
  hf.py              Hugging Face hub client
  hardware.py        CPU/GPU detection and the compatibility verdict
  model_registry.py  GGUF and repo registration, scanning
  gguf.py            GGUF metadata reader
  engine.py          streaming across local + external providers
  agent.py           tool-call protocol and execution
  rag.py             extraction, chunking, BM25 search
  skills.py          Markdown skills and slash commands
  websearch.py       DuckDuckGo / Tavily / Brave / Serper
  attachments.py     uploaded files for chats
  desktop.py         shortcut, autostart, detached server, Edge window
  tray.py            Windows notification-area icon
web/                 vanilla JS single-page UI (no build step)
skills/              example skill files
assets/              application icon
```

`routes_chat.py`, `routes_models.py`, `routes_openai.py` and `routes_rag.py` are an
unfinished split of `api.py`. They are **not** registered on the app and nothing imports
them — ignore them when reading the code.

## Why `models/` and `data/` are gitignored

`models/` holds multi-gigabyte GGUF weights and HF clones that any user can re-download.
`data/` is runtime state, and it is private: `data/lmrunner.db` stores your API key, HF
token and provider credentials plus chat history, `data/browser-profile/` holds browser
cookies, and `data/bin/` and `data/toolchain/` are hundreds of megabytes of downloaded
llama.cpp binaries. Both trees are recreated on first run.

---

## Development

```bash
pip install -e .
lmrunner serve --reload --log-level info
```

The server has no build step: `web/` is plain ES modules served statically, and Python
changes hot-reload with `--reload`. Logs go to `data/logs/server.log` (also `GET /api/logs`).

Runtime dependencies are only FastAPI, Uvicorn, httpx, psutil, Jinja2, python-multipart,
pypdf and PyYAML.

## Known limitations

- GPU detection shells out to `nvidia-smi` and Windows WMI, so AMD/most-Intel-GPU paths
  fall back to Vulkan or CPU; there is no Metal build target yet.
- Compatibility estimates for non-GGUF repos are derived from parameter count and are a
  guess, not a measurement — the verdict refines itself after conversion.
- Quantization quality is llama.cpp's; LM Runner orchestrates the toolchain and does not
  retrain or recalibrate weights.
- `run_command` in agent mode is real shell access. Do not expose the server to a network
  you do not trust without an `api_key`.

## License

No license file has been chosen yet — all rights reserved by the author by default. Add a
`LICENSE` before you want others to use this legally.
