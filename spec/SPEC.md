# Friday: Bengaluru Metro Assistant. Build Spec

## 1. Goal
Friday is an AI agent that answers how to travel between two places on Namma Metro. It returns the route, interchanges, number of stations travelled, and fare. Phase 1 is English text in the terminal. Voice (English, then Hindi, then Kannada) comes later.

## 2. Non-negotiable rules
1. Fares come only from `data/fares/bmrcl_2025-02-14.csv`, through `get_fare`. No fare is hardcoded or computed by the model.
2. The model never invents station names, IDs, routes, or fares. Every fact comes from a tool result.
3. Route planning minimises interchanges first, then stations travelled.
4. Unknown or ambiguous input returns an explicit error or a clarifying question. Never a guessed value.
5. Every answer says times are approximate and cites the fare chart date (14 Feb 2025).
6. Every tool call and result is written to the trace log.
7. Discounts are applied on top of the base fare as a percentage. They are not part of the fare table.
8. Commit only after review approval. One commit per approved module. Never commit data/gtfs/, .env, or virtual environments.
9. Fare source: BMRCL fare chart dated 14 Feb 2025 (`data/fares/bmrcl_2025-02-14.csv`) is the only fare source. Google Maps fare figures are not used. Sir M. Visvesvaraya to Swami Vivekananda Road (7 stations) is ₹40 per the chart; the Google figure of ₹70 is recorded as an unexplained discrepancy and does not change the system's answer.

## 3. Data
| File | Source | Notes |
|---|---|---|
| `data/fares/bmrcl_2025-02-14.csv` | BMRCL fare chart, 14.02.2025 | Official. Transcribed from PDF. |
| `data/gtfs/` | Vonter/bmrcl-gtfs (ODbL) | Unofficial. Stations, lines, stop order, approximate times. Download script if not committed. |

Known stop IDs for tests:
- S.G. Palya = `SGRC`
- Delta Electronics Bommasandra = `BMSD`

## 4. Architecture
```
User text
  → Agent (LLM chooses tools)
      → station_lookup(name)        → candidate stop IDs
      → plan_route(origin, dest)    → legs, interchanges, stations travelled
      → get_fare(stations, ...)     → fare from CSV
  → Answer (built only from tool results)
  → Trace log (every call + result)
```

## 5. Modules
```
friday/
  data/fares/bmrcl_2025-02-14.csv
  data/gtfs/                 (download script or committed feed)
  core/
    gtfs_loader.py           load stops, routes, trips, stop_times
    stations.py              station_lookup(text) -> candidates
    routes.py                plan_route(origin_id, dest_id) -> Route
    fares.py                 get_fare(stations, same_station, time_band, card_type)
  agent/
    tools.py                 tool schemas, Pydantic models
    loop.py                  model <-> tools, max steps
    trace.py                 event log
  tests/
    test_fares.py            every CSV row, same-station, discounts
    test_routes.py           golden routes
    test_stations.py         name resolution
    golden.json              golden questions and expected results
  run_terminal.py
  README.md
  spec/SPEC.md
```

## 6. Behaviour details
- **station_lookup:** match on normalised names (case, punctuation, "Delta Bommasandra" → BMSD). Return all candidates with stop IDs if ambiguous. Use GTFS `stops.txt` only.
- **plan_route:** build a graph from GTFS trip stop sequences. Use parent station IDs. Return legs (line, from, to, stop count), interchange stations, total stations travelled (excluding the boarding station).
- **get_fare:** look up the row for stations travelled. Same station entry and exit returns ₹10. More than 30 returns the ">30" row. Discounts are a separate function with time band and card type.
- **Time bands:** non-peak is start of service to 08:00, 12:00 to 16:00, and 21:00 to end of service. Everything else is peak.
- **Discounts:** Mon to Sat: 5% peak, 10% non-peak (smart card / NCMC). Sundays and 26 Jan, 15 Aug, 2 Oct: 10% all day.

## 7. Acceptance criteria (Phase 1)
- [ ] All 30 fare rows and the same-station row pass in `test_fares.py`.
- [ ] Golden: S.G. Palya → Delta Electronics Bommasandra = Pink, change at Jayadeva Hospital, Yellow after, 14 stations travelled, base fare ₹60.
- [ ] "Delta Bommasandra" and "Bommasandra" resolve to BMSD. "SG Palya" resolves to SGRC.
- [ ] Golden: Sir M. Visvesvaraya → Swami Vivekananda Road, 7 stations, chart fare ₹40. Marked as an OPEN item (Google Maps showed ₹70). Do not silently pass or fail.
- [ ] No fare or station ID appears in code except via the loader and CSV.
- [ ] Unknown station returns an error, and Friday asks the user to clarify.
- [ ] Trace log records every tool call.

## 8. Known open items (do not resolve silently)
1. Fare conflict: chart ₹40 for 7 stations vs Google ₹70 on the same trip.
2. Interchange counting: assumed one journey. Confirm with BMRCL.
3. Chart currency: dated Feb 2025. Check for newer fares.
4. Discount rules: implement but mark as unverified against official text.
5. Live train times: out of scope.

## 9. Out of scope for Phase 1
Voice, Hindi, Kannada, web UI, live arrivals, buses, autos, ticket booking, payments.

## 10. Build order
1. Skeleton and GTFS loader. Stop and send file tree.
2. Station lookup and tests.
3. Fare module and tests (Codex builds `fares.py` and `test_fares.py` from this spec).
4. Route planner and golden route tests.
5. Agent loop, three tools, trace log, terminal chat.
6. Golden set run and AgentProof report.

## 11. Credits (must appear in README)
- Route data: Vonter/bmrcl-gtfs, unofficial, ODbL-1.0. Derived from BMRCL timetables and OpenStreetMap.
- Spatial data: © OpenStreetMap contributors.
- Fares: BMRCL fare chart, 14.02.2025.
- Independent project. Not affiliated with or endorsed by BMRCL.
