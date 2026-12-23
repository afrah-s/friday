# Friday — Bengaluru Namma Metro Assistant

An AI-powered, offline-capable transit assistant for **Bengaluru Namma Metro** that returns verified routes, fewest-interchange transfers, station counts, and official fares — animated live across real Bengaluru streets.

**[Live Demo → friday-7f0.pages.dev](https://99f48fbe.friday-7f0.pages.dev/)**

![Platform](https://img.shields.io/badge/platform-Web%20%7C%20Windows%20Local-0f172a?style=flat-square)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-3776ab?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Data](https://img.shields.io/badge/fares-BMRCL%2014%20Feb%202025-f59e0b?style=flat-square)
![Cost](https://img.shields.io/badge/inference-%E2%82%B90%20Local%20%2F%20Fast%20Path-22c55e?style=flat-square)

---

## Highlights

- **Real Bengaluru Map & Curved Tracks** — Pure-JS Web Mercator map over OpenStreetMap tiles with exact GTFS `shapes.txt` rail curves (87/87 segments, 1,170 track points — no diagonal shortcuts).
- **Live Metro Animation** — Realistic single-frame top-down Namma Metro train with line-color livery (`Purple`, `Green`, `Yellow`, `Pink`), smooth forward motion, interchange fade handoffs, freeze-frame **Pause / Play**, and **Replay**.
- **Station-by-Station Live Tracker** — Left frosted-glass panel highlights every passed stop, pulses the current station, flags interchanges, and auto-scrolls in sync with the train.
- **Adaptive Day / Night Sky** — Automatically shifts between **Dawn**, **Day**, **Sunset**, and **Night** palettes based on local time (with manual toggle).
- **Nearby Area & GPS Support** — Ask *"I am in Koramangala, go to Electronic City"* or *"I'm near Jayanagar 4th block, go to SG Palya"*, or tap **◎ Near me** to rank the closest metro stations by Haversine distance.
- **Zero-LLM Fast Path** — Standard English route queries resolve in `~5 ms` without needing an LLM or GPU; messy phrasing, Hindi, and Kannada fall through seamlessly to local **Ollama (`qwen3:1.7b`)**.
- **Offline Multilingual Voice (Local)** — **Faster Whisper** (`small`) speech recognition for English, Hindi, and Kannada, plus a warm persistent Windows WinRT **Indian English (`Microsoft Heera`)** TTS worker (`~0.16s` warm, `<1ms` cached).
- **Verified Facts Only** — Every station ID, route, and fare comes strictly from deterministic Python tools backed by GTFS and the official BMRCL fare CSV — never invented by a model.

---

## Live Demo

| Component | URL | Notes |
|---|---|---|
| **Frontend (Cloudflare Pages)** | [https://99f48fbe.friday-7f0.pages.dev/](https://99f48fbe.friday-7f0.pages.dev/) | Clean SPA, zero build step, HTTPS (GPS enabled) |
| **Backend API (Render)** | `https://friday-1-wss1.onrender.com` | FastAPI + GTFS + zero-LLM fast path (free tier may take ~20–30s on cold start) |

Try these directly on the live link:
- `SG Palya to Whitefield`
- `I am in Koramangala, go to Electronic City`
- `How do I reach Bommasandra from SG Palya?`
- Click **◎ Near me** for GPS-based nearest stations

---

## Architecture

```mermaid
flowchart LR
    U[User · Web / Voice / Terminal] --> FP[Zero-LLM Fast Parser]
    FP -->|Standard EN route| T
    FP -->|Natural / HI / KN| LLM[Local Ollama · qwen3:1.7b]
    LLM --> T[Deterministic Python Tools]
    subgraph T[Core Modules]
        S[core/stations.py<br/>GTFS Parent Lookup]
        N[core/nearby.py<br/>Areas CSV + Haversine]
        R[core/routes.py<br/>Fewest Changes, Then Stops]
        F[core/fares.py<br/>BMRCL CSV Lookup]
    end
    T --> A[Verified Answer + Trace Log]
    A --> UI[Live OSM Map + Station Tracker]
```

---

## Project Structure

```text
friday/
├── core/
│   ├── gtfs_loader.py       # Loads GTFS stops, routes, trips, stop_times
│   ├── stations.py          # Normalised parent-station lookup + abbreviations
│   ├── nearby.py            # Haversine nearest-station & offline area lookup
│   ├── routes.py            # Priority-queue router (min interchanges, then stops)
│   └── fares.py             # Official BMRCL fare CSV + time-band discounts
├── agent/
│   ├── tools.py             # Pydantic tool schemas & execution wrappers
│   ├── loop.py              # Cloud provider agent loop + system rules
│   ├── local_slm.py         # Local Ollama qwen3:1.7b extractor + fuzzy fallback
│   └── trace.py             # Per-run JSON tool-call trace logger
├── server/
│   ├── console.py           # FastAPI host, fast parser, nearby, voice & CORS
│   ├── metro_map.py         # GTFS shapes.txt curved edge geometry builder
│   └── app.py               # Trace-explorer API (recorded / local / live modes)
├── voice/
│   ├── stt.py               # Offline Faster Whisper transcription
│   └── tts.py               # Speech text formatting & offline TTS helpers
├── web/
│   ├── index.html           # Flagship floating map UI (Cloudflare Pages entry)
│   ├── console.html         # Local console alias
│   ├── console.css          # Adaptive sky theme, glass UI, 3D intro card
│   ├── console.js           # Voice wave, live tracker, chips, memory, API client
│   └── metro-map.js         # Web Mercator OSM tiles + curved track train engine
├── data/
│   ├── fares/bmrcl_2025-02-14.csv
│   └── areas/bengaluru_areas.csv
├── scripts/
│   └── download_gtfs.py     # Downloads Vonter/bmrcl-gtfs into data/gtfs/
├── tests/                   # 195+ pytest unit & integration tests
├── render.yaml              # Render Blueprint config
└── spec/SPEC.md             # Non-negotiable build rules & open items
```

---

## Run Locally

### 1. Setup
```powershell
git clone https://github.com/afrah-s/friday.git
cd friday
pip install -r requirements.txt
python scripts/download_gtfs.py
```

### 2. Start the Interactive Web App
```powershell
python -m uvicorn server.console:app --host 127.0.0.1 --port 8765
```
Open `http://127.0.0.1:8765` (standard English routes work immediately with zero API keys or GPU).

### 3. Optional: Local AI (Ollama) for Hindi, Kannada & Free-Form Speech
```powershell
ollama pull qwen3:1.7b
```
- **Terminal:** `python run_terminal.py --local "How do I reach Bommasandra from SG Palya?"`
- **Voice (separate env):** create `.venv-voice` with `faster-whisper sounddevice numpy pyttsx3 pydantic python-dotenv`, then run `python run_voice.py`.
- **Male Indian voice (Windows):** set `$env:FRIDAY_TTS_VOICE = "Ravi"` before starting uvicorn (defaults to `Heera`, `en-IN`).

### 4. Tests
```powershell
python -m pytest -v
```

---

## Rules & Known Open Items

Full rules are tracked in [spec/SPEC.md](spec/SPEC.md):
- Fares come **only** from `data/fares/bmrcl_2025-02-14.csv` via `get_fare`.
- Unknown or ambiguous stations return explicit clarifying prompts — never guessed routes.
- **Open discrepancy:** Sir M. Visvesvaraya → Swami Vivekananda Road (7 stops) is `₹40` on the 14 Feb 2025 chart (recorded as an open item; Google Maps displayed `₹70`).
- **Interchange counting:** assumed single journey; multi-line golden fares are marked provisional pending official confirmation.
- **Chart currency:** verify against newer BMRCL notices before relying on fares.
- **Live train times:** out of scope; scheduled/estimated times are approximate.

---

## Data Credits

- **Route data:** [Vonter/bmrcl-gtfs](https://github.com/Vonter/bmrcl-gtfs), unofficial, licensed **ODbL-1.0**. Derived from BMRCL timetables and OpenStreetMap.
- **Spatial data:** © OpenStreetMap contributors.
- **Fares:** BMRCL fare chart, **14.02.2025**.

## Disclaimer

Independent project. **Not affiliated with or endorsed by BMRCL.** Times are approximate. Check official sources before you travel.
