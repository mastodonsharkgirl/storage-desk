"use strict";
const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const num = (n) => n.toLocaleString("en-US");
const gb = (n) => (n / 1e9).toFixed(2);
const date = (t) => new Date(t * 1000);
const day = (t) =>
  date(t).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
const tm = (t, seconds = true) =>
  date(t).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    ...(seconds ? { second: "2-digit" } : {}),
  });
const stamp = (t) => day(t) + " · " + tm(t);
const inputTime = (t) =>
  new Date((t - date(t).getTimezoneOffset() * 60) * 1000)
    .toISOString()
    .slice(0, 19);
const bytes = (v, signed = false) => {
  if (v == null) return "—";
  const a = Math.abs(v);
  const unit =
    a >= 1e9
      ? [1e9, "GB"]
      : a >= 1e6
        ? [1e6, "MB"]
        : a >= 1e3
          ? [1e3, "KB"]
          : [1, "B"];
  const sign = v < 0 ? "−" : v > 0 && signed ? "+" : "";
  return (
    sign +
    Number((a / unit[0]).toFixed(unit[0] === 1e9 ? 2 : 1)) +
    " " +
    unit[1]
  );
};
const net = (v) =>
  `<span class="net ${v > 0 ? "up" : v < 0 ? "down" : ""}">${bytes(v, true)}</span>`;
let current,
  request = 0,
  latest,
  timeout,
  activeMode = "folders",
  investigation = "";
const filter = {
  hours: 24,
  drive: "all",
  mode: "folders",
  order: "growth",
  q: "",
  skip: 0,
};
async function api(path, data) {
  const opts = {
    cache: "no-store",
    headers: { "X-Storage-Desk": "1" },
    signal: AbortSignal.timeout(15000),
  };
  if (data) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(data);
  }
  const res = await fetch("/api/" + path, opts);
  if (!res.ok)
    throw new Error(
      res.status === 400
        ? "Check the limits or wait one minute before testing again."
        : "Service unavailable",
    );
  return res.json();
}
function state(group, key, value) {
  document
    .querySelectorAll(group + " button")
    .forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset[key] === String(value))),
    );
}
function range() {
  state("#ranges", "hours", filter.end ? "custom" : filter.hours);
  $("#custom").setAttribute("aria-pressed", String(!!filter.end));
}
function chart(d) {
  if (d.points.length < 2)
    return '<div class="hint">Waiting for the next 30-second reading…</div>';
  const all = d.points.map((p) => p[1]);
  const low = Math.min(...all),
    high = Math.max(...all);
  const scale = Math.max(high - low, 1000000),
    color = d.letter === "C" ? "#14654f" : "#27628a";
  const coords = d.points.map(([t, v]) => [
    (500 * (t - d.first)) / (d.last - d.first),
    64 - ((v - low + (scale - high + low) * 0.5) / scale) * 55,
  ]);
  const points = coords
    .map((p) => p.map((v) => v.toFixed(2)).join(","))
    .join(" ");
  const id = "g" + d.letter;
  return `<svg role="img" aria-label="Free space from ${gb(all[0])} to ${gb(all.at(-1))} GB, low ${gb(low)} GB" viewBox="0 0 500 72" preserveAspectRatio="none">
 <defs><linearGradient id="${id}" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="${color}" stop-opacity=".19"/><stop offset="100%" stop-color="${color}" stop-opacity=".02"/></linearGradient></defs>
 <path d="M0 9H500 M0 37H500 M0 64H500" stroke="#e4ebe6" stroke-dasharray="4 3" fill="none"/>
 <polygon fill="url(#${id})" points="0,72 ${points} 500,72"/>
 <polyline fill="none" stroke="${color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke" points="${points}"/>
 </svg><div class="times flex"><span>${day(d.first)} · ${tm(d.first, false)}</span><span>Low ${gb(low)} GB</span><span>${day(d.last)} · ${tm(d.last, false)}</span></div><output hidden></output>`;
}
function card(d) {
  const status = d.available ? d.level : "Offline",
    r = d.recent;
  const spike = d.spike;
  const caption =
    d.used == null
      ? "Collecting readings"
      : bytes(Math.abs(d.used)) +
        (d.used > 0 ? " less free" : d.used < 0 ? " more free" : " change");
  return `<article class="card">
 <div class="flex"><h2 class="letter"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M2 14 5 5h14l3 9"/><rect x="2" y="13" width="20" height="7" rx="2"/><path d="M6 16.5h.1M10 16.5h.1"/></svg>Drive ${d.letter}:</h2>
 <span class="tag ${status}">${status === "Low" ? "Low space" : status}</span></div>
 <div class="flex"><div class="value">${r ? gb(r.free) : "—"} <span>GB free ${d.available ? "now" : "at last check"}</span></div>
 <span class="net ${d.used > 0 ? "up" : d.used < 0 ? "down" : ""}">${caption}</span></div>
 <p class="muted">${r ? gb(r.total) + " GB capacity · " + ((100 * r.free) / r.total).toFixed(1) + "% free" : "No current reading"}</p>
 <div class="plot" data-chart="${d.letter}" tabindex="0" role="group" aria-label="Free space on ${d.letter}. Use arrow keys for readings.">${chart(d)}</div>
 <div class="metrics"><div><span class="muted">Net file growth</span><strong>${net(d.used == null ? null : d.attributed)}</strong></div>
 <div><span class="muted">Difference from Windows</span><strong>${bytes(d.used == null ? null : d.used - d.attributed, true)}</strong></div></div>
 <div class="flex foot">${spike ? `<button class="jump" data-spike="${d.letter}">Biggest drop · ${bytes(spike[0])} at ${tm(spike[2])} →</button>` : "<span>No drop recorded</span>"}
 <span>${num(d.count)} readings${d.gaps ? " · " + num(d.gaps) + " gaps" : ""}</span></div></article>`;
}
function inspectPlots(data) {
  document.querySelectorAll(".plot").forEach((el) => {
    const d = data.drives.find((v) => v.letter === el.dataset.chart);
    if (!d || d.points.length < 2) return;
    let i = d.points.length - 1;
    const out = el.querySelector("output");
    function show() {
      const [t, n] = d.points[i];
      out.hidden = false;
      out.textContent = stamp(t) + " · " + gb(n) + " GB free";
    }
    el.onpointermove = (e) => {
      const rect = el.getBoundingClientRect(),
        t =
          d.first + ((d.last - d.first) * (e.clientX - rect.left)) / rect.width;
      i = d.points.reduce(
        (best, p, j) =>
          Math.abs(p[0] - t) < Math.abs(d.points[best][0] - t) ? j : best,
        0,
      );
      show();
    };
    el.onfocus = show;
    el.onpointerleave = el.onblur = () => (out.hidden = true);
    el.onkeydown = (e) => {
      if (e.key === "Escape") out.hidden = true;
      if (["ArrowLeft", "ArrowRight"].includes(e.key)) {
        e.preventDefault();
        i = Math.max(
          0,
          Math.min(d.points.length - 1, i + (e.key === "ArrowRight" ? 1 : -1)),
        );
        show();
      }
    };
  });
}
function table(data) {
  const names = {
    folders: "Folder",
    files: "File",
    events: "File event",
    areas: "Location",
  };
  const pathMode = ["folders", "areas"].includes(activeMode);
  const rows = data.entries
    .map((r, i) => {
      const n = r.name.lastIndexOf("\\");
      const name = r.name.slice(n + 1) || r.name,
        folder = r.name.slice(0, n + 1);
      const info = r.files > 1 ? num(r.files) + " files · " : "";
      return `<tr><td>
  ${activeMode === "events" ? `<b>${esc(name)}</b>` : `<button class="pick" data-index="${i}" title="${esc(r.name)}">${esc(name)} ↗</button>`}
  <div class="path">${esc(folder)}</div><div class="meta">${info}${num(r.observations)} change${r.observations === 1 ? "" : "s"}${r.unknown ? " · earlier size unknown for " + num(r.unknown) : ""}</div></td>
  <td data-key="Added">${bytes(r.added)}</td><td data-key="Removed">${bytes(r.removed)}</td><td data-key="Net change">${net(r.net)}</td>
  <td class="when" title="${stamp(r.since)} – ${stamp(r.t)}">${day(r.t)} <span>${tm(r.t)}</span></td></tr>`;
    })
    .join("");
  $("#table").innerHTML = rows
    ? `<table><thead><tr><th>${names[activeMode]}</th><th>Added</th><th>Removed</th><th>Net change</th><th>Last seen</th></tr></thead><tbody>${rows}</tbody></table>`
    : '<div class="blank">No recorded changes match this view. Try a wider range or clear the search.</div>';
  const label =
    activeMode === "areas"
      ? "Projects and parent folders. Partial hours use retained file events. Select a location to see its files."
      : pathMode
        ? "Select a folder to see the files inside it. Each row counts files directly in that folder."
        : activeMode === "events"
          ? "Each row covers up to about 10 seconds of changes to a file."
          : "Select a file to see when its size changed.";
  $("#explain").textContent =
    label + " Positive values use space. Negative values release it.";
  $("#prev").disabled = !filter.skip;
  $("#next").disabled = filter.skip + data.entries.length >= data.count;
  $("#page").textContent = data.count
    ? num(filter.skip + 1) +
      "–" +
      num(filter.skip + data.entries.length) +
      " of " +
      num(data.count)
    : "0 results";
  $("#export").disabled = !data.entries.length;
  $("#export").textContent = "Export page";
  $("#export").title = "Save the displayed rows as a private CSV file";
}
function log(data) {
  $("#log").innerHTML =
    data.alerts
      .map(
        (a) =>
          `<article><b>${esc(a.kind)}</b><p>${esc(a.message)}</p><span class="muted">${stamp(a.t)} · ${esc(a.delivery)}</span></article>`,
      )
      .join("") || "<p>No alerts yet.</p>";
}
function render(data) {
  current = data;
  activeMode = filter.mode;
  const warn =
    !!data.error ||
    data.now - data.written > 50 ||
    data.drives.some((d) => !d.available || d.watch?.watch !== "Watching");
  $("#live").className = warn ? "warn" : "";
  $("#live").textContent = warn ? "Check recording" : "Recording";
  const checked = Math.max(...data.drives.map((d) => d.recent?.t || 0));
  $("#asof").textContent = checked
    ? "Last reading " + stamp(checked) + " · Every 30 seconds"
    : "Waiting for Windows";
  $("#overview").hidden = !data.overview;
  if ($("#drive").options.length !== data.letters.length + 1) {
    $("#drive").innerHTML =
      '<option value="all">All drives</option>' +
      data.letters
        .map((s) => `<option value="${s}">Drive ${s}:</option>`)
        .join("");
  }
  $("#drive").value = filter.drive;
  const issues = [
    data.error,
    ...data.issues.map((i) => stamp(i.t) + " " + i.message),
  ];
  if (warn)
    issues.push(
      "Check Recording status below for unavailable drives or interrupted monitoring.",
    );
  if (data.settings.quiet > data.now)
    issues.push(
      "Windows alerts paused until " +
        stamp(data.settings.quiet) +
        ". Recording continues.",
    );
  $("#error").textContent = issues.filter(Boolean).join(" ");
  $("#error").hidden = !$("#error").textContent;
  $("#cards").innerHTML = data.drives.map(card).join("");
  inspectPlots(data);
  const dates = data.drives.map((d) => d.first).filter(Boolean);
  $("#coverage").textContent = dates.length
    ? stamp(Math.min(...dates)) + " – " + stamp(data.end)
    : "No capacity readings in this range";
  $("#context").textContent = investigation;
  $("#context").hidden = !investigation;
  $("#status").innerHTML =
    data.drives
      .map(
        (
          d,
        ) => `<p><b>${d.letter}:</b> ${d.watch ? esc(d.watch.watch) + " · " + esc(d.watch.phase) + " · " + num(d.watch.scanned) + " files checked · " + num(d.watch.indexed) + " large sizes tracked · " + num(d.watch.skipped) + " skipped · " + num(d.watch.gaps) + " event gaps" : "Unavailable"}
 <br>Oldest reading ${d.oldest ? stamp(d.oldest) : "pending"} · Oldest retained file event ${d.detail ? stamp(d.detail) : "pending"}</p>`,
      )
      .join("") +
    `<p>Monitor started ${stamp(data.started)}. File changes saved through ${data.written ? stamp(data.written) : "startup"}. Thresholds apply to all watched drives.</p>`;
  table(data);
  log(data);
}
async function load() {
  const seq = ++request;
  $("#refresh").disabled = true;
  try {
    const data = await api("history?" + new URLSearchParams(filter));
    if (seq === request) {
      latest = { ...filter };
      render(data);
    }
  } catch {
    if (seq === request) {
      $("#error").textContent =
        "Could not refresh. Any numbers still shown are from the last successful check. Start Storage Desk Monitor and try Refresh.";
      $("#error").hidden = false;
      $("#live").textContent = "Offline";
      $("#live").className = "warn";
    }
  } finally {
    if (seq === request) $("#refresh").disabled = false;
  }
}

function changeMode(mode) {
  filter.mode = mode;
  filter.skip = 0;
  filter.order = mode === "events" ? "recent" : "growth";
  $("#order").value = filter.order;
  state("#modes", "mode", mode);
}
function live(hours) {
  investigation = "";
  filter.hours = hours;
  delete filter.start;
  delete filter.end;
  filter.skip = 0;
  $("#rangeform").hidden = true;
  range();
  load();
}
function setRange(start, end, context = "") {
  investigation = context;
  $("#rangeError").textContent = "";
  if (!start || !end || start >= end || end - start > 2592000) {
    $("#rangeError").textContent =
      "Choose an end after the start and a span up to 30 days.";
    return;
  }
  filter.start = start;
  filter.end = end;
  filter.skip = 0;
  $("#rangeform").hidden = false;
  $("#from").value = inputTime(start);
  $("#to").value = inputTime(end);
  range();
  load();
}
$("#refresh").onclick = () => load();
$("#ranges").onclick = (e) => {
  if (e.target.dataset.hours) live(Number(e.target.dataset.hours));
};
$("#custom").onclick = () => {
  const now = Math.floor(Date.now() / 1000);
  $("#rangeform").hidden = false;
  $("#rangeError").textContent = "";
  $("#from").value = inputTime(filter.start || now - 3600);
  $("#to").value = inputTime(filter.end || now);
  $("#from").focus();
};
$("#rangeform").onsubmit = (e) => {
  e.preventDefault();
  setRange(
    Date.parse($("#from").value) / 1000,
    Date.parse($("#to").value) / 1000,
  );
};
$("#reset").onclick = () => live(filter.hours);
$("#drive").onchange = (e) => {
  investigation = "";
  filter.drive = e.target.value;
  filter.skip = 0;
  load();
};
$("#order").onchange = (e) => {
  filter.order = e.target.value;
  filter.skip = 0;
  load();
};
$("#modes").onclick = (e) => {
  if (!e.target.dataset.mode) return;
  changeMode(e.target.dataset.mode);
  load();
};
$("#cards").onclick = (e) => {
  const letter = e.target.dataset.spike;
  if (!letter) return;
  const d = current.drives.find((d) => d.letter === letter);
  filter.drive = letter;
  filter.q = "";
  $("#query").value = "";
  changeMode("files");
  const [drop, start, end] = d.spike;
  const until = Math.min(current.now, end + 30);
  setRange(
    start,
    until,
    letter +
      ": lost " +
      bytes(drop) +
      " from " +
      stamp(start) +
      " to " +
      tm(end) +
      ". Showing another " +
      (until - end) +
      " seconds for delayed file events. Totals cover the full selected range.",
  );
  $("#activity").scrollIntoView();
};
$("#table").onclick = (e) => {
  const r = current.entries[e.target.dataset.index];
  if (!r) return;
  filter.q =
    r.name +
    (["areas", "folders"].includes(activeMode) && !r.name.endsWith("\\")
      ? "\\"
      : "");
  $("#query").value = filter.q;
  changeMode(activeMode === "files" ? "events" : "files");
  load();
  $("#activity").scrollIntoView();
};
$("#query").oninput = (e) => {
  clearTimeout(timeout);
  filter.q = e.target.value.trim();
  filter.skip = 0;
  timeout = setTimeout(load, 280);
};
for (const [id, amount] of [
  ["prev", -40],
  ["next", 40],
]) {
  $("#" + id).onclick = () => {
    filter.skip = Math.max(0, filter.skip + amount);
    load();
    $("#activity").scrollIntoView();
  };
}
$("#export").onclick = () => {
  const quote = (x) =>
    '"' +
    String(x)
      .replace(/^[=+@\t\r]/, "'$&")
      .replaceAll('"', '""') +
    '"';
  const names = [
    "path",
    "first_seen_utc",
    "last_seen_utc",
    "added_bytes",
    "removed_bytes",
    "net_bytes",
    "unknown_starts",
    "group",
  ];
  const data = current.entries.map((r) => [
    r.name,
    date(r.since).toISOString(),
    date(r.t).toISOString(),
    r.added,
    r.removed,
    r.net,
    r.unknown,
    latest.mode,
  ]);
  const blob = new Blob(
    [
      "\uFEFF" +
        [names, ...data].map((row) => row.map(quote).join(",")).join("\r\n"),
    ],
    { type: "text/csv;charset=utf-8" },
  );
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "storage-" + latest.mode + "-" + current.now + ".csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
};
function result(message, warn = false) {
  $("#result").textContent = message;
  $("#result").className = warn ? "warn" : "";
}
function showAlerts() {
  const s = current.settings;
  for (const key of ["low", "critical", "drop"])
    $("#prefs").elements[key].value = s[key];
  const paused = s.quiet > current.now;
  $("#quiet").innerHTML =
    '<option value="0">Alerts on</option><option value="1">1 hour</option><option value="4">4 hours</option><option value="24">24 hours</option>' +
    (paused ? '<option value="paused" selected disabled>Paused</option>' : "");
  result(
    paused
      ? "Paused until " + stamp(s.quiet)
      : "Low-space reminders repeat daily. Critical alerts can arrive sooner.",
  );
}
$("#bell").onclick = async () => {
  if (!current) await load();
  if (!current) return;
  showAlerts();
  $("#alerts").showModal();
};
$("#close").onclick = () => $("#alerts").close();
$("#prefs").onsubmit = async (e) => {
  e.preventDefault();
  const values = Object.fromEntries(
    [...new FormData(e.target)].map(([k, x]) => [k, Number(x)]),
  );
  if (values.low <= values.critical) {
    result("Critical space must be lower than low space.", true);
    return;
  }
  try {
    await api("settings", values);
    await load();
    result("Saved. Windows will apply these limits at the next reading.");
  } catch (e) {
    result(e.message, true);
  }
};
$("#quiet").onchange = async (e) => {
  try {
    await api("settings", { quiet: Number(e.target.value) });
    await load();
    showAlerts();
  } catch (e) {
    result(e.message, true);
  }
};
$("#test").onclick = async () => {
  $("#test").disabled = true;
  try {
    await api("test", {});
    result("Test queued. Check Recent alerts for the Windows result.");
    await load();
    setTimeout(load, 3500);
  } catch (e) {
    result(e.message, true);
  } finally {
    setTimeout(() => ($("#test").disabled = false), 60000);
  }
};
range();
load();
setInterval(() => {
  if (
    !document.hidden &&
    !$("#refresh").disabled &&
    !document.activeElement.closest("#table,#cards,#rangeform")
  )
    load();
}, 30000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) load();
});
