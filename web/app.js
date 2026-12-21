const API_BASE = "http://127.0.0.1:8000";

const NOT_IN_TRACE = "not in trace";
const REPLAY_DELAY_MS = 380;

const LINE_COLORS = {
  purple: { color: "#8c2877", isYellow: false },
  green: { color: "#009933", isYellow: false },
  yellow: { color: "#ffdf00", isYellow: true },
  pink: { color: "#ff49a7", isYellow: false },
};

const flowBody = document.getElementById("flow-body");
const flowEmpty = document.getElementById("flow-empty");
const traceStepCount = document.getElementById("trace-step-count");
const traceMeta = document.getElementById("trace-meta");
const chatMessages = document.getElementById("chat-messages");
const askForm = document.getElementById("ask-form");
const questionInput = document.getElementById("question-input");
const sendBtn = document.getElementById("send-btn");
const modeIndicator = document.getElementById("mode-indicator");
const modeLabel = document.getElementById("mode-label");
const sampleButtons = Array.from(document.querySelectorAll(".sample-btn"));

let replayToken = 0;

function hasValue(value) {
  return value !== undefined && value !== null && value !== "";
}

function traceText(value) {
  return hasValue(value) ? String(value) : NOT_IN_TRACE;
}

function prefersReducedMotion() {
  return Boolean(
    window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

function setBusy(busy) {
  sendBtn.disabled = busy;
  questionInput.disabled = busy;
  for (const btn of sampleButtons) {
    btn.disabled = busy;
  }
}

function setModeIndicator(mode) {
  if (mode === "recorded" || mode === "live") {
    modeIndicator.dataset.mode = mode;
    modeLabel.textContent = mode;
  } else {
    delete modeIndicator.dataset.mode;
    modeLabel.textContent = "Ready";
  }
}

function appendMessage(role, text, kind = role) {
  const bubble = el("div", `message ${kind}`);
  const roleLabel =
    role === "user" ? "You" : kind === "error" ? "Notice" : "Friday";
  bubble.appendChild(el("div", "message-role", roleLabel));
  bubble.appendChild(el("div", "message-text", text));
  chatMessages.appendChild(bubble);
  chatMessages.scrollTop = chatMessages.scrollHeight;
}

function getLineStyle(lineName) {
  if (typeof lineName !== "string") {
    return { color: "#64748b", isYellow: false };
  }
  return LINE_COLORS[lineName.trim().toLowerCase()] || {
    color: "#64748b",
    isYellow: false,
  };
}

function formatStationCount(count) {
  if (typeof count !== "number" || !Number.isFinite(count)) {
    return NOT_IN_TRACE;
  }
  return count === 1 ? "1 station" : `${count} stations`;
}

function renderStationLookupDetail(call) {
  const wrapper = el("div", "node-detail");
  const args = call && typeof call.arguments === "object" ? call.arguments : null;
  const result = call && typeof call.result === "object" ? call.result : null;

  const queryRow = el("div", "lookup-row");
  queryRow.appendChild(el("span", "leg-sub", `Query: ${traceText(args && args.text)}`));
  wrapper.appendChild(queryRow);

  if (result && hasValue(result.error)) {
    wrapper.appendChild(el("div", "leg-sub", `Error: ${traceText(result.error)}`));
    return wrapper;
  }

  const candidates = result && Array.isArray(result.candidates) ? result.candidates : null;
  if (!candidates) {
    wrapper.appendChild(el("div", "missing-value", `Candidates: ${NOT_IN_TRACE}`));
    return wrapper;
  }
  if (candidates.length === 0) {
    wrapper.appendChild(el("div", "leg-sub", "No matching parent stations."));
    return wrapper;
  }

  const row = el("div", "lookup-row");
  row.style.marginTop = "6px";
  for (const cand of candidates) {
    const chip = el("span", "candidate-chip");
    chip.appendChild(el("span", "", traceText(cand && cand.stop_name)));
    chip.appendChild(el("span", "stop-id", traceText(cand && cand.stop_id)));
    if (cand && cand.match_type) {
      chip.appendChild(el("span", "leg-sub", `(${String(cand.match_type)})`));
    }
    row.appendChild(chip);
  }
  if (result && result.ambiguous === true) {
    row.appendChild(el("span", "node-status error", "ambiguous"));
  }
  wrapper.appendChild(row);
  return wrapper;
}

function renderPlanRouteDetail(call) {
  const wrapper = el("div", "node-detail");
  const result = call && typeof call.result === "object" ? call.result : null;

  if (!result) {
    wrapper.appendChild(el("div", "missing-value", NOT_IN_TRACE));
    return wrapper;
  }
  if (hasValue(result.error)) {
    wrapper.appendChild(el("div", "leg-sub", `Error: ${traceText(result.error)}`));
    return wrapper;
  }

  const legs = Array.isArray(result.legs) ? result.legs : null;
  const interchanges = Array.isArray(result.interchanges) ? result.interchanges : [];

  if (!legs || legs.length === 0) {
    wrapper.appendChild(el("div", "missing-value", `Legs: ${NOT_IN_TRACE}`));
  } else {
    const diagram = el("div", "route-diagram");
    legs.forEach((leg, index) => {
      if (index > 0) {
        const change = interchanges[index - 1] || null;
        const marker = el("div", "interchange-marker");
        marker.appendChild(el("span", "interchange-ring"));
        const changeName = traceText(
          (change && change.stop_name) || (leg && leg.from_station_name)
        );
        const fromLine = traceText(change && change.from_line);
        const toLine = traceText(change && change.to_line);
        marker.appendChild(
          el(
            "div",
            "interchange-pill",
            `Interchange: ${changeName} (${fromLine} → ${toLine})`
          )
        );
        diagram.appendChild(marker);
      }

      const lineName = leg && leg.line;
      const style = getLineStyle(lineName);
      const legEl = el("div", "route-leg");
      legEl.style.setProperty("--leg-color", style.color);
      if (style.isYellow) {
        legEl.style.setProperty("--leg-bar-border", "inset 0 0 0 1px #c7a900");
      }

      const track = el("div", "leg-track");
      track.appendChild(el("span", "leg-dot"));
      track.appendChild(el("span", "leg-bar"));
      legEl.appendChild(track);

      const content = el("div", "leg-content");
      const title = el("div", "leg-title");
      const badge = el(
        "span",
        style.isYellow ? "line-badge is-yellow" : "line-badge",
        traceText(lineName)
      );
      title.appendChild(badge);
      title.appendChild(el("span", "leg-sub", formatStationCount(leg && leg.stations_in_leg)));
      content.appendChild(title);

      const fromLabel = `${traceText(leg && leg.from_station_name)} (${traceText(
        leg && leg.from_station
      )})`;
      const toLabel = `${traceText(leg && leg.to_station_name)} (${traceText(
        leg && leg.to_station
      )})`;
      content.appendChild(el("div", "leg-stations", `${fromLabel} → ${toLabel}`));
      legEl.appendChild(content);
      diagram.appendChild(legEl);
    });
    wrapper.appendChild(diagram);
  }

  const summary = el(
    "div",
    "route-summary",
    `Stations travelled: ${traceText(result.stations_travelled)}`
  );
  wrapper.appendChild(summary);
  return wrapper;
}

function renderGetFareDetail(call) {
  const wrapper = el("div", "node-detail");
  const args = call && typeof call.arguments === "object" ? call.arguments : null;
  const result = call && typeof call.result === "object" ? call.result : null;

  if (result && hasValue(result.error)) {
    wrapper.appendChild(el("div", "leg-sub", `Error: ${traceText(result.error)}`));
  }

  const card = el("div", "fare-card");
  const left = el("div", "");
  left.appendChild(el("div", "fare-label", "Base fare, before discounts"));
  const fareValue =
    result && typeof result.fare_rs === "number" && Number.isFinite(result.fare_rs)
      ? `₹${result.fare_rs}`
      : NOT_IN_TRACE;
  left.appendChild(el("div", "fare-amount", fareValue));
  card.appendChild(left);

  const right = el("div", "fare-meta");
  right.appendChild(
    el(
      "span",
      "fare-date-chip",
      `Chart date: ${traceText(result && result.fare_chart_date)}`
    )
  );
  right.appendChild(
    el("span", "", `Stations: ${traceText(result && result.stations_travelled)}`)
  );
  right.appendChild(
    el(
      "span",
      "",
      `same_station: ${
        args && typeof args.same_station === "boolean"
          ? String(args.same_station)
          : NOT_IN_TRACE
      }`
    )
  );
  card.appendChild(right);

  wrapper.appendChild(card);
  return wrapper;
}

function renderGenericDetail(call) {
  const wrapper = el("div", "node-detail");
  const pre = el("pre", "raw-pre");
  const content = {
    arguments: call && call.arguments !== undefined ? call.arguments : NOT_IN_TRACE,
    result: call && call.result !== undefined ? call.result : NOT_IN_TRACE,
  };
  pre.textContent = JSON.stringify(content, null, 2);
  wrapper.appendChild(pre);
  return wrapper;
}

function buildToolNode(call, index) {
  const hasError = Boolean(call && call.result && hasValue(call.result.error));
  const node = el("div", hasError ? "flow-node is-error" : "flow-node");

  const rail = el("div", "flow-rail");
  rail.appendChild(el("span", "step-badge", String(index + 1)));
  rail.appendChild(el("span", "rail-line"));
  node.appendChild(rail);

  const card = el("div", "node-card");
  const head = el("div", "node-head");
  const toolName = call && typeof call.tool_name === "string" ? call.tool_name : NOT_IN_TRACE;
  head.appendChild(el("span", "tool-name", toolName));
  head.appendChild(el("span", hasError ? "node-status error" : "node-status ok", hasError ? "error" : "ok"));
  head.appendChild(el("span", "node-time", traceText(call && call.timestamp)));
  card.appendChild(head);

  if (toolName === "station_lookup") {
    card.appendChild(renderStationLookupDetail(call));
  } else if (toolName === "plan_route") {
    card.appendChild(renderPlanRouteDetail(call));
  } else if (toolName === "get_fare") {
    card.appendChild(renderGetFareDetail(call));
  } else {
    card.appendChild(renderGenericDetail(call));
  }

  node.appendChild(card);
  return { node, card };
}

function renderTraceMeta(trace, mode) {
  traceMeta.textContent = "";
  const items = [
    ["Mode", traceText(mode)],
    ["Provider", traceText(trace && trace.provider)],
    ["Model", traceText(trace && trace.model)],
    ["Timestamp", traceText((trace && trace.timestamp) || (trace && trace.started_at))],
  ];
  for (const [label, value] of items) {
    const span = el("span", "");
    span.appendChild(el("strong", "", `${label}: `));
    span.appendChild(document.createTextNode(value));
    traceMeta.appendChild(span);
  }
  traceMeta.hidden = false;
}

function clearFlow(message) {
  replayToken += 1;
  flowBody.textContent = "";
  const empty = el("div", "empty-state");
  empty.appendChild(el("p", "empty-title", "No trace to display"));
  empty.appendChild(el("p", "empty-copy", message));
  flowBody.appendChild(empty);
  traceStepCount.textContent = "0 calls";
  traceMeta.hidden = true;
}

async function replayTrace(trace, mode) {
  const token = ++replayToken;
  flowBody.textContent = "";
  if (flowEmpty) {
    flowEmpty.remove();
  }

  const toolCalls = trace && Array.isArray(trace.tool_calls) ? trace.tool_calls : null;
  if (!toolCalls) {
    clearFlow(`tool_calls: ${NOT_IN_TRACE}`);
    renderTraceMeta(trace, mode);
    return;
  }

  traceStepCount.textContent =
    toolCalls.length === 1 ? "1 call" : `${toolCalls.length} calls`;

  if (toolCalls.length === 0) {
    clearFlow("The trace contains 0 tool calls.");
    renderTraceMeta(trace, mode);
    return;
  }

  const list = el("div", "flow-list");
  flowBody.appendChild(list);

  const skipMotion = prefersReducedMotion();
  for (let i = 0; i < toolCalls.length; i += 1) {
    if (token !== replayToken) {
      return;
    }
    const { node, card } = buildToolNode(toolCalls[i], i);
    list.appendChild(node);

    if (skipMotion) {
      node.classList.add("is-visible", "is-complete");
      continue;
    }

    card.classList.add("is-active");
    requestAnimationFrame(() => {
      node.classList.add("is-visible");
    });
    flowBody.scrollTop = flowBody.scrollHeight;

    await new Promise((resolve) => setTimeout(resolve, REPLAY_DELAY_MS));
    if (token !== replayToken) {
      return;
    }
    card.classList.remove("is-active");
    node.classList.add("is-complete");
  }

  renderTraceMeta(trace, mode);
}

async function submitQuestion(rawQuestion) {
  const question = rawQuestion.trim();
  if (!question) {
    appendMessage("assistant", "Please enter a question first.", "error");
    return;
  }

  appendMessage("user", question);
  questionInput.value = "";
  setBusy(true);

  try {
    const response = await fetch(`${API_BASE}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });

    if (response.status === 200) {
      const data = await response.json();
      setModeIndicator(data && data.mode);
      appendMessage("assistant", traceText(data && data.answer));
      await replayTrace(data && data.trace, data && data.mode);
      return;
    }

    if (response.status === 404) {
      appendMessage(
        "assistant",
        "No recorded route for that question yet. Try one of the sample questions.",
        "error"
      );
      clearFlow("No recorded trace matched that question.");
      return;
    }

    if (response.status === 429) {
      appendMessage(
        "assistant",
        "Too many requests. Wait a minute and try again.",
        "error"
      );
      return;
    }

    appendMessage(
      "assistant",
      "Something went wrong. Please try again.",
      "error"
    );
  } catch {
    appendMessage(
      "assistant",
      "Something went wrong. Please try again.",
      "error"
    );
  } finally {
    setBusy(false);
    questionInput.focus();
  }
}

askForm.addEventListener("submit", (event) => {
  event.preventDefault();
  submitQuestion(questionInput.value);
});

for (const btn of sampleButtons) {
  btn.addEventListener("click", () => {
    const sampleQuestion = btn.dataset.question || "";
    submitQuestion(sampleQuestion);
  });
}
