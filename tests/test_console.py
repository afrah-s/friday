"""Console integration tests without Ollama, microphones or Windows speech."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import console


def test_console_assets():
    client = TestClient(console.app)
    assert client.get("/").status_code == 200
    assert "FRIDAY" in client.get("/console.html").text
    assert client.get("/console.css").status_code == 200
    assert client.get("/console.js").status_code == 200


def test_local_agent_journey_is_returned(monkeypatch):
    events = [
        {"tool_name": "plan_route", "result": {
            "legs": [{"line": "Pink"}], "interchanges": [], "stations_travelled": 2,
        }},
        {"tool_name": "get_fare", "result": {"fare_rs": 10, "fare_chart_date": "2025-02-14"}},
    ]
    trace = SimpleNamespace(to_dict=lambda: {"tool_calls": events})
    monkeypatch.setattr(console, "run_local_agent", lambda question, **kwargs: SimpleNamespace(
        answer="Verified answer", trace=trace,
    ))
    response = TestClient(console.app).post("/console-api/ask", json={"question": "A to B"})
    assert response.status_code == 200
    assert response.json()["journey"]["fare_rs"] == 10
    assert response.json()["trace"] == events


def test_ollama_unavailable(monkeypatch):
    def unavailable(question, **kwargs):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(console, "run_local_agent", unavailable)
    response = TestClient(console.app).post("/console-api/ask", json={"question": "A to B"})
    assert response.status_code == 503


def test_speech_returns_wav(monkeypatch):
    monkeypatch.setattr(console, "_synthesize", lambda text: b"RIFF-test")
    response = TestClient(console.app).post("/console-api/speech", json={"text": "Hello"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.content == b"RIFF-test"


def test_empty_audio_is_rejected():
    assert TestClient(console.app).post("/console-api/transcribe", content=b"").status_code == 400


def test_transcription_uses_voice_environment_when_package_missing(monkeypatch):
    monkeypatch.setattr(console.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(console, "_transcribe_in_voice_environment", lambda audio, language: "SG Palya to Bommasandra")
    assert console._transcribe(b"recording") == "SG Palya to Bommasandra"


def test_transcription_returns_worker_text(monkeypatch):
    monkeypatch.setattr(console, "_transcribe", lambda audio, language: "SG Palya to Bommasandra")
    response = TestClient(console.app).post("/console-api/transcribe", content=b"recording")
    assert response.status_code == 200
    assert response.json() == {"text": "SG Palya to Bommasandra"}


def test_console_omits_disclaimers_and_keeps_fare():
    answer = (
        "Board Pink at S.G. Palya.\n"
        "Stations travelled: 14. Base fare: ₹60. "
        "Times are approximate. Fare chart date: 14 Feb 2025."
    )
    cleaned = console._console_answer(answer)
    assert "Base fare: ₹60." in cleaned
    assert "approximate" not in cleaned
    assert "Fare chart" not in cleaned


def test_station_clarification_keeps_other_end_of_journey(monkeypatch, tmp_path):
    original = console.run_local_agent
    monkeypatch.setattr(console, "run_local_agent", lambda question, extract_fn:
                        original(question, extract_fn=extract_fn, trace_dir=tmp_path))
    monkeypatch.setattr(console, "extract_with_ollama", lambda question: (
        console.ExtractedQuery(intent="route", origin="SG Palya", destination="Atlantis Central"),
        "stub",
    ))
    client = TestClient(console.app)
    first = client.post("/console-api/ask", json={"question": "SG Palya to Atlantis Central"})
    pending = first.json()["pending"]
    assert pending == {"origin": "SG Palya", "destination": "Atlantis Central", "missing": "destination"}
    second = client.post("/console-api/ask", json={"question": "Bommasandra", "pending": pending})
    assert second.status_code == 200
    assert second.json()["journey"]["stations_travelled"] == 14
    assert second.json()["pending"] is None


def test_map_contains_station_coordinates_and_edges():
    response = TestClient(console.app).get("/console-api/map")
    assert response.status_code == 200
    data = response.json()
    assert data["stations"] and data["edges"]
    ids = {station["id"] for station in data["stations"]}
    assert all(edge["from"] in ids and edge["to"] in ids for edge in data["edges"])


def test_voice_language_is_validated(monkeypatch):
    monkeypatch.setattr(console, "_transcribe", lambda audio, language: language)
    client = TestClient(console.app)
    assert client.post("/console-api/transcribe?language=kn", content=b"audio").json()["text"] == "kn"
    assert client.post("/console-api/transcribe?language=xx", content=b"audio").status_code == 422


@pytest.mark.parametrize("text", ["MG Road", "Indiranagar", "Silk Board", "S.G. Palya"])
def test_station_reply_accepts_short_station_names(text):
    assert console._is_station_reply(text)


@pytest.mark.parametrize("text", [
    "I would like to visit Indiranagar",  # More than four words
    "MG Road, Bengaluru", "Indiranagar।", "MG Road?", "MG Road!",
    "how far is MG Road", "I need MG Road", "near Indiranagar",
    "मैं MG Road से", "मुझे जाना है", "ನನಗೆ MG Road", "ನಾನು ಹೋಗಬೇಕು",
])
def test_station_reply_rejects_sentences_and_punctuation(text):
    assert not console._is_station_reply(text)


@pytest.mark.parametrize("language,script_word", [("hi", "लाइन"), ("kn", "ಲೈನ್")])
def test_localized_written_route_uses_tool_results(monkeypatch, language, script_word):
    events = [
        {"tool_name": "plan_route", "result": {
            "legs": [{"line": "Pink", "from_station_name": "S.G. Palya",
                      "to_station_name": "Jayadeva Hospital", "stations_in_leg": 1},
                     {"line": "Yellow", "from_station_name": "Jayadeva Hospital",
                      "to_station_name": "Bommasandra", "stations_in_leg": 13}],
            "interchanges": [{"stop_name": "Jayadeva Hospital"}], "stations_travelled": 14,
        }},
        {"tool_name": "get_fare", "result": {"fare_rs": 60}},
    ]
    trace = SimpleNamespace(to_dict=lambda: {"tool_calls": events})
    monkeypatch.setattr(console, "run_local_agent", lambda question, **kwargs:
                        SimpleNamespace(answer="English answer", trace=trace))
    response = TestClient(console.app).post(
        "/console-api/ask", json={"question": "SG Palya to Bommasandra", "language": language}
    )
    assert response.status_code == 200
    answer = response.json()["answer"]
    for expected in (script_word, "Pink", "Yellow", "S.G. Palya", "Jayadeva Hospital",
                     "Bommasandra", "14", "₹60"):
        assert expected in answer


@pytest.mark.parametrize("language,script_text", [("hi", "स्टेशन"), ("kn", "ನಿಲ್ದಾಣ")])
def test_localized_clarification_when_station_missing(monkeypatch, language, script_text):
    trace = SimpleNamespace(to_dict=lambda: {"tool_calls": []})
    monkeypatch.setattr(console, "run_local_agent", lambda question, **kwargs:
                        SimpleNamespace(answer="I could not find a Namma Metro station matching 'Atlantis'. "
                                        "Which station did you mean?", trace=trace))
    response = TestClient(console.app).post(
        "/console-api/ask", json={"question": "Atlantis to MG Road", "language": language}
    )
    assert response.status_code == 200
    assert script_text in response.json()["answer"]
    assert "Atlantis" in response.json()["answer"]


def test_speech_fallback_header(monkeypatch):
    monkeypatch.setattr(console, "_synthesize", lambda text, language, fallback: (b"RIFF-fb", True))
    response = TestClient(console.app).post(
        "/console-api/speech", json={"text": "नमस्ते", "language": "hi", "fallback_text": "Hello"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["X-Friday-Voice-Fallback"] == "1"
    assert response.content == b"RIFF-fb"


def test_english_speech_accepts_plain_bytes(monkeypatch):
    monkeypatch.setattr(console, "_synthesize", lambda text: b"RIFF-en")
    response = TestClient(console.app).post("/console-api/speech", json={"text": "Hello", "language": "en"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert "X-Friday-Voice-Fallback" not in response.headers
    assert response.content == b"RIFF-en"
