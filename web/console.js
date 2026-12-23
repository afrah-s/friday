const $ = id => document.getElementById(id);
const API_BASE = location.hostname.endsWith(".pages.dev") ? "https://friday-1-wss1.onrender.com" : "";
const input = $("question"), transcript = $("transcript"), panel = $("panel");
const voiceCanvas = $("voice-canvas"), floatDock = $("float-dock");
const dockVoice = $("ask-form"), dockProgress = $("dock-progress");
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
let mapController = null;
try {
  const storedLang = localStorage.getItem("friday-voice-language");
  if (["en", "hi", "kn"].includes(storedLang)) voiceLanguage = storedLang;
  const storedSky = localStorage.getItem(SKY_KEY);
  if (SKY_MODES.includes(storedSky)) skyMode = storedSky;
} catch {}

let busy = false, recording = null, stream = null, speaking = false;
let context = null, analyser = null, spectrum = null, micSource = null;
let player = null, audioUrl = null, playbackSource = null;
let latest = null, phase = "READY";
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

/* ── Adaptive Time-of-Day Sky Theme ─────────────────────── */
function detectSkyFromClock() {
  const now = new Date();
  const mins = now.getHours() * 60 + now.getMinutes();
  if (mins >= 300 && mins < 480) return "dawn";
  if (mins >= 480 && mins < 1020) return "day";
  if (mins >= 1020 && mins < 1170) return "sunset";
  return "night";
}
function applySky() {
  const effective = skyMode === "auto" ? detectSkyFromClock() : skyMode;
  document.documentElement.dataset.sky = effective;
  $("theme-icon").textContent = SKY_ICONS[skyMode === "auto" ? effective : skyMode];
  $("theme-toggle").title = `Sky: ${skyMode.toUpperCase()} (${effective}) — click to switch`;
}
$("theme-toggle").addEventListener("click", () => {
  skyMode = SKY_MODES[(SKY_MODES.indexOf(skyMode) + 1) % SKY_MODES.length];
  try { localStorage.setItem(SKY_KEY, skyMode); } catch {}
  applySky();
});
applySky();
setInterval(() => { if (skyMode === "auto") applySky(); }, 60000);

/* ── Quick Language Pills ───────────────────────────────── */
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

/* ── Tabs inside Left Floating Card ─────────────────────── */
function setTab(tab) {
  document.querySelectorAll("[data-tab]").forEach(btn => {
    btn.setAttribute("aria-selected", String(btn.dataset.tab === tab));
  });
  ["steps", "chat"].forEach(name => {
    const view = $("view-" + name);
    if (view) view.hidden = name !== tab;
  });
}
document.querySelectorAll("[data-tab]").forEach(btn => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});

/* ── Dock Mode Switch (Voice ↔ Route Progress) ──────────── */
function setDockMode(mode) {
  floatDock.dataset.mode = mode;
  dockVoice.hidden = mode === "progress";
  dockProgress.hidden = mode !== "progress";
  const backBtn = $("voice-to-route");
  if (backBtn) backBtn.hidden = mode !== "voice" || !latest?.journey?.legs?.length;
}
$("dock-to-voice").addEventListener("click", () => {
  mapController?.pause();
  setDockMode("voice");
  input.focus();
});
$("voice-to-route").addEventListener("click", () => {
  if (latest?.journey?.legs?.length) setDockMode("progress");
});

/* ── Flowing Symmetric Siri-Style Wave around Orb ───────── */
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

const vctx = voiceCanvas.getContext("2d");
let waveTick = 0;
function drawVoiceWave() {
  const w = voiceCanvas.width, h = voiceCanvas.height;
  vctx.clearRect(0, 0, w, h);
  const live = analyser && spectrum && (phase === "LISTENING" || phase === "SPEAKING");
  let energy = 0;
  if (live) {
    analyser.getByteFrequencyData(spectrum);
    let sum = 0;
    const count = Math.floor(spectrum.length * 0.5);
    for (let i = 2; i < count; i++) sum += spectrum[i];
    energy = sum / (count * 255);
  }
  waveTick += reduced.matches ? 0 : phase === "LISTENING" ? 0.14 : phase === "SPEAKING" ? 0.11 : phase === "PROCESSING" ? 0.16 : 0.035;
  const palettes = {
    READY: ["rgba(167,139,250,0.65)", "rgba(56,189,248,0.45)"],
    LISTENING: ["rgba(52,211,153,0.9)", "rgba(56,189,248,0.8)"],
    PROCESSING: ["rgba(250,204,21,0.85)", "rgba(244,63,143,0.7)"],
    SPEAKING: ["rgba(244,63,143,0.9)", "rgba(168,85,247,0.8)"],
  };
  const midY = h / 2;
  const amp = h * (phase === "LISTENING" ? 0.22 + energy * 0.45 : phase === "SPEAKING" ? 0.20 + energy * 0.4 : phase === "PROCESSING" ? 0.16 : 0.09);

  (palettes[phase] || palettes.READY).forEach((color, idx) => {
    vctx.beginPath();
    for (let x = 0; x <= w; x += 4) {
      const nx = x / w;
      const distCenter = Math.abs(nx - 0.5) * 2;
      const env = Math.pow(Math.max(0, 1 - distCenter), 1.4);
      const y = midY + Math.sin(nx * 14 + waveTick * (idx ? -1.3 : 1) + idx * 1.8) * amp * env;
      if (x === 0) vctx.moveTo(x, y); else vctx.lineTo(x, y);
    }
    vctx.strokeStyle = color;
    vctx.lineWidth = idx ? 3 : 5;
    vctx.lineCap = "round";
    vctx.shadowColor = color;
    vctx.shadowBlur = 12;
    vctx.stroke();
  });
  vctx.shadowBlur = 0;
  requestAnimationFrame(drawVoiceWave);
}
requestAnimationFrame(drawVoiceWave);

function state(value) {
  phase = value;
  floatDock.dataset.state = value.toLowerCase();
  $("voice-status").textContent = value === "READY" ? "AI VOICE" : value;
  $("mic").classList.toggle("is-listening", value === "LISTENING");
}

/* ── Helpers ────────────────────────────────────────────── */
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

function renderNearbyStrip(noteList, onPick) {
  const strip = $("nearby-strip");
  strip.replaceChildren();
  if (!noteList?.length) { strip.hidden = true; return; }
  strip.hidden = false;
  noteList.forEach(note => {
    strip.append(element("span", "nearby-label", note.label || `Nearest to ${note.area}: ${note.station} (~${Number(note.distance_km).toFixed(1)} km)`));
    const chipRow = element("div", "nearby-chips");
    (note.alternatives || []).forEach((alt, i) => {
      const btn = element("button", i === 0 ? "nearby-chip is-primary" : "nearby-chip",
        `${alt.stop_name} (${Number(alt.distance_km).toFixed(1)} km)`);
      btn.type = "button";
      btn.addEventListener("click", () => onPick(alt, note));
      chipRow.append(btn);
    });
    strip.append(chipRow);
  });
}

/* ── Animated Route Steps & Summary ─────────────────────── */
function renderJourneyCard(data) {
  const stepsView = $("view-steps");
  stepsView.replaceChildren();
  const favBtn = $("save-fav");

  const journey = data?.journey;
  if (!journey?.legs?.length) {
    $("summary-text").textContent = "No route resolved";
    favBtn.hidden = true;
    stepsView.append(element("p", "empty-hint", data?.answer || "Ask Friday or pick two stations."));
    return;
  }

  // Summary strip: ₹fare · N stops · M changes
  const changes = journey.interchanges?.length || 0;
  const fareStr = journey.fare_rs == null ? "Fare N/A" : `₹${journey.fare_rs}`;
  const sumEl = $("summary-text");
  sumEl.replaceChildren(
    document.createTextNode(`${fareStr} `),
    element("span", "muted", `· ${journey.stations_travelled} stops · ${changes} change${changes === 1 ? "" : "s"}`)
  );

  // Save favorite chip.
  favBtn.hidden = false;
  const key = "friday-favorite:" + JSON.stringify(journey.legs.map(l => [l.from_station, l.to_station, l.route_id]));
  const saved = () => { try { return localStorage.getItem(key) === "1"; } catch { return false; } };
  const refreshFav = () => {
    favBtn.textContent = saved() ? "♥ Saved" : "♡ Save";
    favBtn.setAttribute("aria-pressed", String(saved()));
  };
  refreshFav();
  favBtn.onclick = () => {
    try { saved() ? localStorage.removeItem(key) : localStorage.setItem(key, "1"); } catch { return; }
    refreshFav();
  };

  // Nearby area alternatives.
  if (Array.isArray(data.nearby) && data.nearby.length) {
    renderNearbyStrip(data.nearby, (alt, note) => {
      const origin = note.role === "origin" ? alt.stop_name : journey.legs[0].from_station_name;
      const dest = note.role === "destination" ? alt.stop_name : journey.legs.at(-1).to_station_name;
      ask(`How do I get from ${origin} to ${dest}?`);
    });
  } else {
    renderNearbyStrip(null);
  }

  // Live station-by-station tracker gets populated by onProgress from the map.
  const crumbRow = element("div", "line-crumbs");
  crumbRow.id = "line-crumbs";
  journey.legs.forEach((leg, i) => {
    const ln = String(leg.line).toLowerCase();
    const chip = element("span", `crumb-chip crumb-${ln}`, leg.line);
    crumbRow.append(chip);
    if (i < journey.legs.length - 1) crumbRow.append(element("span", "crumb-arrow", "→"));
  });
  const track = element("div", "track-list");
  track.id = "live-track-list";
  stepsView.append(crumbRow, track);
}

let _lastTrackKey = "";
let _lastActiveStopIdx = -1;
function updateLiveTrack(flatStops, activeStopIdx) {
  const container = $("live-track-list");
  if (!container || !Array.isArray(flatStops) || !flatStops.length) return;
  const key = flatStops.map(s => `${s.id}:${s.lKey}`).join("|");
  if (key !== _lastTrackKey) {
    _lastTrackKey = key;
    _lastActiveStopIdx = -1;
    container.replaceChildren();
    flatStops.forEach((st, idx) => {
      const row = element("div", "track-stop");
      row.dataset.stopIdx = String(idx);
      row.style.setProperty("--sc", st.color);
      if (st.isInterchange) row.classList.add("is-interchange");
      if (st.isOrigin) row.classList.add("is-origin");
      if (st.isDest) row.classList.add("is-dest");
      const dot = element("span", "track-dot");
      const body = element("div", "track-body");
      const title = st.isInterchange ? `Change at ${st.name}` : st.name;
      body.append(element("span", "track-name", title));
      if (st.isOrigin) body.append(element("span", "track-sub", `Board ${st.line} Line`));
      else if (st.isInterchange) body.append(element("span", "track-sub", `Transfer to ${st.nextLine} Line`));
      else if (st.isDest) body.append(element("span", "track-sub", "Destination"));
      else body.append(element("span", "track-sub", `${st.line} Line`));
      row.append(dot, body);
      container.append(row);
    });
  }
  if (activeStopIdx === _lastActiveStopIdx) return;
  _lastActiveStopIdx = activeStopIdx;
  const rows = container.querySelectorAll(".track-stop");
  rows.forEach((row, idx) => {
    row.classList.toggle("is-passed", idx < activeStopIdx);
    row.classList.toggle("is-current", idx === activeStopIdx);
    row.classList.toggle("is-upcoming", idx > activeStopIdx);
  });
  const activeRow = rows[activeStopIdx];
  if (activeRow) {
    activeRow.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

/* ── Follow-ups, Speech & Health ────────────────────────── */
function resolveQuestion(question) {
  const n = question.toLowerCase().trim().replace(/[?.!]+$/, "");
  const followUp = /^(how much is (it|the fare)|what is the fare|what's the fare|where do i change( lines| trains)?|where is the interchange|repeat (that|the route)|how many stations( is it)?|show (that|the) route)$/;
  return lastJourneyQuestion && followUp.test(n) ? lastJourneyQuestion : question;
}
function followUpAnswer(question, data) {
  if (!data.journey?.legs?.length) return data.answer;
  const n = question.toLowerCase().trim();
  if (/^(how much|what's the fare|what is the fare)/.test(n) && data.journey.fare_rs != null)
    return "Base fare: ₹" + data.journey.fare_rs + ".";
  if (/^how many stations/.test(n)) return "Stations travelled: " + data.journey.stations_travelled + ".";
  if (/^where (do i change|is the interchange)/.test(n)) {
    const ch = data.journey.interchanges || [];
    return ch.length ? "Change at " + ch.map(c => c.stop_name).join(", ") + "." : "No interchange required.";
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
  const p = voiceLanguage === "hi"
    ? { board: "लाइन पर चढ़ें", to: "तक जाएँ", change: "लाइन बदलें", stations: "स्टेशन", fare: "मूल किराया", clarify: "कृपया स्टेशन का नाम स्पष्ट करें।" }
    : { board: "ಲೈನ್‌ನಲ್ಲಿ ಹತ್ತಿ", to: "ವರೆಗೆ ಪ್ರಯಾಣಿಸಿ", change: "ಲೈನ್ ಬದಲಿಸಿ", stations: "ನಿಲ್ದಾಣಗಳು", fare: "ಮೂಲ ದರ", clarify: "ದಯವಿಟ್ಟು ನಿಲ್ದಾಣದ ಹೆಸರನ್ನು ಸ್ಪಷ್ಟಪಡಿಸಿ." };
  if (!j?.legs?.length) return p.clarify;
  const legs = j.legs.map((l, i) => `${i ? p.change : p.board} ${l.line}. ${l.from_station_name} — ${l.to_station_name} ${p.to}.`);
  legs.push(`${j.stations_travelled} ${p.stations}.`);
  if (j.fare_rs != null) legs.push(`${p.fare} ${j.fare_rs}.`);
  return legs.join(" ");
}
async function speak(text, fallbackText = null) {
  stopSpeech();
  try {
    const res = await fetch(API_BASE + "/console-api/speech", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        text: text.slice(0, 2500),
        language: voiceLanguage,
        fallback_text: fallbackText ? fallbackText.slice(0, 2500) : null,
      })
    });
    if (!res.ok) throw new Error("Local speech output is unavailable.");
    if (!speaking || recording) return;
    audioUrl = URL.createObjectURL(await res.blob());
    player = new Audio(audioUrl);
    playbackSource = audioContext().createMediaElementSource(player);
    attachAnalyser(playbackSource, true);
    player.onended = stopSpeech;
    player.onerror = () => { stopSpeech(); message("SYSTEM", "Speech playback failed."); };
    state("SPEAKING");
    await player.play();
  } catch (err) { stopSpeech(); message("SYSTEM", err.message || "Speech playback failed."); }
}
async function health() {
  const dot = $("status-dot"), text = $("status-text");
  try {
    const res = await fetch(API_BASE + "/console-api/health");
    if (!res.ok) throw new Error();
    const data = await res.json();
    dot.className = "status-dot is-online";
    text.textContent = data.ollama ? "ONLINE · LOCAL" : "ONLINE · FAST";
  } catch {
    dot.className = "status-dot is-offline";
    text.textContent = "OFFLINE";
  }
}

/* ── Ask Agent ──────────────────────────────────────────── */
async function ask(question) {
  if (!question || busy || recording) return;
  stopSpeech();
  setDockMode("voice");
  busy = true;
  $("send").disabled = $("mic").disabled = true;
  state("PROCESSING");
  message("USER", question);
  const routeQuestion = resolveQuestion(question);
  try {
    const res = await fetch(API_BASE + "/console-api/ask", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        question: routeQuestion, language: voiceLanguage,
        pending: routeQuestion === question ? pendingJourney : null,
      })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Invalid question.");
    latest = data;
    data.answer = cleanAnswer(routeQuestion !== question ? followUpAnswer(question, data) : data.answer);
    pendingJourney = data.pending || null;
    if (data.journey?.legs?.length) lastJourneyQuestion = routeQuestion;
    history.push({ question, routeQuestion, answer: data.answer, journey: data.journey, nearby: data.nearby || null, pending: pendingJourney, trace: data.trace });
    saveMemory();
    message("FRIDAY", data.answer);
    renderJourneyCard(data);
    if (data.journey?.legs?.length) {
      setTab("steps");
      mapController?.setJourney(data.journey);
      setDockMode("progress");
    } else {
      setTab("chat");
      mapController?.setJourney(null);
    }
    if (speaking) await speak(spokenAnswer(data), data.answer);
    health();
  } catch (err) {
    message("SYSTEM", err.message || "Local server unavailable.");
    setTab("chat");
    health();
  } finally {
    busy = false;
    $("send").disabled = $("mic").disabled = false;
    if (phase !== "SPEAKING") state("READY");
  }
}

dockVoice.addEventListener("submit", e => {
  e.preventDefault();
  const q = input.value.trim();
  if (!q || busy || recording) return;
  input.value = "";
  ask(q);
});

/* ── Microphone ─────────────────────────────────────────── */
$("mic").addEventListener("click", async () => {
  if (recording?.state === "recording") { recording.stop(); return; }
  if (busy) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    message("SYSTEM", "Microphone recording requires a supported browser on localhost.");
    setTab("chat");
    return;
  }
  stopSpeech();
  $("mic").disabled = true;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioContext();
    micSource = context.createMediaStreamSource(stream);
    attachAnalyser(micSource);
    const chunks = [];
    recording = new MediaRecorder(stream);
    const recorder = recording;
    recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    recorder.onstop = async () => {
      stream.getTracks().forEach(t => t.stop());
      micSource?.disconnect(); micSource = null;
      detachAnalyser(); recording = null;
      busy = true; $("mic").disabled = $("send").disabled = true;
      state("PROCESSING");
      try {
        const res = await fetch(API_BASE + "/console-api/transcribe?language=" + voiceLanguage, {
          method: "POST", body: new Blob(chunks, { type: recorder.mimeType })
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Transcription failed.");
        input.value = data.text || "";
        input.focus();
        if (!data.text) { message("SYSTEM", "No speech detected."); setTab("chat"); }
      } catch (err) { message("SYSTEM", err.message); setTab("chat"); }
      finally { busy = false; $("mic").disabled = $("send").disabled = false; state("READY"); }
    };
    recorder.start();
    state("LISTENING");
  } catch {
    stream?.getTracks().forEach(t => t.stop());
    micSource?.disconnect(); detachAnalyser(); recording = null;
    state("READY"); message("SYSTEM", "Microphone unavailable or permission denied."); setTab("chat");
  } finally { $("mic").disabled = false; }
});

/* ── Sound & Dialogs ────────────────────────────────────── */
$("sound").addEventListener("click", () => {
  speaking = !speaking;
  $("sound").setAttribute("aria-pressed", String(speaking));
  $("sound").querySelector("path").setAttribute("d", speaking
    ? "M11 5 6 9H3v6h3l5 4zM15 9a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12"
    : "M11 5 6 9H3v6h3l5 4zM16 9l5 6m0-6-5 6");
  if (!speaking) stopSpeech(); else audioContext();
});

function openPanel(kind) {
  $("panel-title").textContent = kind === "settings" ? "Settings" : "Session Info";
  const content = $("panel-content");
  content.replaceChildren();
  if (kind === "settings") {
    const label = element("label", "language-setting", "Voice language ");
    const select = element("select");
    for (const [v, n] of [["en", "English"], ["hi", "हिन्दी · Hindi"], ["kn", "ಕನ್ನಡ · Kannada"]]) select.append(new Option(n, v));
    select.value = voiceLanguage;
    select.addEventListener("change", () => {
      voiceLanguage = select.value;
      try { localStorage.setItem("friday-voice-language", voiceLanguage); } catch {}
      syncLangPills();
    });
    label.append(select);
    content.append(
      element("p", "subtle", `Requests: ${history.length} · Sky mode: ${skyMode}`),
      label
    );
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
          transcript.replaceChildren(element("p", "subtle", "Memory cleared."));
          $("view-steps").replaceChildren(element("p", "empty-hint", "Ask Friday below or pick two stations."));
          $("summary-text").textContent = "Select stations or ask Friday";
          $("save-fav").hidden = true;
          renderNearbyStrip(null);
          mapController?.setJourney(null);
          setDockMode("voice");
          clear.textContent = "Memory cleared";
        } catch { clear.textContent = "Storage unavailable"; }
        cancel();
      }, 1200);
    };
    clear.addEventListener("pointerdown", e => { clear.setPointerCapture(e.pointerId); start(); });
    ["pointerup", "pointercancel", "lostpointercapture", "blur"].forEach(n => clear.addEventListener(n, cancel));
    content.append(clear);
  } else {
    content.append(element("p", "subtle",
      "Local offline session · Ollama + Faster Whisper + Namma Metro GTFS · Base fares from BMRCL chart (14 Feb 2025)."));
  }
  panel.showModal();
}
$("open-settings").addEventListener("click", () => openPanel("settings"));
$("profile").addEventListener("click", () => openPanel("profile"));
$("close-panel").addEventListener("click", () => panel.close());

/* ── Animated Welcome Card Intro ────────────────────────── */
const INTRO_KEY = "friday-intro-dismissed";
const introOverlay = $("intro-overlay");
const introCard = introOverlay?.querySelector(".intro-card");
const introSkip = $("intro-skip");

// Subtle physical 3D glass tilt following pointer on desktop.
if (introCard) {
  introOverlay.addEventListener("pointermove", e => {
    if (reduced.matches || e.pointerType === "touch") return;
    const r = introCard.getBoundingClientRect();
    const px = (e.clientX - (r.left + r.width / 2)) / (r.width / 2);
    const py = (e.clientY - (r.top + r.height / 2)) / (r.height / 2);
    introCard.style.setProperty("--rx", `${(-py * 3.8).toFixed(2)}deg`);
    introCard.style.setProperty("--ry", `${(px * 4.5).toFixed(2)}deg`);
  });
  introOverlay.addEventListener("pointerleave", () => {
    introCard.style.setProperty("--rx", "0deg");
    introCard.style.setProperty("--ry", "0deg");
  });
}

function showIntro() {
  if (!introOverlay) return;
  try { if (introSkip) introSkip.checked = localStorage.getItem(INTRO_KEY) === "1"; } catch {}
  if (introCard) {
    introCard.style.setProperty("--rx", "0deg");
    introCard.style.setProperty("--ry", "0deg");
  }
  introOverlay.classList.remove("is-hidden");
}
function hideIntro() {
  if (!introOverlay) return;
  try {
    if (introSkip?.checked) localStorage.setItem(INTRO_KEY, "1");
    else localStorage.removeItem(INTRO_KEY);
  } catch {}
  introOverlay.classList.add("is-hidden");
}
$("intro-start")?.addEventListener("click", hideIntro);
$("open-intro")?.addEventListener("click", showIntro);
introOverlay?.addEventListener("click", e => { if (e.target === introOverlay) hideIntro(); });
try {
  if (localStorage.getItem(INTRO_KEY) === "1" && introOverlay) {
    introOverlay.classList.add("is-hidden");
  }
} catch {}

/* ── One-tap Starter Chips + Help Popover ───────────────── */
document.querySelectorAll(".starter-chips .chip").forEach(chip => {
  chip.addEventListener("click", () => {
    if (chip.dataset.action === "near-me") {
      $("near-me")?.click();
      return;
    }
    const { from, to } = chip.dataset;
    if (from && to) ask(`How do I get from ${from} to ${to}?`);
  });
});

// Quiet sidebar footer ? popover toggle.
const helpBtn = $("help-btn");
const helpPopover = $("help-popover");
helpBtn?.addEventListener("click", e => {
  e.stopPropagation();
  if (helpPopover) helpPopover.hidden = !helpPopover.hidden;
});
document.addEventListener("click", () => {
  if (helpPopover) helpPopover.hidden = true;
});

/* ── Boot: Init Map + Restore Last Route ────────────────── */
(async () => {
  try {
    mapController = await initMetroMap($("map-stage"), {
      onJourney: (from, to) => ask(`How do I get from ${from} to ${to}?`),
      onProgress: ({ active, pct, legIdx, activeStopIdx, flatStops, label, status }) => {
        if (!active) return;
        if (pct !== undefined) {
          $("prog-fill").style.width = `${Math.max(0, Math.min(100, pct)).toFixed(1)}%`;
          $("prog-dot").style.left = `${Math.max(0, Math.min(100, pct)).toFixed(1)}%`;
        }
        if (label) $("prog-label").textContent = label;
        if (status) $("prog-status").textContent = status;
        if (flatStops && activeStopIdx !== undefined) {
          updateLiveTrack(flatStops, activeStopIdx);
        }
        document.querySelectorAll(".step-card").forEach(card => {
          card.classList.toggle("is-active", Number(card.dataset.legIdx) === legIdx);
        });
      },
      onNearby: ({ stations, error, select }) => {
        if (error) {
          message("SYSTEM", error);
          setTab("chat");
          return;
        }
        renderNearbyStrip(
          [{ label: "Nearest stations (GPS):", alternatives: stations }],
          alt => select(alt.stop_id)
        );
      },
    });
  } catch (err) {
    console.error("Map init failed:", err);
  }

  try {
    const saved = JSON.parse(localStorage.getItem(MEMORY_KEY) || "[]");
    if (Array.isArray(saved) && saved.length) {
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
        renderJourneyCard(last);
        mapController?.setJourney(last.journey);
        setDockMode("progress");
      }
    }
  } catch {}
  health();
})();
