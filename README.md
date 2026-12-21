# Friday

Friday is a Bengaluru metro assistant. Ask how to travel between two places on Namma Metro, and get the route, interchanges, stations travelled, and fare.

Status: Phase 1, English text, in development.

## Setup
1. Copy `.env.example` to `.env`.
2. Fill in `OPENAI_API_KEY` and set `FRIDAY_MODEL` to the exact OpenAI model name for your account.
3. Run:
   ```bash
   python run_terminal.py "SG Palya to Delta Bommasandra"
   ```

Note: API usage depends on your OpenAI plan and rate limits.

## Server
Start the API server:
```bash
uvicorn server.app:app --reload
```

Modes (controlled by `FRIDAY_MODE`, defaults to `recorded` if unset):
- **`recorded`:** serves matching saved traces from `demo/recorded/` (returns HTTP `404` if no trace matches). Never calls the model. Recorded traces in `demo/recorded/` are copied from approved live runs only (the folder starts empty).
- **`live`:** calls `run_agent()` using the provider/model configuration from `agent/loop.py`.

Environment variables:
- `FRIDAY_MODE`: `recorded` (default) or `live`.
- `FRIDAY_ALLOWED_ORIGINS`: comma-separated list of allowed CORS origins (if unset, no cross-origin requests are allowed).
- `FRIDAY_PROVIDER`: `openai` or `gemini` (required in `live` mode).
- `FRIDAY_MODEL`: exact model name for the configured provider (required in `live` mode).
- `OPENAI_API_KEY` / `GEMINI_API_KEY`: API key for the selected provider (required in `live` mode; keep in uncommitted `.env`).

`POST /ask` accepts `{"question": "..."}` (1–300 chars) and is rate-limited in memory to 5 requests per minute per client IP (`HTTP 429` when exceeded). `GET /health` returns `{"status": "ok"}`.

## Data credits
- Route data: [Vonter/bmrcl-gtfs](https://github.com/Vonter/bmrcl-gtfs), unofficial, ODbL-1.0. Derived from BMRCL timetables and OpenStreetMap.
- Spatial data: © OpenStreetMap contributors.
- Fares: BMRCL fare chart, 14.02.2025.

## Disclaimer
Independent project. Not affiliated with or endorsed by BMRCL. Times are approximate. Check official sources before you travel.
