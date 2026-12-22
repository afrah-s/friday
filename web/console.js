const $ = id => document.getElementById(id);
const input = $("question"), transcript = $("transcript"), panel = $("panel");
const voiceHero = $("voice-hero"), voiceCanvas = $("voice-canvas");
const mapStage = $("map-stage");
const history = [];
const MEMORY_KEY = "friday-conversation-v1";
const MEMORY_LIMIT = 20;
const SKY_KEY = "friday-sky-mode";
const SKY_MODES = ["auto", "dawn", "day", "sunset", "night"];
const SKY_ICONS = { auto: "⏱", dawn: "🌅", day: "☀️", sunset: "🌇", night: "🌙" };

let lastJourneyQuestion = "";
let pendingJourney = null;
let voiceLanguage = "en";
let skyMode = "auto";
try {
  const storedLang = localStorage.getItem("friday-voice-language");
  if (["en", "hi", "kn"].includes(storedLang)) voiceLanguage = storedLang;
  const storedSky = localStorage.getItem(SKY_KEY);
  if (SKY_MODES.includes(storedSky)) skyMode = storedSky;
} catch {}

let busy = false, recording = null, stream = null, speaking = false;
let context = null, analyser = null, spectrum = null, micSource = null;
let player = null, audioUrl = null, playbackSource = null, currentTab = "journey";
let latest = null, phase = "READY";
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

/* ── Adaptive Time-of-Day Sky Theme ─────────────────────── */
function detectSkyFromClock() {
  const now = new Date();
  const mins = now.getHours() * 60 + now.getMinutes();
  if (mins >= 300 && mins < 480) return "dawn";      // 05:00 - 07:59
  if (mins >= 480 && mins < 1020) return "day";      // 08:00 - 16:59
  if (mins >= 1020 && mins < 1170) return "sunset";  // 17:00 - 19:29
  return "night";                                    // 19:30 - 04:59
}

function applySky() {
  const effective = skyMode === "auto" ? detectSkyFromClock() : skyMode;
  document.documentElement.dataset.sky = effective;
  $("theme-icon").textContent = skyMode === "auto" ? SKY_ICONS[effective] : SKY_ICONS[skyMode];
  $("theme-label").textContent = skyMode === "auto" ? `AUTO · ${effective.toUpperCase()}` : skyMode.toUpperCase();
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.content = { dawn: "#2c244f", day: "#cfe7ff", sunset: "#1d1e48", night: "#070b18" }[effective];
  }
}

$("theme-toggle").addEventListener("click", () => {
  const next = SKY_MODES[(SKY_MODES.indexOf(skyMode) + 1) % SKY_MODES.length];
  skyMode = next;
  try { localStorage.setItem(SKY_KEY, skyMode); } catch {}
  applySky();
});
applySky();
setInterval(() => { if (skyMode === "auto") applySky(); }, 60000);

/* ── Quick Language Toggle Pills (EN / HI / KN) ─────────── */
function syncLangPills() {
  document.querySelectorAll("#lang-pills button").forEach(btn => {
    btn.setAttribute("aria-pressed", String(btn.dataset.lang === voiceLanguage));
  });
}
document.querySelectorAll("#lang-pills button").forEach(btn => {
  btn.addEventListener("click", () => {
    voiceLanguage = btn.dataset.lang;
    try { localStorage.setItem("friday-voice-language", voiceLanguage); } catch {}
    syncLangPills();
  });
});
syncLangPills();

/* ── Audio Context & Analyser ───────────────────────────── */
function audioContext() {
  if (!context) context = new (window.AudioContext || window.webkitAudioContext)();
  if (context.state === "suspended") context.resume().catch(() => {});
  return context;
}
function attachAnalyser(source, output = false) {
  detachAnalyser();
  analyser = audioContext().createAnalyser();
  analyser.fftSize = 256;
  analyser.smoothingTimeConstant = 0.8;
  spectrum = new Uint8Array(analyser.frequencyBinCount);
  source.connect(analyser);
  if (output) analyser.connect(context.destination);
}
function detachAnalyser() {
  if (analyser) analyser.disconnect();
  analyser = null;
  spectrum = null;
}

/* ── Unique Multi-Ribbon Flowing Voice Visualizer ───────── */
const vctx = voiceCanvas.getContext("2d");
let waveTick = 0;

function drawVoiceWave() {
  const rect = voiceCanvas.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(200, Math.round(rect.width * dpr));
  const h = Math.max(60, Math.round(rect.height * dpr));
  if (voiceCanvas.width !== w || voiceCanvas.height !== h) {
    voiceCanvas.width = w;
    voiceCanvas.height = h;
  }

  vctx.clearRect(0, 0, w, h);

  const live = analyser && spectrum && (phase === "LISTENING" || phase === "SPEAKING");
  let energy = 0;
  if (live) {
    analyser.getByteFrequencyData(spectrum);
    let sum = 0;
    const count = Math.floor(spectrum.length * 0.55);
    for (let i = 2; i < count; i++) sum += spectrum[i];
    energy = sum / (count * 255);
  }

  waveTick += reduced.matches ? 0 : phase === "LISTENING" ? 0.09 : phase === "SPEAKING" ? 0.075 : phase === "PROCESSING" ? 0.11 : 0.025;

  const palettes = {
    READY: ["rgba(155,81,224,0.45)", "rgba(56,189,248,0.42)", "rgba(34,197,94,0.34)"],
    LISTENING: ["rgba(34,197,94,0.85)", "rgba(56,189,248,0.78)", "rgba(45,212,191,0.68)"],
    PROCESSING: ["rgba(250,204,21,0.78)", "rgba(245,158,11,0.68)", "rgba(244,63,143,0.58)"],
    SPEAKING: ["rgba(244,63,143,0.82)", "rgba(155,81,224,0.72)", "rgba(56,189,248,0.68)"],
  };
  const colors = palettes[phase] || palettes.READY;
  const midY = h * 0.5;
  const baseAmp = h * (phase === "LISTENING" ? 0.24 + energy * 0.55 : phase === "SPEAKING" ? 0.2 + energy * 0.5 : phase === "PROCESSING" ? 0.18 : 0.10);

  colors.forEach((stroke, idx) => {
    vctx.beginPath();
    const freq = 2.2 + idx * 0.7;
    const speed = waveTick * (1 + idx * 0.25);
    const phaseShift = idx * 1.45;
    for (let x = 0; x <= w; x += 3 * dpr) {
      const nx = x / w;
      const envelope = Math.sin(nx * Math.PI); // taper smoothly at edges
      let mod = Math.sin(nx * Math.PI * freq + speed + phaseShift);
      if (phase === "PROCESSING") {
        const sweep = ((waveTick * 0.35) % 1.4) - 0.2;
        const bump = Math.exp(-Math.pow((nx - sweep) * 7, 2));
        mod *= 0.4 + bump * 1.4;
      }
      if (live) {
        const bin = Math.min(spectrum.length - 1, Math.floor(nx * spectrum.length * 0.55));
        mod *= 0.6 + (spectrum[bin] / 255) * 1.15;
      }
      const y = midY + mod * baseAmp * envelope * (1 - idx * 0.15);
      if (x === 0) vctx.moveTo(x, y);
      else vctx.lineTo(x, y);
    }
    vctx.strokeStyle = stroke;
    vctx.lineWidth = (3.2 - idx * 0.6) * dpr;
    vctx.lineCap = "round";
    vctx.shadowColor = stroke;
    vctx.shadowBlur = 12 * dpr;
    vctx.stroke();
  });
  vctx.shadowBlur = 0;

  requestAnimationFrame(drawVoiceWave);
}
requestAnimationFrame(drawVoiceWave);

function state(value) {
  phase = value;
  voiceHero.dataset.state = value.toLowerCase();
  $("voice-status").textContent = value;
  $("voice-sub").textContent =
    value === "LISTENING" ? "Speak your route…" :
    value === "PROCESSING" ? "Finding best route…" :
    value === "SPEAKING" ? "Speaking answer…" :
    "Local · Offline AI";
  $("mic").classList.toggle("is-listening", value === "LISTENING");
}

/* ── Helpers & Chat Memory ──────────────────────────────── */
function element(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function cleanAnswer(text) {
  return String(text)
    .replace(/\bTimes are approximate\.?\s*/gi, "")
    .replace(/\bFare chart(?: date)?:\s*[^.\n]+\.?\s*/gi, "")
    .trim();
}
function message(role, text) {
  if (role === "FRIDAY") text = cleanAnswer(text);
  const box = element("div", `msg msg-${role.toLowerCase()}`);
  box.append(element("span", "msg-role", role), element("p", "", text));
  transcript.appendChild(box);
  transcript.scrollTop = transcript.scrollHeight;
}
function saveMemory() {
  try { localStorage.setItem(MEMORY_KEY, JSON.stringify(history.slice(-MEMORY_LIMIT))); } catch {}
}
function syncMap(journey) {
  renderMetroMap(mapStage, (from, to) => {
    input.value = "How do I get from " + from + " to " + to + "?";
    $("ask-form").requestSubmit();
  }, journey || null);
}
function restoreMemory() {
  try {
    const saved = JSON.parse(localStorage.getItem(MEMORY_KEY) || "[]");
    if (!Array.isArray(saved)) return;
    for (const entry of saved.slice(-MEMORY_LIMIT)) {
      if (!entry || typeof entry.question !== "string" || typeof entry.answer !== "string") continue;
      history.push(entry);
      message("USER", entry.question);
      message("FRIDAY", cleanAnswer(entry.answer));
      if (entry.journey?.legs?.length && typeof entry.routeQuestion === "string") {
        lastJourneyQuestion = entry.routeQuestion;
      }
    }
    const last = history.at(-1);
    pendingJourney = last?.pending || null;
    if (last?.journey?.legs?.length) {
      latest = last;
      $("results").hidden = false;
      renderResult();
      syncMap(last.journey);
      return;
    }
  } catch {}
  syncMap(null);
}

/* ── Follow-up Detection & Speech ───────────────────────── */
function resolveQuestion(question) {
  const normalized = question.toLowerCase().trim().replace(/[?.!]+$/, "");
  const followUp = /^(how much is (it|the fare)|what is the fare|what's the fare|where do i change( lines| trains)?|where is the interchange|repeat (that|the route)|how many stations( is it)?|show (that|the) route)$/;
  return lastJourneyQuestion && followUp.test(normalized) ? lastJourneyQuestion : question;
}
function followUpAnswer(question, data) {
  if (!data.journey?.legs?.length) return data.answer;
  const normalized = question.toLowerCase().trim();
  if (/^(how much|what's the fare|what is the fare)/.test(normalized) && data.journey.fare_rs != null)
    return "Base fare: ₹" + data.journey.fare_rs + ".";
  if (/^how many stations/.test(normalized))
    return "Stations travelled: " + data.journey.stations_travelled + ".";
  if (/^where (do i change|is the interchange)/.test(normalized)) {
    const changes = data.journey.interchanges || [];
    return changes.length ? "Change at " + changes.map(c => c.stop_name).join(", ") + "."
      : "No interchange is required.";
  }
  return data.answer;
}
function stopSpeech() {
  if (player) { player.pause(); player = null; }
  if (playbackSource) { playbackSource.disconnect(); playbackSource = null; }
  if (audioUrl) { URL.revokeObjectURL(audioUrl); audioUrl = null; }
  if (!recording) { detachAnalyser(); state(busy ? "PROCESSING" : "READY"); }
}
function spokenAnswer(data) {
  if (voiceLanguage === "en") return data.answer;
  const j = data.journey;
  const phrases = voiceLanguage === "hi" ? {
    board: "लाइन पर चढ़ें", to: "तक जाएँ", change: "लाइन बदलें",
    stations: "स्टेशन", fare: "मूल किराया", clarify: "कृपया स्टेशन का नाम स्पष्ट करें।"
  } : {
    board: "ಲೈನ್‌ನಲ್ಲಿ ಹತ್ತಿ", to: "ವರೆಗೆ ಪ್ರಯಾಣಿಸಿ", change: "ಲೈನ್ ಬದಲಿಸಿ",
    stations: "ನಿಲ್ದಾಣಗಳು", fare: "ಮೂಲ ದರ", clarify: "ದಯವಿಟ್ಟು ನಿಲ್ದಾಣದ ಹೆಸರನ್ನು ಸ್ಪಷ್ಟಪಡಿಸಿ."
  };
  if (!j?.legs?.length) return phrases.clarify;
  const legs = j.legs.map((leg, i) =>
    (i ? phrases.change : phrases.board) + " " + leg.line + ". " +
    leg.from_station_name + " — " + leg.to_station_name + " " + phrases.to + ".");
  legs.push(j.stations_travelled + " " + phrases.stations + ".");
  if (j.fare_rs != null) legs.push(phrases.fare + " " + j.fare_rs + ".");
  return legs.join(" ");
}
async function speak(text, fallbackText = null) {
  stopSpeech();
  try {
    const response = await fetch("/console-api/speech", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        text: text.slice(0, 2500),
        language: voiceLanguage,
        fallback_text: fallbackText ? fallbackText.slice(0, 2500) : null
      })
    });
    if (!response.ok) throw new Error("Local speech output is unavailable.");
    if (!speaking || recording) return;
    audioUrl = URL.createObjectURL(await response.blob());
    player = new Audio(audioUrl);
    playbackSource = audioContext().createMediaElementSource(player);
    attachAnalyser(playbackSource, true);
    player.onended = stopSpeech;
    player.onerror = () => { stopSpeech(); message("SYSTEM", "Speech playback failed."); };
    state("SPEAKING");
    await player.play();
  } catch (error) {
    stopSpeech();
    message("SYSTEM", error.message || "Speech playback failed.");
  }
}

/* ── Health Badge ───────────────────────────────────────── */
async function health() {
  const badge = $("connection");
  try {
    const response = await fetch("/console-api/health");
    if (!response.ok) throw new Error();
    const data = await response.json();
    badge.dataset.state = data.ollama ? "online" : "offline";
    badge.lastElementChild.textContent = data.ollama ? "ONLINE" : "NO OLLAMA";
  } catch {
    badge.dataset.state = "offline";
    badge.lastElementChild.textContent = "OFFLINE";
  }
}

/* ── Animated Fare Counter ──────────────────────────────── */
function animateFare(node, target) {
  if (reduced.matches || !Number.isFinite(target)) {
    node.textContent = `₹${target}`;
    return;
  }
  const start = performance.now();
  const duration = 520;
  const tick = now => {
    const t = Math.min(1, (now - start) / duration);
    const eased = 1 - Math.pow(1 - t, 3);
    node.textContent = `₹${Math.round(eased * target)}`;
    if (t < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/* ── Route & Trace Card ─────────────────────────────────── */
function renderResult() {
  const body = $("result-body");
  body.replaceChildren();
  document.querySelectorAll("[data-tab]").forEach(button => {
    button.setAttribute("aria-selected", String(button.dataset.tab === currentTab));
  });
  if (!latest) return;
  if (currentTab === "activity") {
    body.append(element("pre", "trace-output", JSON.stringify(latest.trace, null, 2)));
    return;
  }
  const journey = latest.journey;
  if (!journey?.legs?.length) {
    body.append(element("p", "subtle", "No journey resolved yet. See Friday’s message above."));
    return;
  }
  if (Array.isArray(latest.nearby) && latest.nearby.length) {
    const nearbyBox = element("div", "nearby-box");
    latest.nearby.forEach(note => {
      const row = element("div", "nearby-row");
      row.append(element("span", "nearby-label", `Nearest to ${note.area}: ${note.station} (~${Number(note.distance_km).toFixed(1)} km)`));
      const alts = (note.alternatives || []).filter(s => s.stop_name !== note.station);
      if (alts.length) {
        const chipRow = element("div", "nearby-chips");
        alts.forEach(alt => {
          const btn = element("button", "nearby-chip", `${alt.stop_name} (${Number(alt.distance_km).toFixed(1)} km)`);
          btn.type = "button";
          btn.addEventListener("click", () => {
            const origin = note.role === "origin" ? alt.stop_name : journey.legs[0].from_station_name;
            const dest = note.role === "destination" ? alt.stop_name : journey.legs.at(-1).to_station_name;
            ask(`How do I get from ${origin} to ${dest}?`);
          });
          chipRow.append(btn);
        });
        row.append(chipRow);
      }
      nearbyBox.append(row);
    });
    body.append(nearbyBox);
  }
  const timeline = element("div", "timeline");
  journey.legs.forEach((leg, i) => {
    const item = element("div", "timeline-leg");
    item.style.animationDelay = `${i * 90}ms`;
    const name = String(leg.line).toLowerCase();
    item.dataset.line = ["pink", "yellow", "green", "purple"].includes(name) ? name : "other";
    item.append(element("span", "line-label", leg.line + " Line"),
      element("strong", "", leg.from_station_name + " → " + leg.to_station_name),
      element("small", "", leg.stations_in_leg + (leg.stations_in_leg === 1 ? " station" : " stations")));
    timeline.append(item);
    if (journey.interchanges?.[i]) {
      timeline.append(element("p", "change-label", "◇ Change at " + journey.interchanges[i].stop_name));
    }
  });
  const summary = element("div", "journey-summary");
  const fareEl = element("strong", "", journey.fare_rs == null ? "N/A" : "₹0");
  summary.append(
    element("span", "", `${journey.stations_travelled} stops · ${journey.interchanges?.length || 0} change${(journey.interchanges?.length || 0) === 1 ? "" : "s"}`),
    fareEl
  );
  if (journey.fare_rs != null) animateFare(fareEl, Number(journey.fare_rs));

  const favorite = element("button", "favorite", "♡ Save");
  favorite.type = "button";
  const key = "friday-favorite:" + JSON.stringify(journey.legs.map(l => [l.from_station, l.to_station, l.route_id]));
  const saved = () => { try { return localStorage.getItem(key) === "1"; } catch { return false; } };
  const refreshFavorite = () => {
    favorite.textContent = saved() ? "♥ Saved" : "♡ Save";
    favorite.setAttribute("aria-pressed", String(saved()));
  };
  refreshFavorite();
  favorite.addEventListener("click", () => {
    try { saved() ? localStorage.removeItem(key) : localStorage.setItem(key, "1"); } catch { return; }
    refreshFavorite();
    favorite.classList.remove("splash");
    void favorite.offsetWidth;
    favorite.classList.add("splash");
  });
  body.append(timeline, summary, favorite);
}

/* ── Ask Agent ──────────────────────────────────────────── */
async function ask(question) {
  if (!question || busy || recording) return;
  stopSpeech();
  busy = true;
  $("send").disabled = $("mic").disabled = true;
  state("PROCESSING");
  message("USER", question);
  $("results").hidden = false;
  $("result-body").replaceChildren(element("div", "skeleton", "Finding the best route…"));
  const routeQuestion = resolveQuestion(question);
  try {
    const response = await fetch("/console-api/ask", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({question: routeQuestion, language: voiceLanguage,
        pending: routeQuestion === question ? pendingJourney : null})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Invalid question.");
    latest = data;
    data.answer = cleanAnswer(routeQuestion !== question ? followUpAnswer(question, data) : data.answer);
    pendingJourney = data.pending || null;
    if (data.journey?.legs?.length) lastJourneyQuestion = routeQuestion;
    history.push({question, routeQuestion, answer: data.answer, journey: data.journey, nearby: data.nearby || null, pending: pendingJourney,
      trace: data.trace, at: new Date().toLocaleTimeString()});
    saveMemory();
    message("FRIDAY", data.answer);
    currentTab = "journey";
    renderResult();
    if (data.journey?.legs?.length) syncMap(data.journey);
    if (speaking) await speak(spokenAnswer(data), data.answer);
    health();
  } catch (error) {
    message("SYSTEM", error.message || "Local server unavailable.");
    $("results").hidden = true;
    health();
  } finally {
    busy = false;
    $("send").disabled = $("mic").disabled = false;
    if (phase !== "SPEAKING") state("READY");
  }
}

$("ask-form").addEventListener("submit", event => {
  event.preventDefault();
  const question = input.value.trim();
  if (!question || busy || recording) return;
  input.value = "";
  ask(question);
});

/* ── Microphone Recording ───────────────────────────────── */
$("mic").addEventListener("click", async () => {
  if (recording?.state === "recording") { recording.stop(); return; }
  if (busy) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    message("SYSTEM", "Microphone recording requires a supported browser on localhost.");
    return;
  }
  stopSpeech();
  $("mic").disabled = true;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
    audioContext();
    micSource = context.createMediaStreamSource(stream);
    attachAnalyser(micSource);
    const chunks = [];
    recording = new MediaRecorder(stream);
    const recorder = recording;
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    recorder.onstop = async () => {
      stream.getTracks().forEach(track => track.stop());
      micSource?.disconnect();
      micSource = null;
      detachAnalyser();
      recording = null;
      $("mic").setAttribute("aria-label", "Start recording");
      busy = true;
      $("mic").disabled = $("send").disabled = true;
      state("PROCESSING");
      try {
        const response = await fetch("/console-api/transcribe?language=" + voiceLanguage, {
          method: "POST", body: new Blob(chunks, {type: recorder.mimeType})
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Transcription failed.");
        input.value = data.text || "";
        input.focus();
        if (!data.text) message("SYSTEM", "No speech detected.");
      } catch (error) { message("SYSTEM", error.message); }
      finally {
        busy = false;
        $("mic").disabled = $("send").disabled = false;
        state("READY");
      }
    };
    recorder.start();
    $("mic").setAttribute("aria-label", "Stop recording");
    state("LISTENING");
  } catch {
    stream?.getTracks().forEach(track => track.stop());
    micSource?.disconnect();
    detachAnalyser();
    recording = null;
    state("READY");
    message("SYSTEM", "Microphone unavailable or permission denied.");
  } finally { $("mic").disabled = false; }
});

/* ── Header Buttons & Utility Dialog ────────────────────── */
$("sound").addEventListener("click", () => {
  speaking = !speaking;
  $("sound").setAttribute("aria-pressed", String(speaking));
  $("sound").querySelector("path").setAttribute("d", speaking
    ? "M11 5 6 9H3v6h3l5 4zM15 9a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12"
    : "M11 5 6 9H3v6h3l5 4zM16 9l5 6m0-6-5 6");
  if (!speaking) stopSpeech();
  else audioContext();
});
document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => {
  currentTab = button.dataset.tab;
  renderResult();
}));

function openPanel(kind) {
  const titles = {metrics: "Core Metrics", workflows: "Latest Trace", settings: "System Settings", profile: "Session Info"};
  $("panel-title").textContent = titles[kind];
  const content = $("panel-content");
  content.replaceChildren();
  const p = element("p", "subtle");
  if (kind === "metrics") {
    p.textContent = `Completed requests: ${history.length} · Tool calls: ${history.reduce((sum, e) => sum + (e.trace?.length || 0), 0)} · Sky mode: ${skyMode}`;
  } else if (kind === "workflows") {
    p.textContent = busy ? "Processing request…" : "Latest tool trace:";
    if (history.length) content.append(element("pre", "", JSON.stringify(history.at(-1), null, 2)));
  } else if (kind === "settings") {
    p.textContent = "Voice language and sky theme apply immediately.";
    const label = element("label", "language-setting", "Voice language ");
    const select = element("select");
    for (const [value, name] of [["en", "English"], ["hi", "हिन्दी · Hindi"], ["kn", "ಕನ್ನಡ · Kannada"]]) {
      select.append(new Option(name, value));
    }
    select.value = voiceLanguage;
    select.addEventListener("change", () => {
      voiceLanguage = select.value;
      try { localStorage.setItem("friday-voice-language", voiceLanguage); } catch {}
      syncLangPills();
    });
    label.append(select);
    content.append(label);
    const clear = element("button", "hold-confirm", "Hold to clear conversation memory");
    clear.type = "button";
    let timer = null;
    const cancel = () => { clearTimeout(timer); timer = null; clear.classList.remove("holding"); };
    const start = () => {
      if (timer) return;
      clear.classList.add("holding");
      timer = setTimeout(() => {
        try {
          localStorage.removeItem(MEMORY_KEY);
          history.length = 0; lastJourneyQuestion = ""; pendingJourney = null; latest = null;
          $("results").hidden = true;
          transcript.replaceChildren(element("p", "subtle", "Conversation memory cleared."));
          clear.textContent = "Memory cleared";
          syncMap(null);
        } catch { clear.textContent = "Local storage unavailable"; }
        cancel();
      }, 1200);
    };
    clear.addEventListener("pointerdown", event => { clear.setPointerCapture(event.pointerId); start(); });
    ["pointerup", "pointercancel", "lostpointercapture", "blur"].forEach(name => clear.addEventListener(name, cancel));
    content.append(clear);
  } else {
    p.textContent = "Local offline session · Ollama + Faster Whisper + Namma Metro GTFS · Fares from BMRCL chart (14 Feb 2025).";
  }
  content.prepend(p);
  panel.showModal();
}

document.querySelectorAll("[data-panel]").forEach(button =>
  button.addEventListener("click", () => openPanel(button.dataset.panel)));
$("profile").addEventListener("click", () => openPanel("profile"));
$("close-panel").addEventListener("click", () => panel.close());

restoreMemory();
health();
