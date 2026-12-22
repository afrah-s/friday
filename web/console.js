const $ = id => document.getElementById(id);
const orb = $("orb"), svg = $("waveform"), input = $("question");
const transcript = $("transcript"), panel = $("panel");
const history = [];
const MEMORY_KEY = "friday-conversation-v1";
const MEMORY_LIMIT = 20;
let lastJourneyQuestion = "";
let pendingJourney = null;
let voiceLanguage = "en";
try {
  const stored = localStorage.getItem("friday-voice-language");
  if (["en", "hi", "kn"].includes(stored)) voiceLanguage = stored;
} catch {}
let busy = false, recording = null, stream = null, speaking = false;
let context = null, analyser = null, spectrum = null, micSource = null;
let player = null, audioUrl = null, playbackSource = null, currentTab = "journey";
let latest = null, phase = "READY", frame = 0;
let lastDraw = -Infinity, lastPhase = "";
const strokes = [];

function audioContext() {
  if (!context) context = new (window.AudioContext || window.webkitAudioContext)();
  if (context.state === "suspended") context.resume().catch(() => {});
  return context;
}
function attachAnalyser(source, output = false) {
  detachAnalyser();
  analyser = audioContext().createAnalyser();
  analyser.fftSize = 256;
  analyser.smoothingTimeConstant = .78;
  spectrum = new Uint8Array(analyser.frequencyBinCount);
  source.connect(analyser);
  if (output) analyser.connect(context.destination);
}
function detachAnalyser() {
  if (analyser) analyser.disconnect();
  analyser = null;
  spectrum = null;
}
for (let i = 0; i < 180; i++) {
  const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
  line.setAttribute("stroke", "#ffb52d");
  line.setAttribute("stroke-width", "1.25");
  line.setAttribute("stroke-linecap", "round");
  svg.appendChild(line);
  strokes.push(line);
}
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
function draw(ms) {
  if (ms - lastDraw < 32 || (reduced.matches && lastPhase === phase)) {
    frame = requestAnimationFrame(draw);
    return;
  }
  lastDraw = ms;
  lastPhase = phase;
  const live = analyser && spectrum && (phase === "LISTENING" || phase === "SPEAKING");
  if (live) analyser.getByteFrequencyData(spectrum);
  for (let i = 0; i < strokes.length; i++) {
    const a = i * Math.PI / 90;
    const pulse = Math.pow(Math.max(0, Math.cos(a * 10)), 8);
    const level = live ? spectrum[2 + Math.floor((i % 90) / 90 * (spectrum.length * .6))] / 255 : 0;
    const travel = phase === "PROCESSING" && !reduced.matches
      ? Math.pow(Math.max(0, Math.cos(a - ms / 300)), 8) * 22 : 0;
    const idle = 3.5 + 17 * pulse + 2 * Math.pow(Math.sin(a * 7), 2);
    const length = idle + (reduced.matches ? 0 : level * 34 + travel);
    const inner = 119 - length * .4, outer = 119 + length * .6;
    const line = strokes[i];
    line.setAttribute("x1", 150 + Math.cos(a) * inner);
    line.setAttribute("y1", 150 + Math.sin(a) * inner);
    line.setAttribute("x2", 150 + Math.cos(a) * outer);
    line.setAttribute("y2", 150 + Math.sin(a) * outer);
  }
  frame = requestAnimationFrame(draw);
}
frame = requestAnimationFrame(draw);
function state(value) {
  phase = value;
  orb.dataset.state = value.toLowerCase();
  $("orb-label").textContent = value;
}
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
  const p = element("p");
  p.append(element("span", "speaker", role + ": "), document.createTextNode(text));
  transcript.appendChild(p);
  transcript.scrollTop = transcript.scrollHeight;
}
function saveMemory() {
  try {
    localStorage.setItem(MEMORY_KEY, JSON.stringify(history.slice(-MEMORY_LIMIT)));
  } catch { /* Storage may be unavailable or full. */ }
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
    }
  } catch { /* Ignore invalid or unavailable stored history. */ }
}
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
async function speak(text) {
  stopSpeech();
  try {
    const response = await fetch("/console-api/speech", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text: text.slice(0, 2500), language: voiceLanguage})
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
    body.append(element("p", "subtle", "No journey was resolved. See Friday’s response above."));
    return;
  }
  const timeline = element("div", "timeline");
  journey.legs.forEach((leg, i) => {
    const item = element("div", "timeline-leg");
    const name = String(leg.line).toLowerCase();
    item.dataset.line = ["pink", "yellow", "green", "purple"].includes(name) ? name : "other";
    item.append(element("span", "line-label", leg.line + " Line"),
      element("strong", "", leg.from_station_name + " → " + leg.to_station_name),
      element("small", "subtle", leg.stations_in_leg + " stations"));
    timeline.append(item);
    if (journey.interchanges?.[i]) {
      timeline.append(element("p", "change-label", "◇ Change at " + journey.interchanges[i].stop_name));
    }
  });
  const summary = element("div", "journey-summary");
  summary.append(element("span", "", journey.stations_travelled + " stations"),
    element("span", "", (journey.interchanges?.length || 0) + " changes"),
    element("strong", "", journey.fare_rs == null ? "Fare unavailable" : "₹" + journey.fare_rs));
  const favorite = element("button", "favorite", "♡ Save journey");
  favorite.type = "button";
  const key = "friday-favorite:" + JSON.stringify(journey.legs.map(l => [l.from_station, l.to_station, l.route_id]));
  const saved = () => { try { return localStorage.getItem(key) === "1"; } catch { return false; } };
  const refreshFavorite = () => {
    favorite.textContent = saved() ? "♥ Saved" : "♡ Save journey";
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
  const mapBtn = element("button", "favorite", "◎ View on map");
  mapBtn.type = "button";
  mapBtn.addEventListener("click", () => {
    openPanel("map", mapBtn, journey);
  });
  if (Array.isArray(latest.nearby) && latest.nearby.length) {
    const nearbyBox = element("div", "nearby-box");
    latest.nearby.forEach(note => {
      const row = element("div", "nearby-row");
      row.append(
        element(
          "span",
          "nearby-label",
          `Nearest to ${note.area}: ${note.station} (~${Number(note.distance_km).toFixed(1)} km)`
        )
      );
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
  body.append(timeline, summary, favorite, mapBtn);
}
async function ask(question) {
  if (!question || busy || recording) return;
  stopSpeech();
  if (/^(what did (i|we) (ask|say|talk about)( earlier| before| last time)?|what was my (last|previous) question|show (my |our )?(chat|conversation) history)[?.!]*$/i.test(question.trim())) {
    message("USER", question);
    const recent = history.slice(-5).map(entry => entry.question);
    const answer = recent.length ? "Your recent questions were:\n" + recent.join("\n") : "I have no saved conversation yet.";
    message("FRIDAY", answer);
    if (speaking) await speak(answer);
    return;
  }
  busy = true;
  $("ask-form").dataset.busy = "true";
  $("send").disabled = $("mic").disabled = true;
  state("PROCESSING");
  message("USER", question);
  $("results").hidden = false;
  $("result-body").replaceChildren(element("div", "skeleton", "Resolving journey…"));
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
    if (data.journey?.legs?.length) {
      openPanel("map", $("terminal"), data.journey);
    }
    if (speaking) await speak(spokenAnswer(data));
    health();
  } catch (error) {
    message("SYSTEM", error.message || "Local server unavailable.");
    $("results").hidden = true;
    health();
  } finally {
    busy = false;
    delete $("ask-form").dataset.busy;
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
      $("mic").title = "Start recording";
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
    $("mic").title = "Stop recording";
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
$("sound").addEventListener("click", () => {
  speaking = !speaking;
  $("sound").setAttribute("aria-pressed", String(speaking));
  $("sound").setAttribute("aria-label", speaking ? "Disable spoken answers" : "Enable spoken answers");
  $("sound").querySelector("path").setAttribute("d", speaking
    ? "M11 5 6 9H3v6h3l5 4zM15 9a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12"
    : "M11 5 6 9H3v6h3l5 4zM16 9l5 6m0-6-5 6");
  if (!speaking) stopSpeech();
  else audioContext();
});
$("terminal").addEventListener("click", () => input.focus());
document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => {
  currentTab = button.dataset.tab;
  renderResult();
}));
function openPanel(kind, button, journeyOverride = undefined) {
  const titles = {map: "Bengaluru Metro Map", metrics: "Core Metrics", workflows: "Active Workflows", settings: "System Settings", profile: "Session Information"};
  $("panel-title").textContent = titles[kind];
  const content = $("panel-content");
  content.replaceChildren();
  panel.classList.toggle("map-panel", kind === "map");
  const p = element("p");
  if (kind === "map") {
    const activeJourney = journeyOverride === undefined ? (latest?.journey || null) : journeyOverride;
    renderMetroMap(content, (from, to) => {
      panel.close();
      input.value = "How do I get from " + from + " to " + to + "?";
      $("ask-form").requestSubmit();
    }, activeJourney);
    if (!panel.open) panel.showModal();
    return;
  } else if (kind === "metrics") {
    p.textContent = "Completed requests: " + history.length + ". Tool calls: " +
      history.reduce((sum, entry) => sum + (entry.trace?.length || 0), 0) + ".";
  } else if (kind === "workflows") {
    p.textContent = busy ? "Processing request." : "No active workflow.";
    if (history.length) content.append(element("pre", "", JSON.stringify(history.at(-1), null, 2)));
  } else if (kind === "settings") {
    p.textContent = "Local console · Spoken answers " + (speaking ? "enabled." : "disabled.") +
      " Use the speaker button to toggle spoken answers.";
    const label = element("label", "language-setting", "Voice language ");
    const select = element("select");
    for (const [value, name] of [["en", "English"], ["hi", "हिन्दी · Hindi"], ["kn", "ಕನ್ನಡ · Kannada"]]) {
      select.append(new Option(name, value));
    }
    select.value = voiceLanguage;
    select.addEventListener("change", () => {
      voiceLanguage = select.value;
      try { localStorage.setItem("friday-voice-language", voiceLanguage); } catch {}
    });
    label.append(select);
    content.append(label, element("p", "subtle",
      "Voice input uses the selected language. Spoken output requires an installed Windows voice for that language."));
    const clear = element("button", "hold-confirm", "Hold to clear conversation memory");
    clear.type = "button";
    clear.disabled = busy;
    let timer = null;
    const cancel = () => {
      clearTimeout(timer);
      timer = null;
      clear.classList.remove("holding");
    };
    const start = () => {
      if (timer) return;
      clear.classList.add("holding");
      timer = setTimeout(() => {
        try {
          localStorage.removeItem(MEMORY_KEY);
          history.length = 0;
          lastJourneyQuestion = "";
          pendingJourney = null;
          latest = null;
          $("results").hidden = true;
          transcript.replaceChildren(element("p", "subtle", "Conversation memory cleared."));
          clear.textContent = "Memory cleared";
        } catch { clear.textContent = "Local storage unavailable"; }
        cancel();
      }, 1200);
    };
    clear.addEventListener("pointerdown", event => {
      clear.setPointerCapture(event.pointerId);
      start();
    });
    ["pointerup", "pointercancel", "lostpointercapture", "blur"].forEach(name =>
      clear.addEventListener(name, cancel));
    clear.addEventListener("keydown", event => {
      if (event.key === " " || event.key === "Enter") { event.preventDefault(); start(); }
    });
    clear.addEventListener("keyup", cancel);
    content.append(clear);
  } else p.textContent = "Local session. Metro results are generated on this computer.";
  content.prepend(p);
  const rect = button.getBoundingClientRect();
  panel.style.transformOrigin = `${rect.left + rect.width / 2 - (innerWidth - 480) / 2}px ${rect.bottom - (innerHeight - 180) / 2}px`;
  panel.showModal();
}
document.querySelectorAll("[data-panel]").forEach(button =>
  button.addEventListener("click", () => openPanel(button.dataset.panel, button)));
$("profile").addEventListener("click", () => openPanel("profile", $("profile")));
$("close-panel").addEventListener("click", () => panel.close());
document.querySelectorAll(".icon-button, .send-button, .mic-button").forEach(button => {
  button.addEventListener("pointermove", event => {
    if (reduced.matches || event.pointerType === "touch") return;
    const r = button.getBoundingClientRect();
    button.style.setProperty("--pull-x", (event.clientX - r.left - r.width / 2) * .12 + "px");
    button.style.setProperty("--pull-y", (event.clientY - r.top - r.height / 2) * .12 + "px");
  });
  button.addEventListener("pointerleave", () => {
    button.style.setProperty("--pull-x", "0px");
    button.style.setProperty("--pull-y", "0px");
  });
});
let drag = null;
orb.addEventListener("pointerdown", event => {
  if (reduced.matches) return;
  drag = {x: event.clientX, time: performance.now()};
  orb.setPointerCapture(event.pointerId);
});
orb.addEventListener("pointermove", event => {
  if (!drag) return;
  const now = performance.now();
  const velocity = (event.clientX - drag.x) / Math.max(8, now - drag.time);
  orb.style.setProperty("--tilt", Math.max(-12, Math.min(12, velocity * 8)) + "deg");
  drag = {x: event.clientX, time: now};
});
["pointerup", "pointercancel", "lostpointercapture"].forEach(name =>
  orb.addEventListener(name, () => { drag = null; orb.style.setProperty("--tilt", "0deg"); }));
restoreMemory();
health();
