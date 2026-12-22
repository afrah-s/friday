# Friday

Friday is a Bengaluru metro assistant. Ask how to travel between two places on Namma Metro, and get the route, interchanges, stations travelled, and fare.

Status: Phase 2 — offline local SLM, offline English voice, FastAPI server, and static web UI.

## Offline Local Mode (Recommended — ₹0, no API key)
Friday uses **Ollama** with `qwen3:1.7b` for single-call structured extraction, then runs verified Python tools (`station_lookup`, `plan_route`, `get_fare`) with a strict fuzzy fallback for spelling/speech typos.

1. Install [Ollama](https://ollama.com/download) and pull the model once:
   ```powershell
   ollama pull qwen3:1.7b
   ```
2. Run in the terminal:
   ```powershell
   python run_terminal.py --local "How do I reach Bommasandra from SG Palya?"
   ```

## Offline Voice Assistant
Uses **Faster Whisper** (`small` multilingual on CPU `int8` by default, so RTX 2050 VRAM stays free for Ollama) and **pyttsx3** offline Windows voices.

1. Create the isolated Python 3.12 voice environment:
   ```powershell
   uv venv .venv-voice --python 3.12
   .\.venv-voice\Scripts\Activate.ps1
   uv pip install faster-whisper sounddevice numpy pyttsx3 pydantic python-dotenv
   ```
2. Start Friday Voice (press `Enter` to talk, type text directly, or `q` to quit):
   ```powershell
   $env:PYTHONIOENCODING='utf-8'
   python run_voice.py
   ```

Useful flags: `--model base.en|small`, `--device cpu|cuda`, `--list-voices`, `--voice-index <n>`, `--rate <wpm>`, `--no-trace`, `--no-tts`.

## Cloud Live Mode (Optional)
1. Copy `.env.example` to `.env`.
2. Set `FRIDAY_PROVIDER` (`openai` or `gemini`), `FRIDAY_MODEL` (exact model name), and `OPENAI_API_KEY` or `GEMINI_API_KEY`.
3. Run:
   ```powershell
   python run_terminal.py "SG Palya to Delta Bommasandra"
   ```

Note: API usage depends on your provider plan and rate limits.

## Server & Web UI
Start the API server:
```powershell
$env:FRIDAY_MODE="local"   # recorded (default), local, or live
$env:FRIDAY_ALLOWED_ORIGINS="http://127.0.0.1:5500"
uvicorn server.app:app --host 127.0.0.1 --port 8000 --reload
```

Serve the static `web/` frontend in a second terminal and open `http://127.0.0.1:5500`:
```powershell
python -m http.server 5500 --bind 127.0.0.1 --directory web
```

Modes (controlled by `FRIDAY_MODE`, defaults to `recorded` if unset):
- **`recorded`:** serves matching saved traces from `demo/recorded/` (returns HTTP `404` if no trace matches). Never calls a model. Recorded traces are copied from approved live runs only.
- **`local`:** calls `run_local_agent()` via local Ollama (`FRIDAY_LOCAL_MODEL`, default `qwen3:1.7b`). No API key required.
- **`live`:** calls `run_agent()` using the cloud provider/model configuration from `agent/loop.py`.

Environment variables:
- `FRIDAY_MODE`: `recorded` (default), `local`, or `live`.
- `FRIDAY_LOCAL_MODEL`: Ollama model name for `local` mode (default `qwen3:1.7b`).
- `FRIDAY_ALLOWED_ORIGINS`: comma-separated list of allowed CORS origins (if unset, no cross-origin requests are allowed).
- `FRIDAY_PROVIDER`: `openai` or `gemini` (required in `live` mode).
- `FRIDAY_MODEL`: exact model name for the configured provider (required in `live` mode).
- `OPENAI_API_KEY` / `GEMINI_API_KEY`: API key for the selected provider (required in `live` mode; keep in uncommitted `.env`).

`POST /ask` accepts `{"question": "..."}` (1–300 chars) and is rate-limited in memory to 5 requests per minute per client IP (`HTTP 429` when exceeded). `GET /health` returns `{"status": "ok"}`.

## Tests
```powershell
python -m pytest -v
```

## Data credits
- Route data: [Vonter/bmrcl-gtfs](https://github.com/Vonter/bmrcl-gtfs), unofficial, ODbL-1.0. Derived from BMRCL timetables and OpenStreetMap.
- Spatial data: © OpenStreetMap contributors.
- Fares: BMRCL fare chart, 14.02.2025.

## Disclaimer
Independent project. Not affiliated with or endorsed by BMRCL. Times are approximate. Check official sources before you travel.
