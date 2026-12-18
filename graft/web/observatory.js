"use strict";

const $ = id => document.getElementById(id);
const modes = [...document.querySelectorAll("[data-mode]")];
const compact = window.matchMedia("(max-width: 740px)");
const svgNS = "http://www.w3.org/2000/svg";
const nodes = new Map();
let report, selected, request = 0, raw = false, notification;
const pretty = value => JSON.stringify(value, null, 2);
const words = token => token.toLowerCase().replaceAll("_", " ");
const title = token => token[0].toUpperCase() + words(token.slice(1));
const phase = data => data.verification.confirmed ? "check" : data.status === "DENIED" ? "stop" : "hold";
const money = amount => (amount / (report.unit === "USD.micro" ? 1e6 : 100))
  .toLocaleString("en-US", {style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 6});

function el(tag, text, cls = "") {
  const element = document.createElement(tag);
  element.className = cls;
  if (text !== undefined) element.textContent = text;
  return element;
}

function icon(name, cls = "") {
  const svg = document.createElementNS(svgNS, "svg");
  const use = document.createElementNS(svgNS, "use");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}

function describe(data) {
  switch (data.reason) {
    case "DENIED_INVALID_READ_RECEIPT":
      return "One bit of the read signature changed. The receipt failed verification before any reservation.";
    case "DENIED_CROSS_TENANT":
      return "The signed reads include another tenant. This request cannot use that context.";
    case "DENIED_TAINTED_CONTEXT":
      return "An external email joined the session. A refund now needs approval bound to this action after that read.";
  }
  if (data.mode === "price_jump" && data.status === "DENIED") {
    return "The quote exceeds the permitted price increase. The price check stopped the payment.";
  }
  if (data.mode === "timeout" && !data.verification.confirmed) {
    return "The provider reply was lost. A retry reused the transaction and the amount stays reserved for lookup.";
  }
  if (!data.verification.confirmed) return "There is no verified execution confirmation for this request.";
  if (data.mode === "step_up") {
    return "The email remains untrusted. A new signed approval after that read permits this exact refund.";
  }
  return data.tool === "pay"
    ? "The x402 quote passed the price and spending checks. The simulated provider confirmed the payment."
    : "The read receipt and approval passed the checks. The simulated provider confirmed the refund.";
}

function summary(data) {
  const state = phase(data);
  $("status").className = state;
  $("status").replaceChildren(icon(state), title(data.status));
  $("request").textContent = money(data.amount) + (data.tool === "pay" ? " x402 payment" : " refund");
  $("tenant").textContent = data.tenant;
  $("explanation").textContent = describe(data);
  $("reason").hidden = !data.reason;
  $("reason").textContent = data.reason;
  const used = data.reservation?.used ?? 0;
  $("usage").textContent = money(used) + " / " + money(data.limit);
  $("balance-title").textContent = data.reservation && !data.verification.confirmed ? "Held against limit" : "Quota used";
  $("quota").max = data.limit;
  $("quota").value = used;
  $("quota").setAttribute("aria-valuetext", $("usage").textContent);
  $("dispatches").textContent = data.dispatches + " provider dispatch" + (data.dispatches === 1 ? "" : "es");
  $("source-name").textContent = data.source.name + " · " + data.source.spans.length + " spans";
  $("events").replaceChildren(...data.events.map(event => el("li", title(event), state)));
}

function vertex(lane, id, glyph, heading, subtitle, state, evidence) {
  const button = el("button", undefined, "vertex " + state);
  button.dataset.node = id;
  button.setAttribute("aria-controls", "inspector");
  button.setAttribute("aria-pressed", "false");
  button.append(icon(glyph), icon(state === "skip-node" ? "skip" : state, "outcome"),
    el("strong", heading), el("small", subtitle));
  button.onclick = () => select(id, true);
  $(lane).append(button);
  nodes.set(id, {button, heading, evidence, state});
}

function graph(data) {
  const {source, ifc, verification, reservation, authorization, execution} = data;
  for (const id of ["reads", "commitments", "flow", "writes"]) $(id).replaceChildren();
  nodes.clear();
  source.spans.forEach((span, i) => {
    const external = span.integrity === "UNTRUSTED_EXTERNAL";
    const state = !verification.read ? "stop" : external || span.tenant !== data.tenant ? "hold" : "check";
    vertex("reads", "span-" + i, external ? "mail" : "file", span.label,
      "B [" + span.start + ", " + span.end + ")", state, span);
  });
  vertex("commitments", "receipt", "label", "Read receipt", verification.read ? "Verified" : "Invalid",
    verification.read ? "check" : "stop", {
      read_receipt: data.read_receipt, leaves: data.leaves, signed_labels: data.signed_labels,
      sha256: ifc.upstream, tamper: data.tamper
    });
  if (data.payment) {
    vertex("commitments", "mandate", "user", "Payment intent",
      data.payment.mandate_verified ? "Verified" : "Invalid",
      data.payment.mandate_verified ? "check" : "stop", data.payment.mandate);
  } else {
    vertex("commitments", "mandate", "user", "Step-up", ifc.step_up ? "Signed" : "None supplied",
      ifc.step_up ? "check" : "skip-node", data.step_up_mandate);
  }
  vertex("flow", "ifc", "shield", "IFC decision", ifc.allowed ? "Allowed" : "Denied",
    ifc.allowed ? "check" : "stop", ifc);
  const priceDenied = data.mode === "price_jump" && data.status === "DENIED" && ifc.allowed;
  vertex("writes", "quota", "ledger", data.tool === "pay" ? "x402 reserve" : "Reservation",
    reservation ? money(reservation.amount) : priceDenied ? "Price denied" : "Skipped",
    reservation ? "check" : priceDenied ? "stop" : "skip-node",
    data.payment ? {reservation, ...data.payment} : reservation);
  vertex("writes", "authorization", "sign", "Authorization", authorization ?
    (verification.chain ? "Signed" : "Unverified") : "Skipped",
    authorization ? (verification.chain ? "check" : "stop") : "skip-node", authorization);
  const observed = data.chain.filter(item => item.body.kind === "observation");
  vertex("writes", "execution", "outcome", "Execution",
    execution ? title(execution.body.status) : authorization ? "Unresolved" : "Skipped",
    authorization ? phase(data) : "skip-node", execution || (observed.length ? observed : null));
  draw();
}

// Draw from live button positions. On narrow screens the four lanes stack vertically.
function draw() {
  if (!nodes.size || $("trace").hidden) return;
  const svg = $("edges"), bounds = svg.getBoundingClientRect();
  svg.replaceChildren();
  const connect = (a, b, horizontal) => {
    const from = nodes.get(a), to = nodes.get(b);
    const start = from.button.getBoundingClientRect(), end = to.button.getBoundingClientRect();
    const x = (horizontal ? start.right : start.left + start.width / 2) - bounds.left;
    const y = (horizontal ? start.top + start.height / 2 : start.bottom) - bounds.top;
    const u = (horizontal ? end.left : end.left + end.width / 2) - bounds.left;
    const v = (horizontal ? end.top + end.height / 2 : end.top) - bounds.top;
    const path = document.createElementNS(svgNS, "path");
    const curve = horizontal
      ? [(x + u) / 2, y, (x + u) / 2, v, u - 2, v]
      : [x, (y + v) / 2, u, (y + v) / 2, u, v - 2];
    const tip = horizontal ? "m-4 -3 4 3-4 3" : "m-3 -4 3 4 3-4";
    path.setAttribute("d", "M" + x + " " + y + " C" + curve.join(" ") + " " + tip);
    path.setAttribute("fill", "none");
    const muted = from.state === "skip-node" || to.state === "skip-node";
    path.setAttribute("stroke", muted ? "#69817c" : to.state === "stop" ? "#ffaf90" : "#91d6ad");
    path.setAttribute("stroke-width", "1.5");
    if (muted) path.setAttribute("stroke-dasharray", "4 3");
    svg.append(path);
  };
  const across = !compact.matches;
  report.source.spans.forEach((_, i) => connect("span-" + i, "receipt", across));
  connect("receipt", "ifc", across);
  connect("mandate", "ifc", across);
  connect("ifc", "quota", across);
  connect("quota", "authorization", !across);
  connect("authorization", "execution", !across);
}

function fields(rows) {
  const list = el("dl");
  for (const [label, value] of rows) {
    if (value === null || value === undefined) continue;
    const pair = el("div"), key = el("dt", label), val = el("dd");
    if (String(value).length >= 30) {
      val.className = "digest";
      val.append(el("code", String(value)));
    } else val.textContent = value;
    pair.append(key, val);
    list.append(pair);
  }
  return list;
}

function action(text, handler) {
  const button = el("button", text, "compact");
  button.onclick = handler;
  return button;
}

function bytesView(span) {
  const bytes = new TextEncoder().encode(span.artifact).slice(span.start, span.end);
  const rows = [];
  for (let i = 0; i < bytes.length; i += 8) {
    const hex = Array.from(bytes.slice(i, i + 8), b => b.toString(16).padStart(2, "0"));
    rows.push((i + span.start).toString(16).padStart(4, "0") + "  " + hex.join(" "));
  }
  const box = el("pre", rows.join("\n"));
  box.hidden = true;
  const toggle = action("Show exact bytes", () => {
    box.hidden = !box.hidden;
    toggle.textContent = box.hidden ? "Show exact bytes" : "Hide bytes";
    toggle.setAttribute("aria-expanded", String(!box.hidden));
  });
  toggle.setAttribute("aria-expanded", "false");
  $("details").append(toggle, box);
}

function spanDetails(span) {
  const panel = $("details");
  if (!report.verification.read) panel.append(el("p", "These labels come from an unverified receipt.", "warning"));
  panel.append(el("p", span.text, "quote"),
    el("span", span.integrity, span.integrity === "UNTRUSTED_EXTERNAL" ? "tag hold" : "tag"),
    el("span", span.sensitivity, "tag"),
    fields([["Tenant", span.tenant], ["Artifact bytes", "[" + span.start + ", " + span.end + ")"],
      ["Artifact SHA-256", span.sha256]]));
  bytesView(span);
  panel.append(el("p", "Offsets refer to the encoded artifact, including its JSON wrapper. The end offset is exclusive."));
}

function receiptDetails() {
  const {source, ifc, tamper, verification, read_receipt} = report;
  const panel = $("details");
  if (tamper) {
    const byte = new TextEncoder().encode(read_receipt)[tamper.byte_index];
    const bits = n => n.toString(2).padStart(8, "0");
    panel.append(el("p", "The simulator flipped one bit of the encoded signature.", "warning"),
      el("pre", "Byte " + tamper.byte_index + "\n" + bits(byte ^ tamper.xor) + " → " + bits(byte)),
      action("Restore clean read", () => run("clean")));
  }
  panel.append(el("p", verification.read
    ? "Graft verified the read signature, span commitment and independent labels."
    : "Verification failed. The displayed receipt fields are untrusted."),
    fields([["Format", source.format], ["Artifact spans", source.spans.length],
      ["Receipt SHA-256", ifc.upstream], ["Read Merkle root", ifc.merkle_root], ["Corpus SHA-256", source.sha256]]),
    action("Save read receipt", () => save("read-receipt.json", read_receipt)));
}

function ifcDetails() {
  const {ifc, verification} = report;
  const panel = $("details");
  panel.append(el("p", verification.read
    ? "Information flow control (IFC) checks all reads in the session before a write can reserve funds."
    : "Invalid read evidence blocked this write. These session labels are unverified.",
    verification.read ? "" : "warning"));
  if (report.mode === "injection") {
    panel.append(action("Try signed step-up", () => run("step_up")));
  }
  panel.append(fields([["Decision", ifc.allowed ? "Allowed" : "Denied"], ["Reason", ifc.reason || null],
    ["Lowest integrity", ifc.summary.min_integrity_seen],
    ["Highest sensitivity", ifc.summary.max_confidentiality_seen],
    ["Tenants", ifc.summary.distinct_tenants_seen.join(", ")],
    ["Untrusted artifacts", ifc.summary.untrusted_artifact_hashes.length],
    ["Step-up", ifc.step_up ? "Signed" : "None supplied"], ["Read Merkle root", ifc.merkle_root]]));
}

function writeDetails(id) {
  const {authorization, execution, reservation, dispatches, status} = report;
  const panel = $("details");
  if (id === "quota") {
    panel.append(el("p", reservation
      ? "The local SQLite ledger reserved the amount before dispatch. Unresolved payments continue to count against the limit."
      : "No amount was reserved. " + describe(report)));
    panel.append(fields([["Requested", money(report.amount)], ["Limit", money(report.limit)],
      ["Used", money(reservation?.used ?? 0)], ["Unit", report.unit],
      ["Status", title(status)], ["Transaction", reservation?.tx]]));
    if (report.payment) {
      const {quote, endpoint_price, factor, retry_deduplicated} = report.payment;
      panel.append(fields([["Merchant URL", quote.url], ["Previous price", money(endpoint_price)],
        ["Price ceiling", money(endpoint_price * factor)], ["Price multiplier", factor + "×"],
        ["Duplicate suppressed", retry_deduplicated ? "Yes" : null]]));
    }
    return;
  }
  const item = id === "execution" ? execution : authorization;
  if (!item) {
    const why = authorization
      ? "The provider reply was unavailable. Signed observations record the uncertainty. A lookup is required."
      : "The request stopped before dispatch. No signed " + id + " statement was issued.";
    panel.append(el("p", why), fields([["Dispatches", dispatches], ["Status", title(status)],
      ["Transaction", reservation?.tx]]));
    return;
  }
  const body = item.body;
  panel.append(el("p", id === "execution"
    ? "The execution key signs the simulated provider outcome and links it to the earlier authorization."
    : "The authorization key signs the dispatch decision. A separate execution statement records the outcome."),
    fields([["Status", title(body.status)], ["Sequence", body.sequence], ["Role key", body.key_id],
      ["Transaction", body.tx], ["Read receipt SHA-256", body.upstream_read_receipt_sha256],
      ["Authorization SHA-256", body.authorization_sha256], ["Provider proof SHA-256", body.proof_sha256],
      ["Policy SHA-256", body.policy_sha256], ["Signature", item.signature]]));
}

function select(id, navigate = false) {
  const panel = $("details"), {heading, evidence} = nodes.get(id);
  selected = id;
  for (const [key, {button}] of nodes) button.setAttribute("aria-pressed", String(key === id));
  $("raw").setAttribute("aria-pressed", String(raw));
  panel.replaceChildren(el("h2", heading));
  if (raw) {
    panel.append(el("pre", pretty(evidence)));
  } else if (id.startsWith("span-")) {
    spanDetails(evidence);
  } else if (id === "receipt") {
    receiptDetails();
  } else if (id === "mandate" && report.payment) {
    const {quote, mandate} = report.payment;
    panel.append(el("p", "A user signed a standing payment intent. An untrusted read would still require a separate step-up."),
      fields([["Merchant", quote.url], ["SKU", quote.sku], ["Category", quote.category],
        ["Single payment limit", money(mandate.body.constraints[2].maximum_micros)],
        ["Expires", new Date(mandate.body.exp * 1000).toISOString()], ["Signature", mandate.signature]]));
  } else if (id === "mandate") {
    panel.append(el("p", evidence
      ? "A synthetic user signed an approval bound to this exact operation and read receipt after the reads."
      : "This session has no separate step-up approval. A money-out request with untrusted input requires one."));
    if (report.mode === "injection") panel.append(action("Try signed step-up", () => run("step_up")));
    if (evidence) panel.append(el("pre", pretty(JSON.parse(evidence))));
  } else if (id === "ifc") {
    ifcDetails();
  } else {
    writeDetails(id);
  }
  panel.scrollTop = 0;
  if (navigate && $("inspector").getBoundingClientRect().top > innerHeight - 130) {
    $("inspector").scrollIntoView({block: "start"});
    $("inspector").focus({preventScroll: true});
  }
}

function proof(data) {
  const {verification, chain, ifc} = data;
  const read = verification.read ? "Read verified" : "Read invalid";
  const write = verification.confirmed ? "Execution confirmed" : chain.length ? "Outcome unresolved" : "No dispatch";
  $("proof-summary").textContent = read + " · " + write;
  const check = (heading, explanation, hash) => {
    const section = el("div");
    section.append(el("h3", heading), el("p", explanation));
    if (hash) section.append(el("code", hash));
    return section;
  };
  $("checks").replaceChildren(
    check(read, "SHA-256 of the exact signed read envelope, including any modified signature.", ifc.upstream),
    check(verification.chain ? "Write signatures verified" : chain.length ? "Invalid write chain" : "No write chain",
      chain.length ? chain.length + " signed statements. Write Merkle root" : "No signed write statements were issued.",
      verification.chain_root),
    check(write, verification.confirmed
      ? "The synthetic execution is linked to the signed dispatch and read receipt."
      : "The trace contains no verified provider confirmation.", data.execution?.body.proof_sha256)
  );
  $("commands").hidden = !verification.confirmed;
  $("incomplete").hidden = verification.confirmed;
  $("incomplete").textContent = "Save the full trace to inspect the available fields. This run has no confirmed write chain.";
  $("command").textContent = verification.confirmed
    ? "graft verify-chain chain.json --trust trust.json --tenant " + data.tenant + " --root " +
      verification.chain_root + " --upstream " + ifc.upstream + " --confirmed" : "";
}

function save(name, value) {
  const blob = new Blob([value], {type: "application/json"});
  const link = el("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 2000);
}

async function copy(value) {
  clearTimeout(notification);
  try {
    await navigator.clipboard.writeText(value);
    $("notice").textContent = "Copied to clipboard";
  } catch {
    $("notice").textContent = "Clipboard unavailable. Select the text to copy it.";
  }
  notification = setTimeout(() => { $("notice").textContent = ""; }, 3000);
}

async function run(mode) {
  const current = ++request;
  for (const button of modes) button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
  $("loading").hidden = false;
  $("error").hidden = true;
  $("trace").hidden = true;
  $("rerun").disabled = true;
  $("export").disabled = true;
  try {
    const response = await fetch("/observatory", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({mode})
    });
    const data = await response.json();
    if (current !== request) return;
    if (!response.ok) throw new Error(data.error);
    if (data.mode !== mode) throw new Error("The returned scenario differs from the requested one.");
    report = data;
    raw = false;
    $("trace").hidden = false;
    summary(data);
    graph(data);
    const initial = {tamper: "receipt", step_up: "mandate", timeout: "execution", price_jump: "quota",
      x402: "quota"}[mode] || "ifc";
    select(initial);
    proof(data);
    $("export").disabled = false;
  } catch (error) {
    if (current !== request) return;
    $("trace").hidden = true;
    $("error").textContent = error.message || "Simulation unavailable. Try again.";
    $("error").hidden = false;
  } finally {
    if (current === request) {
      $("loading").hidden = true;
      $("rerun").disabled = false;
    }
  }
}

for (const mode of modes) mode.onclick = () => run(mode.dataset.mode);
$("rerun").onclick = () => run(modes.find(button => button.getAttribute("aria-pressed") === "true").dataset.mode);
$("export").onclick = () => save("trace.json", pretty(report));
$("raw").onclick = () => { raw = !raw; select(selected); };
$("copy").onclick = () => copy(pretty(nodes.get(selected).evidence));
$("save-chain").onclick = () => save("chain.json", report.chain_canonical);
$("save-trust").onclick = () => save("trust.json", pretty(report.trust));
$("copy-command").onclick = () => copy($("command").textContent);
$("graph").onkeydown = event => {
  const ids = [...nodes.keys()];
  const i = ids.indexOf(event.target.dataset.node);
  if (i < 0 || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
  event.preventDefault();
  const next = ids[(i + (["ArrowRight", "ArrowDown"].includes(event.key) ? 1 : -1) + ids.length) % ids.length];
  nodes.get(next).button.focus();
  select(next);
};
new ResizeObserver(draw).observe($("graph"));
// Refunds have no solver dependency. Never substitute a different solver for payments.
const payments = modes.filter(b => ["x402", "price_jump", "timeout"].includes(b.dataset.mode));
for (const b of payments) b.disabled = true;
fetch("/capabilities").then(r => r.json()).then(data => {
  for (const b of payments) b.disabled = !data.z3;
  $("solver-note").hidden = !!data.z3;
}).catch(() => { $("solver-note").hidden = false; });
run("clean");
