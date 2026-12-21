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

## Data credits
- Route data: [Vonter/bmrcl-gtfs](https://github.com/Vonter/bmrcl-gtfs), unofficial, ODbL-1.0. Derived from BMRCL timetables and OpenStreetMap.
- Spatial data: © OpenStreetMap contributors.
- Fares: BMRCL fare chart, 14.02.2025.

## Disclaimer
Independent project. Not affiliated with or endorsed by BMRCL. Times are approximate. Check official sources before you travel.
