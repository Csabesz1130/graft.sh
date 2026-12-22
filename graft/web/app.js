"use strict";
const el = id => document.getElementById(id);
const pretty = x => JSON.stringify(x, null, 2);
const node = (tag, text, cls="") => {
  const n = document.createElement(tag); n.textContent = text; n.className = cls; return n;
};
let packs, report, step = 0, generation = 0, experiment = 0;
let verification = 0;
const drafts = [];
function amount(n, unit = report.policy.unit) {
  if (unit === "USD.cent" || unit === "USD.micro" || unit === "EUR.cent")
    return (unit === "EUR.cent" ? "€" : "$") + (n/(unit === "USD.micro" ? 1e6 : 100)).toLocaleString("en-US",
      {minimumFractionDigits:2, maximumFractionDigits:unit === "USD.micro" ? 6 : 2});
  return n.toLocaleString("en-US") + (unit === "token" ? " tokens" : " units");
}
function selectView(name) {
  el("metrics").hidden = name === "recovery";
  document.querySelectorAll(".view").forEach(s => s.hidden = s.id !== name);
  document.querySelectorAll("[data-view]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === name)));
}
function detail(tx) {
  const events = report.events.filter(e => e.tx === tx.tx);
  const reserved = events.find(e => e.status === "RESERVED");
  const settled = events.find(e => e.status === "CONFIRMED");
  const reservation = !reserved ? "No funds or quota reserved." :
    "Reserved "+amount(tx.amount)+" at event "+reserved.seq+
      (settled ? ". Converted to usage at event "+settled.seq+"." : ". Awaiting resolution.");
  el("detail").replaceChildren(node("h3", "Transaction · " + tx.resource),
    node("p", events.map(e => e.status).join(" → "), "steps"),
    node("p",reservation+" Remaining capacity after this decision · "+amount(report.policy.limit-tx.used)),
    node("p", tx.next || "Confirmed by the synthetic provider."),
    node("pre", "Tenant  " + report.tenant + "\nPolicy  " + report.policy.id + " v" + report.policy.version +
         "\nID      " + tx.tx + "\nDigest  " + report.digest));
}
function table() {
  if(!report)return;
  const rows = report.transactions.filter(t => !el("filter").value || t.status === el("filter").value);
  el("rows").replaceChildren(); el("detail").replaceChildren();
  rows.forEach(tx => {
    const tr = node("tr",""), open = node("button",tx.resource);
    open.onclick = () => detail(tx);
    const label = node("td",""), status = node("td","");
    label.append(open); status.append(node("span", tx.status, tx.status === "CONFIRMED" ? "badge" :
      tx.status === "DENIED" ? "badge deny" : "badge pending"));
    tr.append(label,node("td",tx.agent),node("td",amount(tx.amount)),status,node("td",amount(tx.used)),
      node("td", tx.reason.replaceAll("_"," ") || "—"));
    el("rows").append(tr);
  });
  if (rows.length) detail(rows.at(-1)); else el("detail").textContent = "No matching decisions.";
}
function witness() {
  const w = report.counterexample, used = w.amounts.slice(0,step).reduce((a,b)=>a+b,0);
  el("steps").replaceChildren(node("p",w.scope + ". This is a deliberately weakened policy."),
    node("h3","Initial usage · " + amount(0) + " / " + amount(w.reference_limit)));
  w.amounts.slice(0,step).forEach((cost,i) => el("steps").append(node("p","Call " + (i+1) + " · " + amount(cost))));
  el("steps").append(node("p","Cumulative usage · " + amount(used),"steps"));
  if (used > w.reference_limit) el("steps").append(node("p",
    "Breach of " + amount(w.excess) + ". Reserve the full amount under a shared account lock before dispatch."));
  if (!w.amounts.length) el("steps").append(node("p","No witness within two calls."));
  el("step").hidden = !w.amounts.length;
  el("step").textContent = step === w.amounts.length ? "Start over" : "Next call";
}
function paint() {
  const tx = report.transactions, denied = tx.filter(t => t.status === "DENIED");
  const flags = tx.filter(t => t.shadow === "WOULD_DENY"), evidence = report.evidence;
  el("heading").textContent = packs[report.scenario].title;
  el("metrics").replaceChildren();
  for (const [label,value] of [["Proposals",tx.length],["Confirmed",tx.filter(t => t.status === "CONFIRMED").length],
                              ["Denied",denied.length],["Used of " + amount(report.policy.limit),amount(tx.at(-1).used)]]) {
    const card = node("div","","metric"); card.append(node("small",label),node("strong",value)); el("metrics").append(card);
  }
  table(); step=0; witness();
  el("rules").replaceChildren(...report.explanation.map(s => node("p",s)));
  el("diff").textContent = pretty(report.diff);
  el("flags").replaceChildren(node("p",flags.length + " flags across " + tx.length +
    " proposed actions. Attempted exposure totals " + amount(flags.reduce((sum,t)=>sum+t.amount,0)) +
    ". Attempts can overlap. No realized savings were measured."));
  for (const t of flags) {
    const card=node("article",""), review=node("select","");
    review.setAttribute("aria-label","Review " + t.resource);
    for(const s of ["Unreviewed","Valid flag","False positive"]) review.add(new Option(s,s));
    card.append(node("h3",t.resource+" · "+amount(t.amount)),node("p",t.shadow_reason.replaceAll("_"," ")),review);
    el("flags").append(card);
  }
  el("obligations").replaceChildren();
  if(report.handoff) {
    el("obligations").append(node("h3","Emergency handoff · "+report.handoff.state),
      node("p","Closure "+report.handoff.closure.status+". An independent reviewer must confirm the handoff."));
  }
  for(const entry of report.obligations) {
    const card=node("article","");
    card.append(node("h3",entry.resource),node("p","Before action · "+entry.before.status+" → After review · "+
      entry.after.status,"steps"),node("pre",pretty(entry.tasks)));
    el("obligations").append(card);
  }
  const panel=el("receipts");
  ++verification;
  el("chain-source").value=JSON.stringify(evidence.receipts);
  el("verify-chain").disabled=!evidence.valid;
  el("verification").textContent=evidence.valid ? "" : "No signed chain in this run.";
  panel.replaceChildren(node("p",evidence.valid ? "Complete chain verified against the two ephemeral simulation keys." :
    "No complete signed chain available."),node("pre","Merkle root  "+(evidence.root || "—")+
      "\nAuthorization  "+evidence.public_key+"\nExecution  "+evidence.execution_public_key));
  if(evidence.valid) panel.append(node("pre",'graft verify-chain chain.json --tenant acme --public-key "' +
    evidence.public_key + '" --execution-public-key "' + evidence.execution_public_key + '" --root ' + evidence.root));
  evidence.receipts.forEach(r => {
    const card=node("article",""); card.append(node("h3",r.body.kind + " · " + r.body.status),node("pre",pretty(r)));
    panel.append(card);
  });
  el("download").disabled = !evidence.valid;
  if(report.compute) panel.append(node("h3","Compute cost ledger"),node("pre",pretty(report.compute)));
}
function saveJson(filename, data) {
  const url=URL.createObjectURL(new Blob([JSON.stringify(data)],{type:"application/json"}));
  const a=node("a",""); a.href=url; a.download=filename; a.click(); setTimeout(()=>URL.revokeObjectURL(url),2000);
}
function showRecovery(panel, result, fault) {
  const exp=result.experiment, proof=result.evidence, policy=result.policy;
  const fmt=n=>amount(n,policy.unit);
  const used=result.exposure.used;
  const summary=node("div","","fault-totals");
  for(const [label,value] of [["Shared cap",fmt(policy.limit)],["Used",fmt(used)],
      ["Remaining",fmt(policy.limit-used)],["Provider calls",result.dispatches]]) {
    const item=node("div","");
    item.append(node("small",label),node("strong",String(value)));
    summary.append(item);
  }
  const log=node("ol","","decisions");
  function row(label, value, note, state="") {
    const item=node("li","");
    item.append(node("strong",label),node("span",value,"badge "+state),node("span",note));
    log.append(item);
  }
  if(fault==="race") {
    const workers=result.scenario==="infra-and-ai-budget-firewall" ? ["GPU","API"] : ["Worker A","Worker B"];
    exp.outcomes.forEach((v,i)=>row(workers[i]+" · "+fmt(exp.without_shared_cap/2),
      v.status, v.reason ? v.reason.replaceAll("_"," ") : "Synthetic provider confirmed",
      v.status==="DENIED" ? "deny" : ""));
  } else {
    row("Lost reply",exp.first.status,fmt(exp.held_before_retry)+" held","pending");
    row("Close case",exp.attempted_close.status,"Awaiting provider evidence","deny");
    row("New worker",exp.retry.replay ? "REPLAY" : exp.retry.status,
      (exp.retry.tx===exp.first.tx ? "Same transaction · " : "Changed transaction · ")+exp.retry.tx.slice(0,12),"pending");
    row("Provider lookup",exp.lookup.status,"Case "+exp.closure.status+" after review");
  }
  panel.replaceChildren(summary,log);
  const valid=proof.valid && proof.receipts.length;
  const bar=node("div","",valid ? "proof-bar valid" : "proof-bar");
  bar.append(node("strong", valid ? proof.receipts.length+" signed events verified" : "Chain unavailable"));
  if(valid) {
    const actions=node("div","","actions");
    for (const [label,filename,data] of [["Save chain","chain.json",proof.receipts],
      ["Save test trust","trust.json",proof.trust]]) {
      const save=node("button",label);
      save.onclick=()=>saveJson(filename,data);
      actions.append(save);
    }
    bar.append(actions);
    const root=node("button","Save root");
    root.onclick=()=>{
      const url=URL.createObjectURL(new Blob([proof.root+"\n"],{type:"text/plain"}));
      const a=node("a",""); a.href=url; a.download="root.txt"; a.click(); setTimeout(()=>URL.revokeObjectURL(url),2000);
    };
    actions.append(root);
    const details=node("details","");
    details.append(node("summary","Verify this run offline"),node("p",
      "Save the chain and the two public test keys. Pin real keys and roots independently."),
      node("pre","graft verify-chain chain.json --trust trust.json --tenant "+result.tenant+" --root "+
        proof.root+" --confirmed"));
    panel.append(bar,details);
  } else panel.append(bar);
  const raw=node("details","");
  raw.append(node("summary","Inspect gateway replies"),node("pre",pretty(exp)));
  panel.append(raw);
}
async function recover(fault) {
  const panel = el("experiment"), scenario = el("pack").value, request = ++experiment;
  document.querySelectorAll("[data-fault]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.fault===fault)));
  panel.textContent = "Applying fault…";
  try {
    const res = await fetch("/recovery", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({scenario, fault})});
    const result = await res.json();
    if (request !== experiment) return;
    if (!res.ok) throw new Error(result.error);
    showRecovery(panel,result,fault);
  } catch (error) {
    if (request === experiment) panel.textContent = error.message;
  }
}
async function run(reset=false, remember=true) {
  const gen = ++generation, scenario=el("pack").value;
  ++experiment;
  document.querySelectorAll("[data-fault]").forEach(b=>b.setAttribute("aria-pressed","false"));
  el("experiment").textContent="Choose a fault to see the recorded outcomes.";
  if(reset) el("source").value=pretty(packs[scenario].policy);
  el("error").textContent=""; el("run").disabled=true;
  const source=el("source").value;
  try {
    const res=await fetch("/simulate",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({scenario,source})});
    const data=await res.json();
    if(gen !== generation) return;
    if(!res.ok) throw new Error(data.error);
    report=data;
    if (remember) {
      drafts.push({scenario,source});
      el("history").add(new Option(scenario+" · "+report.digest.slice(0,8),String(drafts.length-1)));
      el("history").value=String(drafts.length-1);
    }
    paint();
  } catch(e) {
    if(gen === generation) el("error").textContent = e.message + " Previous results remain unchanged.";
  } finally { if(gen === generation) el("run").disabled=false; }
}
async function verifyChain() {
  const request = ++verification, output = el("verification");
  const {root, trust} = report.evidence;
  output.textContent="Checking…";
  try {
    const response = await fetch("/verify", {method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({chain:el("chain-source").value,trust:JSON.stringify(trust),root,tenant:report.tenant})});
    const result = await response.json();
    if(request !== verification) return;
    output.textContent=response.ok && result.valid ? "Verified · "+result.confirmed_records+" signed records" :
      response.status >= 500 ? "Verifier unavailable." : "Rejected · Check the chain and the selected run.";
  } catch {
    if(request === verification) output.textContent="Verifier unavailable.";
  }
}
async function start() {
  packs=await (await fetch("/packs")).json();
  for(const [key,p] of Object.entries(packs)) el("pack").add(new Option(p.title,key));
  document.querySelectorAll("[data-view]").forEach(b=>b.onclick=()=>selectView(b.dataset.view));
  document.querySelectorAll("[data-fault]").forEach(b=>b.onclick=()=>recover(b.dataset.fault));
  el("pack").value="billing";
  el("pack").onchange=()=>run(true);
  el("run").onclick=()=>run();
  el("reset").onclick=()=>run(true);
  el("filter").onchange=table;
  el("verify-chain").onclick=verifyChain;
  el("chain-source").oninput=()=>{ ++verification; el("verification").textContent=""; };
  el("history").onchange=()=>{
    const draft=drafts[Number(el("history").value)];
    el("pack").value=draft.scenario; el("source").value=draft.source;
    run(false, false);
  };
  el("step").onclick=()=>{step=(step+1)%(report.counterexample.amounts.length+1);witness();};
  el("download").onclick=()=>saveJson("chain.json",report.evidence.receipts);
  await run(true);
}
start().catch(e=>el("error").textContent=e.message);
