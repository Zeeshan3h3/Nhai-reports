// DPR Checker review app. All findings are loaded once; filtering, sorting and drawing happen here.
const SEV = ["Critical", "Major", "Minor", "Advisory"];
const SEV_VAR = { Critical: "--crit", Major: "--major", Minor: "--minor", Advisory: "--adv" };
const VERDICT_TXT = { true: "True", false: "False", unsure: "Unsure" };
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const AI_TXT = { likely_true: "likely true", likely_false: "likely false", needs_engineer: "needs engineer" };
const aiTag = (f) => f.ai ? `<span class="ai-tag ${f.ai.opinion}" title="AI second opinion">AI: ${AI_TXT[f.ai.opinion]}</span>` : "";
const km = (m) => (m == null ? "" : `${Math.floor(m / 1000)}+${String(Math.round(m % 1000)).padStart(3, "0")}`);

let all = [], docs = {}, shown = [], selId = null;
const off = new Set();  // severities switched off

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.remove("show"), 1600);
}

// ---------------------------------------------------------------- load

async function load() {
  const [p, f] = await Promise.all([api("/api/project"), api("/api/findings")]);
  $("#projName").textContent = `${p.name} · findings of ${p.findings_updated ?? "—"}`;
  all = f.findings; docs = f.docs;
  fillSelect("#fFamily", [...new Set(all.map((x) => x.family))].sort());
  fillSelect("#fDoc", [...new Set(all.flatMap((x) => x.evidence.map((e) => e.doc)))].sort(), (d) => docs[d] || d);
  renderDocs(p.documents);
  if (!selId && all.length) selId = all[0].finding_id;
  apply();
}
function fillSelect(sel, values, label = (v) => v) {
  const s = $(sel), keep = s.value;
  s.length = 1;
  for (const v of values) s.add(new Option(label(v), v));
  s.value = keep;
}

// ---------------------------------------------------------------- filter + render

function apply() {
  const q = $("#q").value.trim().toLowerCase(), fam = $("#fFamily").value, doc = $("#fDoc").value, ver = $("#fVerdict").value, ai = $("#fAI").value;
  shown = all.filter((f) =>
    !off.has(f.severity) && (!fam || f.family === fam) && (!doc || f.evidence.some((e) => e.doc === doc)) &&
    (!ver || (ver === "none" ? !f.verdict : f.verdict === ver)) &&
    (!ai || (ai === "none" ? !f.ai : f.ai?.opinion === ai)) &&
    (!q || `${f.finding_id} ${f.title} ${f.detail} ${km(f.chainage)}`.toLowerCase().includes(q)));
  renderSev(); renderList(); renderStrip(); renderProgress();
  if (!shown.some((f) => f.finding_id === selId)) selId = shown[0]?.finding_id ?? null;
  renderDetail();
}

function renderSev() {
  $("#sevbar").innerHTML = SEV.map((s) => {
    const n = all.filter((f) => f.severity === s).length;
    return `<div class="chip ${off.has(s) ? "off" : ""}" data-sev="${s}"><i style="background:var(${SEV_VAR[s]})"></i><b>${n}</b>${s}</div>`;
  }).join("");
}

function renderList() {
  $("#count").textContent = `${shown.length} of ${all.length} findings`;
  $("#items").innerHTML = shown.map((f) => `
    <li data-id="${f.finding_id}" class="${f.finding_id === selId ? "sel" : ""}">
      <span class="bar" style="background:var(${SEV_VAR[f.severity]})"></span>
      <div><div class="t">${esc(f.title)}</div>
        <div class="m">${f.finding_id} · ${f.chainage != null ? "Ch. " + km(f.chainage) + " · " : ""}${esc(f.family)} ${aiTag(f)}</div></div>
      ${f.verdict ? `<span class="v ${f.verdict}">${VERDICT_TXT[f.verdict]}</span>` : "<span></span>"}
    </li>`).join("");
}

function renderProgress() {
  const done = all.filter((f) => f.verdict).length;
  $("#progBar").style.width = `${all.length ? (100 * done) / all.length : 0}%`;
  $("#progTxt").textContent = `${done} / ${all.length} reviewed`;
  const conf = all.filter((f) => f.verdict === "true").length;
  $("#xlsxBtn").title = $("#letterBtn").title = `${conf} confirmed finding(s); hold Shift to include all`;
}

function renderStrip() {
  const svg = $("#strip"), W = svg.clientWidth || 1000, H = svg.clientHeight || 96;
  const pts = all.filter((f) => f.chainage != null);
  if (!pts.length) { svg.innerHTML = ""; return; }
  const lo = Math.min(...pts.map((f) => f.chainage)), hi = Math.max(...pts.map((f) => f.chainage));
  const pad = 24, x = (m) => pad + ((m - lo) / (hi - lo || 1)) * (W - 2 * pad);
  const lane = (s) => 14 + SEV.indexOf(s) * 15;
  let g = `<line x1="${pad}" x2="${W - pad}" y1="${H - 22}" y2="${H - 22}" stroke="${css("--road")}" stroke-width="3"/>`;
  const step = (hi - lo) / 1000 > 30 ? 5000 : 2000;
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step)
    g += `<line x1="${x(t)}" x2="${x(t)}" y1="${H - 26}" y2="${H - 18}" stroke="${css("--muted")}"/>
          <text x="${x(t)}" y="${H - 5}" font-size="10" text-anchor="middle" fill="${css("--muted")}">${t / 1000}</text>`;
  const visible = new Set(shown.map((f) => f.finding_id));
  for (const f of pts)
    g += `<circle data-id="${f.finding_id}" cx="${x(f.chainage)}" cy="${lane(f.severity)}" r="${f.finding_id === selId ? 6 : 4.5}"
          fill="var(${SEV_VAR[f.severity]})" opacity="${visible.has(f.finding_id) ? 0.95 : 0.15}" class="${f.finding_id === selId ? "sel" : ""}"/>`;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = g;
}

function evidenceCard(e) {
  const name = docs[e.doc] || e.doc;
  const where = e.xlsx ? (e.doc === "patsc" ? `slide ${e.page}` : e.doc === "kmz" ? e.chainage : `sheet ${esc(e.section)}, row ${e.page}`) : `page ${e.page}`;
  const img = e.crop ? `<img src="/crops/${encodeURIComponent(e.crop.split(/[\\/]/).pop())}" data-full="${e.xlsx ? "" : `/api/page/${e.doc}/${e.page}.png`}" alt="evidence" loading="lazy">` : "";
  const open = !e.xlsx ? `<a href="#" data-page="/api/page/${e.doc}/${e.page}.png">open full page</a>` : "";
  return `<div class="ev"><header><span><b>${esc(name)}</b> · ${where}${e.value ? " · " + esc(e.value) : ""}</span>${open}</header>
    ${img || `<div class="ptr">${e.xlsx ? "Open the file at the location above (no page image for spreadsheets, slides and KMZ)." : "Value not located on the page image; open the full page."}</div>`}</div>`;
}

function renderDetail() {
  const f = all.find((x) => x.finding_id === selId), el = $("#detail");
  if (!f) { el.innerHTML = `<p class="empty">No finding matches the filters.</p>`; return; }
  el.innerHTML = `
    <div class="meta"><span class="sev" style="background:var(${SEV_VAR[f.severity]})">${f.severity}</span>
      <span class="mono">${f.finding_id}</span><span>${esc(f.family)}</span><span>confidence: ${esc(f.confidence)}</span>
      ${f.chainage != null ? `<span class="mono">Ch. ${km(f.chainage)}</span>` : ""}</div>
    <h1>${esc(f.title)}</h1>
    <p>${esc(f.detail)}</p>
    ${aiBox(f)}
    <dl><dt>Requirement</dt><dd>${esc(f.rule)}</dd><dt>Suggested action</dt><dd>${esc(f.suggested_action)}</dd></dl>
    <div class="verdict">
      ${["true", "false", "unsure"].map((v) => `<button class="btn ${v} ${f.verdict === v ? "on" : ""}" data-v="${v}">${VERDICT_TXT[v]}</button>`).join("")}
      <span class="keys">keys: T F U · J/K next/prev · / search</span>
    </div>
    <textarea id="remarks" rows="2" placeholder="Remarks (saved when you leave the box)">${esc(f.remarks)}</textarea>
    <div class="evidence">${f.evidence.map(evidenceCard).join("")}</div>`;
}

function aiBox(f) {
  const a = f.ai;
  if (!a) return `<div class="aibox none">No AI opinion yet – run it from the <a href="#ai">AI tab</a>.</div>`;
  const g = a.guard || {};
  return `<div class="aibox ${a.opinion}">
    <div class="aihead"><b>AI second opinion: ${AI_TXT[a.opinion]}</b><span class="muted">confidence ${Math.round(a.confidence * 100)}% · ${esc(a.model)}</span></div>
    <p>${esc(a.reason)}</p>
    <p class="muted"><b>Check next:</b> ${esc(a.check_next)}</p>
    ${a.letter_text ? `<details><summary>Letter wording</summary><p>${esc(a.letter_text)}</p></details>` : ""}
    ${g.letter_rejected ? `<p class="muted">Letter wording rejected by the number guard (${esc(g.letter_rejected.join(", "))} not in the evidence).</p>` : ""}
    ${g.reason_unverified_numbers ? `<p class="muted">Unverified numbers in the reason: ${esc(g.reason_unverified_numbers.join(", "))}.</p>` : ""}
    <p class="muted small">The AI only advises; your verdict decides.</p></div>`;
}

// ---------------------------------------------------------------- actions

function select(id, scroll = true) {
  selId = id; renderList(); renderStrip(); renderDetail();
  if (scroll) document.querySelector(`#items li[data-id="${id}"]`)?.scrollIntoView({ block: "nearest" });
}
function move(d) {
  const i = shown.findIndex((f) => f.finding_id === selId);
  const n = shown[Math.max(0, Math.min(shown.length - 1, i + d))];
  if (n) select(n.finding_id);
}
async function setVerdict(v) {
  const f = all.find((x) => x.finding_id === selId); if (!f) return;
  const verdict = f.verdict === v ? "" : v, remarks = $("#remarks")?.value ?? f.remarks;
  await api(`/api/verdicts/${f.finding_id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ verdict, remarks }) });
  f.verdict = verdict; f.remarks = remarks;
  toast(verdict ? `${f.finding_id} marked ${VERDICT_TXT[verdict]}` : `${f.finding_id} cleared`);
  renderProgress(); renderList(); renderDetail();
  if (verdict) move(1);
}
async function saveRemarks() {
  const f = all.find((x) => x.finding_id === selId), r = $("#remarks"); if (!f || !r || r.value === f.remarks) return;
  if (!f.verdict) { f.remarks = r.value; return toast("Pick True / False / Unsure to save the remark"); }
  await api(`/api/verdicts/${f.finding_id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ verdict: f.verdict, remarks: r.value }) });
  f.remarks = r.value; toast("Remark saved");
}
function openImage(src) { $("#modalImg").src = src; $("#modal").hidden = false; }

$("#items").addEventListener("click", (e) => { const li = e.target.closest("li"); if (li) select(li.dataset.id, false); });
$("#sevbar").addEventListener("click", (e) => { const c = e.target.closest(".chip"); if (!c) return; off.has(c.dataset.sev) ? off.delete(c.dataset.sev) : off.add(c.dataset.sev); apply(); });
$("#strip").addEventListener("click", (e) => { const id = e.target.dataset?.id; if (id) select(id); });
$("#strip").addEventListener("mousemove", (e) => {
  const tip = $("#stripTip"), f = all.find((x) => x.finding_id === e.target.dataset?.id);
  if (!f) { tip.style.display = "none"; return; }
  tip.textContent = `${f.finding_id} · Ch. ${km(f.chainage)} · ${f.title}`; tip.style.display = "block";
  const box = $(".strip").getBoundingClientRect();
  tip.style.left = `${Math.min(e.clientX - box.left + 10, box.width - 370)}px`; tip.style.top = `${e.clientY - box.top + 12}px`;
});
$("#detail").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-v]"); if (b) return setVerdict(b.dataset.v);
  const a = e.target.closest("a[data-page]"); if (a) { e.preventDefault(); return openImage(a.dataset.page); }
  if (e.target.tagName === "IMG") openImage(e.target.dataset.full || e.target.src);
});
$("#detail").addEventListener("focusout", (e) => { if (e.target.id === "remarks") saveRemarks(); });
for (const id of ["#q", "#fFamily", "#fDoc", "#fVerdict", "#fAI"]) $(id).addEventListener("input", apply);
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal" || e.target.id === "modalClose") $("#modal").hidden = true; });
for (const id of ["#xlsxBtn"])
  $(id).addEventListener("click", (e) => { if (e.shiftKey) { e.preventDefault(); location.href = $(id).href.replace("scope=true", "scope=all"); } });

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, textarea, select")) { if (e.key === "Escape") e.target.blur(); return; }
  if (!$("#modal").hidden) { if (e.key === "Escape") $("#modal").hidden = true; return; }
  if (location.hash && location.hash !== "#review") return;
  const k = e.key.toLowerCase();
  if (k === "j" || e.key === "ArrowDown") { e.preventDefault(); move(1); }
  else if (k === "k" || e.key === "ArrowUp") { e.preventDefault(); move(-1); }
  else if (k === "t") setVerdict("true");
  else if (k === "f") setVerdict("false");
  else if (k === "u") setVerdict("unsure");
  else if (e.key === "/") { e.preventDefault(); $("#q").focus(); }
});
window.addEventListener("resize", renderStrip);

// ---------------------------------------------------------------- other views

function route() {
  const v = (location.hash || "#review").slice(1);
  for (const s of document.querySelectorAll(".view")) s.hidden = s.id !== `view-${v}`;
  for (const a of document.querySelectorAll("#tabs a")) a.classList.toggle("on", a.getAttribute("href") === `#${v}`);
  if (v === "review") renderStrip();
  if (v === "compare") { loadCompare(); api("/api/compliance").then(renderCompliance); }
  if (v === "run") pollRun();
  if (v === "ai") loadAI();
  if (v === "letter") loadLetter();
  if (v === "ask") $("#chatQ").focus();
  if (v === "audit") loadAudit();
}
window.addEventListener("hashchange", route);

function renderDocs(list) {
  $("#docTable").innerHTML = `<tr><th>Code</th><th>Document</th><th>File</th><th>Size</th><th>Status</th></tr>` +
    list.map((d) => `<tr><td class="mono">${d.code}</td><td>${esc(d.name)}</td><td>${esc(d.file)}</td>
      <td>${d.size_mb != null ? d.size_mb + " MB" : ""}</td><td class="${d.exists ? "ok" : "no"}">${d.exists ? "found" : "missing"}</td></tr>`).join("");
}

async function loadCompare() {
  const c = await api("/api/compare"), out = $("#compareOut");
  if (!c.baseline) { out.innerHTML = `<p class="muted">No baseline saved yet.</p>`; return; }
  const li = (xs) => xs.length ? `<ol>${xs.map((f) => `<li><b>${f.severity}</b> · ${esc(f.title)}</li>`).join("")}</ol>` : `<p class="muted">None.</p>`;
  out.innerHTML = `<p>Baseline of ${c.baseline}: <b>${c.open}</b> findings still open.</p>
    <h3>Resolved since the baseline (${c.resolved.length})</h3>${li(c.resolved)}<h3>New in this run (${c.new.length})</h3>${li(c.new)}`;
}
$("#baselineBtn").addEventListener("click", async () => { await api("/api/baseline", { method: "POST" }); toast("Baseline saved"); loadCompare(); });

async function pollRun() {
  const r = await api("/api/run");
  $("#runBtn").disabled = r.state === "running";
  $("#runBtn").textContent = r.state === "running" ? `Running: ${r.step}…` : "Run pipeline";
  $("#runLog").innerHTML = r.log.map((s) => `<li class="${s.ok ? "ok" : "no"}">${esc(s.step)} – ${s.seconds} s <span class="muted">${esc(s.output)}</span></li>`).join("");
  if (r.state === "running") setTimeout(pollRun, 1500);
  else if (r.state === "done" && pollRun.wasRunning) { toast("Review finished"); load(); }
  pollRun.wasRunning = r.state === "running";
}
$("#runBtn").addEventListener("click", async () => { await api("/api/run", { method: "POST" }); pollRun(); });

load().then(route).catch((e) => { $("#detail").innerHTML = `<p class="empty">Could not load findings: ${esc(e.message)}</p>`; });

// ---------------------------------------------------------------- AI view

function agreement() {
  const pairs = all.filter((f) => f.ai && ["true", "false"].includes(f.verdict) && f.ai.opinion !== "needs_engineer");
  const agree = pairs.filter((f) => (f.ai.opinion === "likely_true") === (f.verdict === "true")).length;
  const caughtFalse = all.filter((f) => f.verdict === "false" && f.ai?.opinion === "likely_false").length;
  const falses = all.filter((f) => f.verdict === "false" && f.ai).length;
  return { n: pairs.length, agree, caughtFalse, falses };
}

async function loadAI() {
  const [st, sum] = await Promise.all([api("/api/ai/status"), api("/api/ai/summary")]);
  const pr = st.progress || {}, running = st.run.state === "running";
  const counts = Object.keys(AI_TXT).map((k) => `${AI_TXT[k]}: <b>${all.filter((f) => f.ai?.opinion === k).length}</b>`).join(" · ");
  const ag = agreement();
  $("#aiStatus").innerHTML = `
    <p>Engine: <b>${esc(st.engine)}</b> ${st.available ? "" : '<span class="no">(not available)</span>'}</p>
    <p>${st.opinions} of ${all.length} findings have an AI opinion · ${counts}</p>
    ${ag.n ? `<p>Agreement with your verdicts: <b>${Math.round((100 * ag.agree) / ag.n)}%</b> (${ag.agree} of ${ag.n} reviewed true/false findings)` +
      (ag.falses ? ` · AI flagged <b>${ag.caughtFalse} of ${ag.falses}</b> findings you marked False` : "") + `</p>` : ""}
    ${running ? `<p>Running… ${pr.done ?? 0} / ${pr.total ?? "?"} done${pr.failed ? `, ${pr.failed} failed` : ""}</p>` : ""}
    ${st.run.state === "failed" ? `<p class="no">Failed: ${esc(st.run.error)}</p>` : ""}`;
  $("#aiRunBtn").disabled = $("#aiSumBtn").disabled = running || !st.available;
  if (running) setTimeout(() => { load(); loadAI(); }, 4000);
  const ids = (xs) => xs.map((i) => `<a href="#review" class="fid" data-id="${i}">${i}</a>`).join(" ");
  $("#aiSummary").innerHTML = !sum.headline ? `<p class="muted">No summary yet.</p>` : `
    <h3>${esc(sum.headline)}</h3><p>${esc(sum.overview)}</p>
    <h3>Top risks</h3><ol>${sum.top_risks.map((r) => `<li>${esc(r.why)} <span class="ids">${ids(r.finding_ids)}</span></li>`).join("")}</ol>
    <h3>Themes (root causes)</h3>${sum.themes.map((t) => `<div class="theme"><b>${esc(t.theme)}</b> <span class="ids">${ids(t.finding_ids)}</span>
      <p>${esc(t.root_cause)}</p><p class="muted"><b>Ask the consultant:</b> ${esc(t.ask_consultant)}</p></div>`).join("")}
    <p class="muted small">Written by ${esc(sum.model)} on ${esc(sum.made)} from the findings and AI opinions only.
      ${sum.guard?.unverified_numbers?.length ? `Numbers not found in the input: ${esc(sum.guard.unverified_numbers.join(", "))}.` : "Every number traced to the input."}</p>`;
}
$("#aiSummary").addEventListener("click", (e) => { const a = e.target.closest("a.fid"); if (a) { selId = a.dataset.id; setTimeout(() => select(a.dataset.id), 0); } });
async function startAI(summaryOnly) {
  try { await api(`/api/ai/run?summary_only=${summaryOnly}`, { method: "POST" }); toast("AI review started"); loadAI(); }
  catch (e) { toast(e.message); }
}
$("#aiRunBtn").addEventListener("click", () => startAI(false));
$("#aiSumBtn").addEventListener("click", () => startAI(true));

// ---------------------------------------------------------------- letter preview

async function loadLetter() {
  const scope = $("#letterAll").checked ? "all" : "true";
  $("#letterDocx").href = `/api/letter.docx?scope=${scope}`;
  const c = await api(`/api/letter?scope=${scope}`);
  $("#letterOut").innerHTML = `<h3>${esc(c.title)}</h3><p class="muted">Date: ${esc(c.date)}</p><p>${esc(c.intro)}</p>` +
    (c.count ? c.groups.map((g) => `<h4>${g.severity} observations (${g.items.length})</h4><ol start="${g.items[0].no}">` +
      g.items.map((it) => `<li><b>${esc(it.title)}.</b> ${esc(it.text)}
        ${it.wording === "AI" ? '<span class="ai-tag likely_false">AI</span>' : ""}
        <a href="#review" class="fid" data-id="${it.finding_id}">${it.finding_id}</a>
        <div class="muted small">Reference: ${esc(it.reference)}. Action: ${esc(it.action)}</div></li>`).join("") + "</ol>").join("")
      : `<p class="muted">No confirmed findings yet – mark findings True in Review, or tick the box above.</p>`) +
    `<p>Reviewing officer</p>`;
}
$("#letterAll").addEventListener("change", loadLetter);
$("#letterOut").addEventListener("click", (e) => { const a = e.target.closest("a.fid"); if (a) { selId = a.dataset.id; setTimeout(() => select(a.dataset.id), 0); } });

// ---------------------------------------------------------------- ask the DPR

const chatHistory = [];
function mdLite(t) {  // bold, bullets, finding links – enough for the assistant's short answers
  return esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(^|[^*])\*([^*\n]+?)\*/g, "$1<i>$2</i>")
    .replace(/\b(F\d{3})\b/g, '<a href="#review" class="fid" data-id="$1">$1</a>')
    .split(/\n/).map((l) => /^\s*[*-] /.test(l) ? `<li>${l.replace(/^\s*[*-] /, "")}</li>` : l ? `<p>${l}</p>` : "").join("");
}
function chatAdd(role, html) {
  const d = document.createElement("div"); d.className = `msg ${role}`; d.innerHTML = html;
  $("#chatLog").appendChild(d); d.scrollIntoView({ block: "end" }); return d;
}
async function askDPR(q) {
  if (!q.trim()) return;
  chatAdd("user", esc(q)); $("#chatQ").value = ""; $("#chatSuggest").hidden = true;
  const wait = chatAdd("bot", '<span class="muted">Looking it up…</span>');
  try {
    const r = await api("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" },
                                      body: JSON.stringify({ question: q, history: chatHistory }) });
    const used = r.tools.length ? `<div class="muted small">Looked up: ${r.tools.map((t) => esc(t.name + "(" +
      Object.values(t.args).filter((v) => v !== "").join(", ") + ")")).join(" · ")}${r.model ? " · " + esc(r.model) : ""}</div>` : "";
    wait.innerHTML = mdLite(r.answer) + used;
    chatHistory.push({ role: "user", text: q }, { role: "model", text: r.answer });
  } catch (e) { wait.innerHTML = `<span class="no">${esc(e.message)}</span>`; }
}
$("#chatForm").addEventListener("submit", (e) => { e.preventDefault(); askDPR($("#chatQ").value); });
$("#chatSuggest").addEventListener("click", (e) => { const b = e.target.closest("button[data-q]"); if (b) askDPR(b.dataset.q); });
$("#chatLog").addEventListener("click", (e) => { const a = e.target.closest("a.fid"); if (a) { selId = a.dataset.id; setTimeout(() => select(a.dataset.id), 0); } });

// ---------------------------------------------------------------- compliance statement

const STATUS_TXT = { verified: ["Fix verified", "ok"], not_verified: ["Fix NOT verified", "no"], justified: ["Justification accepted", "ok"],
  not_justified: ["Justification rejected", "no"], needs_engineer: ["Needs engineer", "muted"], open: ["Still open", "no"],
  unmatched: ["Not matched", "muted"] };
function renderCompliance(r) {
  if (!r || !r.replies) { $("#stmtOut").innerHTML = ""; return; }
  const counts = Object.entries(r.counts).map(([k, n]) => `${STATUS_TXT[k]?.[0] ?? k}: <b>${n}</b>`).join(" · ");
  $("#stmtOut").innerHTML = `<p>Checked ${esc(r.checked)} against the ${esc(r.against)} · ${counts}</p>
    <table class="grid"><tr><th>Obs.</th><th>Consultant says</th><th>Result</th><th>Why</th></tr>
    ${r.replies.map((x) => `<tr><td><a href="#review" class="fid" data-id="${esc(x.finding_id)}">${esc(x.finding_id)}</a>
      <div class="muted small">${esc(x.title)}</div></td><td><b>${esc(x.response)}</b> – ${esc(x.claim)}</td>
      <td class="${STATUS_TXT[x.status]?.[1] ?? ""}">${STATUS_TXT[x.status]?.[0] ?? esc(x.status)}</td><td>${esc(x.why)}</td></tr>`).join("")}</table>
    ${r.not_addressed.length ? `<h3>Critical and Major observations with no reply (${r.not_addressed.length})</h3><p>` +
      r.not_addressed.map((x) => `<a href="#review" class="fid" data-id="${x.finding_id}">${x.finding_id}</a>`).join(" ") + "</p>" : ""}`;
}
$("#stmtSample").addEventListener("click", async () => { $("#stmt").value = (await api("/api/compliance/sample")).text; });
$("#stmtBtn").addEventListener("click", async () => {
  $("#stmtBtn").disabled = true; $("#stmtBtn").textContent = "Checking…";
  try { renderCompliance(await api("/api/compliance", { method: "POST", headers: { "Content-Type": "application/json" },
                                                        body: JSON.stringify({ text: $("#stmt").value }) })); }
  catch (e) { toast(e.message); }
  $("#stmtBtn").disabled = false; $("#stmtBtn").textContent = "Check replies";
});
$("#stmtOut").addEventListener("click", (e) => { const a = e.target.closest("a.fid"); if (a) { selId = a.dataset.id; setTimeout(() => select(a.dataset.id), 0); } });

// ---------------------------------------------------------------- reviewer name and audit trail

const who = $("#reviewer");
who.value = decodeURIComponent((document.cookie.match(/(?:^|; )reviewer=([^;]*)/) || [, ""])[1]);
who.addEventListener("change", () => {
  document.cookie = `reviewer=${encodeURIComponent(who.value.trim())}; path=/; max-age=31536000; SameSite=Lax`;
  toast(`Reviewing as ${who.value.trim() || "unknown"}`);
});

async function loadAudit() {
  const rows = await api("/api/audit");
  for (const r of rows) for (const k of ["old_value", "new_value"]) r[k] = r[k].replace(/ \| ?$/, "");  // older rows: "true | "
  $("#auditTable").innerHTML = `<tr><th>When</th><th>Who</th><th>Action</th><th>Finding</th><th>Before</th><th>After</th></tr>` +
    rows.map((r) => `<tr><td class="mono">${esc(r.at.replace("T", " "))}</td><td>${esc(r.reviewer)}</td><td>${esc(r.action)}</td>
      <td class="mono">${esc(r.target)}</td><td>${esc(r.old_value)}</td><td>${esc(r.new_value)}</td></tr>`).join("");
  const m = await api("/api/memory");
  $("#memoryTable").innerHTML = `<tr><th>Check</th><th>Reviewed</th><th>Confirmed</th><th>Rejected</th><th>Rejected %</th></tr>` +
    m.map((r) => `<tr><td class="mono">${esc(r.check_name)}</td><td>${r.reviewed}</td><td>${r.confirmed}</td>
      <td>${r.rejected}</td><td>${r.rejected_pct}%</td></tr>`).join("");
}
