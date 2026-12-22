"""Local speech worker for the isolated Friday voice environment.

One JSON request and response per line. Keep the model loaded between requests.
Audio stays on this computer and model downloads are disabled.
"""

import base64
import json
import os
import sys


def main():
    from faster_whisper import WhisperModel
    from server.audio_decode import decode_recording
    from voice.stt import build_station_prompt

    device = os.getenv("FRIDAY_WHISPER_DEVICE", "cpu")
    model = None
    prompt = None
    for line in sys.stdin:
        try:
            request = json.loads(line)
            audio = base64.b64decode(request["audio"], validate=True)
            if model is None:
                model = WhisperModel(
                    os.getenv("FRIDAY_WHISPER_MODEL_PATH", "small"),
                    device=device,
                    compute_type=os.getenv(
                        "FRIDAY_WHISPER_COMPUTE", "int8_float16" if device == "cuda" else "int8"
                    ),
                    local_files_only=True,
                )
                prompt = f"Namma Metro: {build_station_prompt()}."
            samples = decode_recording(audio)
            segments, _ = model.transcribe(
                samples, language=request.get("language", "en"), vad_filter=True, initial_prompt=prompt
            )
            response = {"text": " ".join(s.text.strip() for s in segments).strip()}
        except Exception as exc:
            response = {"error": type(exc).__name__}
        print(json.dumps(response, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
