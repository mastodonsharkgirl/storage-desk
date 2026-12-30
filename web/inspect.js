"use strict";
const $ = (s) => document.querySelector(s);
const e = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const base = (s) => s?.split(/[\\/]/).pop() || s;
const when = (t) =>
  t
    ? new Date(t * 1000).toLocaleString("en-GB", {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "Unknown";
const n = (x) => Number(x || 0).toLocaleString("en-US");
const fmt = (x) =>
  x == null
    ? "—"
    : Math.abs(x) >= 1e9
      ? (x / 1e9).toFixed(2) + " GB"
      : Math.abs(x) >= 1e6
        ? (x / 1e6).toFixed(1) + " MB"
        : Math.abs(x) >= 1e3
          ? (x / 1e3).toFixed(1) + " KB"
          : n(x) + " B";
const sum = (list, key = "bytes") =>
  list.reduce((s, x) => s + (x[key] || 0), 0);
const badge = (label, style = "neutral") =>
  `<span class="tag ${style}">${e(label)}</span>`;
const fields = (values) =>
  `<dl>${values.map(([label, v]) => `<div><dt>${e(label)}</dt><dd>${e(v)}</dd></div>`).join("")}</dl>`;
const metrics = (pairs, blurb) =>
  `<div class="score">${pairs.map(([label, v]) => `<div><span>${e(label)}</span><strong>${e(v)}</strong></div>`).join("")}</div><p class="blurb">${e(blurb)}</p>`;
const title = (head, caption = "") =>
  `<div class="subhead"><h2>${e(head)}</h2><p class="muted">${e(caption)}</p></div>`;
const line = (name, v, text = "") =>
  `<div class="rowitem"><div class="flex"><b>${e(name)}</b><strong>${e(v)}</strong></div><p class="muted">${e(text)}</p></div>`;
const yn = (v) => (v == null ? "Unknown" : v ? "Yes" : "No");
const labels = {
  worktrees: "Worktree manager",
  models: "AI model inventory",
  cleanup: "Cleanup review",
  backups: "Backup receipts",
  activity: "Process activity",
  daily: "Daily summary & forecast",
};
const inventories = ["models", "worktrees", "cleanup"];
let view,
  report,
  rows = [],
  offset = 0,
  compare = false,
  turn = 0,
  jobTimer,
  searchTimer,
  dayIndex = 0,
  queued = false;
const perPage = 25;
function options(el, items) {
  el.innerHTML = items
    .map(([value, label]) => `<option value="${e(value)}">${e(label)}</option>`)
    .join("");
}
async function api(path, body) {
  const opt = {
    headers: { "X-Storage-Desk": "1" },
    cache: "no-store",
    signal: AbortSignal.timeout(25000),
  };
  if (body) {
    opt.method = "POST";
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch("/api/" + path, opt);
  if (!r.ok) throw Error();
  return r.json();
}
function error(msg = "") {
  $("#err").hidden = !msg;
  $("#err").textContent = msg;
}
function status(state) {
  const running = state.running;
  $("#busy").hidden = !running && !state.error;
  $("#busy").textContent = state.error || state.stage || "";
  $("#scan").disabled = running;
  clearTimeout(jobTimer);
  if (running) {
    queued = true;
    jobTimer = setTimeout(async () => {
      try {
        status(await api("job"));
      } catch {
        error("Scan status unavailable. Refresh to reconnect.");
      }
    }, 3500);
  } else if (queued) {
    queued = false;
    load();
  }
}
function setup() {
  view = location.hash.slice(1);
  if (!Object.hasOwn(labels, view)) view = "worktrees";
  compare = false;
  offset = 0;
  report = null;
  clearTimeout(searchTimer);
  $("#query").value = "";
  $("#pageTitle").textContent = labels[view];
  document.title = labels[view] + " · Storage Desk";
  document.querySelectorAll(".tabs a").forEach((a) => {
    if (a.hash === "#" + view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  const list = inventories.includes(view);
  $("#scan").hidden = !list && view !== "backups";
  $("#scan").textContent =
    view === "backups"
      ? "Reload ledger"
      : view === "cleanup"
        ? "Recheck caches"
        : "Rescan";
  $("#volume").hidden = $("#sort").hidden = $("#export").hidden = !list;
  $("#compare").hidden = view !== "worktrees";
  $("#query").hidden = !list && view !== "backups";
  $("#query").placeholder =
    view === "backups"
      ? "Search a path, file name, provider or SHA-256"
      : view === "models"
        ? "Search models, locations or engines"
        : "Search a project, name or path";
  $("#flag").hidden = !list && view !== "daily";
  $(".toolbar").hidden = view === "activity";
  $(".small").hidden = view === "activity" || view === "daily";
  $("#pager").hidden = true;
  $("#summary").innerHTML = "";
  $("#results").innerHTML = '<p class="blank">Loading local records…</p>';
  $("#asof").textContent = "Reading local history…";
  $("#sort").value = "size";
  options($("#volume"), [["", "All drives"]]);
  options($("#flag"), [["", "All results"]]);
  if (view === "daily") {
    options(
      $("#flag"),
      Array.from({ length: 30 }, (_, i) => [
        i,
        i === 0 ? "Today" : i === 1 ? "Yesterday" : i + " days ago",
      ]),
    );
    $("#flag").value = String(dayIndex);
  }
  load();
}
async function load() {
  const id = ++turn;
  $("#refresh").disabled = true;
  try {
    const data = await api(
      view === "activity"
        ? "activity"
        : view === "daily"
          ? "digest?day=" + dayIndex
          : view === "backups"
            ? "receipts?q=" + encodeURIComponent($("#query").value.trim())
            : "inspect?kind=" + view,
    );
    if (id !== turn) return;
    error();
    report = data;
    if (view === "daily") daily();
    else if (view === "activity") activity();
    else if (view === "backups") backup();
    else {
      settings();
      render();
    }
    if (data.job) status(data.job);
    else status(await api("job"));
  } catch {
    if (id === turn) {
      error(
        "Could not read the local monitor. Reopen Storage Desk Monitor, then refresh. Any results shown are from the last successful check.",
      );
      $("#asof").textContent = "Refresh failed";
    }
  } finally {
    if (id === turn) $("#refresh").disabled = false;
  }
}
function settings() {
  const v = $("#volume").value,
    f = $("#flag").value;
  const vols = [
    ...new Set(report.items.map((r) => r.drive).filter(Boolean)),
  ].sort();
  options($("#volume"), [
    ["", "All drives"],
    ...vols.map((d) => [d, "Drive " + d + ":"]),
  ]);
  $("#volume").value = vols.includes(v) ? v : "";
  const flags =
    view === "worktrees"
      ? [
          ["review", "Older & clean"],
          ["dirty", "Local changes"],
          ["unmerged", "Unmerged"],
          ["protected", "Protected"],
          ["unknown", "Incomplete checks"],
        ]
      : view === "models"
        ? [
            ["dupe", "Verified duplicates"],
            ["linked", "Shared links"],
            ["receipts", "Backup matches"],
            ["unchecked", "Unverified"],
            ...[...new Set(report.items.map((r) => r.engine))]
              .sort()
              .map((x) => [x, x]),
          ]
        : [
            ["low", "Low risk"],
            ["review", "Review first"],
            ["protected", "Protected"],
          ];
  const choices = [
    ["", "All results"],
    ...flags,
    ["keep", "Marked keep"],
    ["later", "Review later"],
  ];
  options($("#flag"), choices);
  $("#flag").value = choices.some((x) => x[0] === f) ? f : "";
  $("#sort").querySelector('[value="generated"]').hidden = view !== "worktrees";
  $("#sort").querySelector('[value="old"]').hidden = false;
  const time = report.timestamp || report.finished;
  $("#asof").textContent = time
    ? "Last scan " + when(time) + " · Saved on this laptop"
    : "No scan yet. Run a scan to populate this view.";
}
function match(r, flag) {
  if (!flag) return true;
  if (flag === "keep" || flag === "later") return r.mark === flag;
  if (view === "cleanup") return r.tier === flag;
  if (view === "worktrees")
    return flag === "dirty"
      ? r.dirty
      : flag === "unmerged"
        ? r.merged === false
        : r.status === flag;
  return flag === "dupe"
    ? r.state === "verified duplicate"
    : flag === "linked"
      ? r.links > 1
      : flag === "receipts"
        ? r.backup === "SHA-256 matches receipt"
        : flag === "unchecked"
          ? ["not verified", "changed"].includes(r.state)
          : r.engine === flag;
}
function stats(items) {
  const count = (key) => items.filter(key).length;
  if (view === "worktrees") {
    if (compare)
      return metrics(
        [
          ["Repository groups", n(items.length)],
          ["Checkouts", n(items.reduce((a, b) => a + b.paths.length, 0))],
          ["Potential overlap", fmt(sum(items))],
          ["Extra path matches", n(sum(items, "files"))],
        ],
        "Files of at least 64 KiB with matching relative paths and lengths. Contents may differ. Never add this estimate to cleanup savings.",
      );
    return metrics(
      [
        ["Scanned checkouts", n(items.length)],
        ["File lengths", fmt(sum(items))],
        ["Generated folders", fmt(sum(items, "generated"))],
        ["Older & clean", n(count((r) => r.status === "review"))],
      ],
      "Includes registered Git worktrees and development checkouts. Generated folders may contain custom code. Older, clean checkouts still need review. " +
        (report.incomplete
          ? "Some Git or file checks were incomplete. See each row."
          : ""),
    );
  }
  if (view === "models")
    return metrics(
      [
        ["Candidate files", n(items.length)],
        [
          $("#volume").value ? "Path lengths" : "Counted once",
          fmt($("#volume").value ? sum(items) : report.bytes),
        ],
        ["Extra identical copies", fmt(sum(items, "potential"))],
        [
          "Receipt matches",
          n(count((r) => r.backup === "SHA-256 matches receipt")),
        ],
      ],
      "Equal SHA-256 content can serve different tools. All model paths are protected. Filtered lengths can repeat hard links. The all-drive total counts each file identity once. " +
        n(report.unverified) +
        " unverified candidates · " +
        n(report.unresolved) +
        " unresolved Ollama references · " +
        n(report.errors) +
        " scan errors. Backup ledger · " +
        report.ledger +
        ".",
    );
  const low = items.filter((r) => r.tier === "low");
  return metrics(
    [
      ["Low-risk estimate", fmt(sum(low))],
      ["Eligible locations", n(low.length)],
      ["Review first", fmt(sum(items.filter((r) => r.tier === "review")))],
      ["Protected", fmt(sum(items.filter((r) => r.tier === "protected")))],
    ],
    "Only known regenerable caches qualify. Close related tools and recheck before acting. Estimates exclude shared links and overlap. The low-risk total is separate from model and worktree comparisons.",
  );
}
function receipt(r) {
  return `<p><b>${e(r.source)}</b> · ${fmt(r.bytes)}<br><code>${e(r.destination)}</code></p>`;
}
function detail(r) {
  if (view === "models") {
    return (
      fields([
        ["Engine", r.engine],
        ["Hard links", r.links],
        ["Modified", when(r.mtime)],
        ["Redundant length", fmt(r.potential)],
      ]) +
      `<p>${e(r.reason || "Model weights may be in active use. Keep the original path.")}</p>
   ${r.duplicateOf ? `<p>Identical to <code>${e(r.duplicateOf)}</code></p>` : ""}
   <p>SHA-256 · <code>${e(r.sha256 || "No content hash recorded")}</code></p>
   ${r.references?.length ? `<p>Referenced by ${e(r.references.join(", "))}</p>` : ""}
   <p><b>${e(r.backup)}</b> · Destinations have not been rechecked live.</p>
   ${r.receipts.map(receipt).join("")}`
    );
  }
  if (view === "cleanup")
    return (
      `<p>${e(r.reason)}</p>` +
      fields([
        ["Files counted", n(r.files)],
        ["Shared links excluded", n(r.shared)],
        ["Skipped", n(r.skipped)],
        ["Latest change", when(r.modified)],
      ])
    );
  if (compare) {
    return (
      `<p>Likely repeated data across ${n(r.paths.length)} checkouts. Matching size is not proof of identical content.</p>` +
      r.paths
        .map((path) => {
          const tree = report.items.find((i) => i.path === path);
          return `<div class="rowitem"><div class="flex"><b>${e(path)}</b><strong>${fmt(tree?.bytes)}</strong></div><p>${e(tree?.branch || "Detached or unknown")} · ${e(tree?.status)} · ${fmt(tree?.generated)} in generated folders</p></div>`;
        })
        .join("")
    );
  }
  return (
    `<p><b>${e(r.reason)}</b></p><p>Repository · <code>${e(r.repo || "Unresolved")}</code><br>Branch · ${e(r.branch || "Detached or unknown")} · ${e(r.head?.slice(0, 12))}</p>` +
    fields([
      ["Primary", yn(r.main)],
      ["Locked", yn(r.locked)],
      ["Local changes", yn(r.dirty)],
      ["Merged into primary", yn(r.merged)],
      ["Untracked entries", r.untracked ?? "Unknown"],
      ["Ignored entries", r.ignored ?? "Unknown"],
      ["Last change", when(r.modified)],
      ["Skipped", n(r.skipped)],
    ]) +
    (r.folders.length
      ? `<p><b>Generated folders</b> · ${n(r.folderCount)} detected</p><ul>${r.folders.map((f) => `<li>${fmt(f.bytes)} · ${e(f.kind)} · <code>${e(f.path)}</code>${f.tracked === true ? " · Git tracks files here" : f.tracked == null ? " · Git coverage unknown" : ""}${f.lockfile ? " · lockfile " + e(f.lockfile) : ""}</li>`).join("")}</ul>`
      : "")
  );
}
function item(r, i) {
  let name, where, col, hint, tag;
  if (compare) {
    name = base(r.repo);
    where = r.repo;
    col = n(r.files);
    hint = "extra matches";
    tag = badge(n(r.paths.length) + " trees");
  } else if (view === "worktrees") {
    name = base(r.path);
    where = r.path;
    col = fmt(r.generated);
    hint = "generated";
    tag = badge(
      { review: "Review", unknown: "Unknown", protected: "Protected" }[
        r.status
      ],
      r.status === "review" ? "hold" : "neutral",
    );
  } else if (view === "models") {
    name = r.references?.[0] || base(r.path);
    where = r.path;
    col = r.engine;
    hint = "model store";
    tag = badge(
      r.state === "verified duplicate"
        ? "Identical"
        : r.links > 1
          ? "Shared link"
          : r.state,
      r.state === "verified duplicate" ? "hold" : "neutral",
    );
  } else {
    name = r.name;
    where = r.path;
    col = n(r.files);
    hint = "files";
    tag = badge(
      { low: "Low risk", review: "Review first", protected: "Protected" }[
        r.tier
      ],
      r.tier === "low" ? "" : r.tier === "review" ? "hold" : "neutral",
    );
  }
  const mark = r.mark ? badge(r.mark === "keep" ? "Keep" : "Later", "") : null;
  return `<details data-row="${i}"><summary class="line"><div><h3>${e(name)}</h3><div class="muted">${e(where)}</div></div>
 <div class="col">${e(col)}<small>${hint}</small></div>${mark || tag}<div class="amount">${fmt(r.bytes)}<small>${compare ? "potential overlap" : "file size"}</small></div></summary>
 <div class="more">${mark ? tag : ""}${detail(r)}
 ${!compare ? `<div class="actions"><button data-choice="keep" aria-pressed="${r.mark === "keep"}">Keep</button><button data-choice="later" aria-pressed="${r.mark === "later"}">Review later</button>${r.mark ? '<button data-choice="clear">Clear mark</button>' : ""}<button data-copy="path">Copy path</button><a href="#backups" data-receipt="1">Find receipts</a></div>` : ""}
 </div></details>`;
}

function render() {
  const search = $("#query").value.trim().toLowerCase(),
    drive = $("#volume").value,
    flag = $("#flag").value;
  const subset = (compare ? report.comparisons || [] : report.items).filter(
    (r) =>
      !drive ||
      (compare
        ? r.paths.some((p) => p.toUpperCase().startsWith(drive + ":"))
        : r.drive === drive),
  );
  $("#summary").innerHTML = stats(subset);
  rows = subset.filter(
    (r) =>
      (compare || match(r, flag)) &&
      [
        r.path,
        r.branch,
        r.repo,
        r.name,
        r.engine,
        r.sha256,
        r.reason,
        ...(r.paths || []),
        ...(r.references || []),
      ]
        .join(" ")
        .toLowerCase()
        .includes(search),
  );
  const order = $("#sort").value;
  rows.sort((a, b) =>
    order === "old"
      ? (a.modified || a.mtime || 0) - (b.modified || b.mtime || 0)
      : order === "generated"
        ? b.generated - a.generated
        : b.bytes - a.bytes,
  );
  if (offset >= rows.length) offset = 0;
  $("#flag").hidden = $("#sort").hidden = compare;
  $("#compare").textContent = compare ? "Show checkouts" : "Compare";
  $("#count").textContent =
    n(rows.length) +
    " results · " +
    fmt(sum(rows)) +
    (compare
      ? " potential overlap"
      : view === "cleanup"
        ? " in this list"
        : " selected by filters");
  $("#export").disabled = !rows.length;
  $("#results").innerHTML =
    rows
      .slice(offset, offset + perPage)
      .map((r, i) => item(r, offset + i))
      .join("") ||
    '<p class="blank">No matching records. Clear the filters or run a new scan.</p>';
  $("#pager").hidden = rows.length <= perPage;
  $("#range").textContent =
    n(offset + 1) +
    " – " +
    n(Math.min(rows.length, offset + perPage)) +
    " of " +
    n(rows.length);
  $("#prev").disabled = !offset;
  $("#next").disabled = offset + perPage >= rows.length;
}
function backup() {
  $("#asof").textContent =
    report.state + " · " + n(report.total) + " local receipt records";
  $("#summary").innerHTML =
    '<p class="tip">Search a file name or folder to see where a copy was recorded. A receipt documents a past copy. Verify the destination again before removing anything.</p>';
  $("#count").textContent = report.count
    ? n(report.count) +
      (report.count === 1 ? " match" : " matches") +
      " · showing up to 60"
    : "";
  $("#results").innerHTML =
    report.items
      .map(
        (r) =>
          `<div class="rowitem"><b>${e(r.path)}</b>${receipt(r)}<p class="muted">${e(r.sha256 || "No SHA-256 on record")}</p></div>`,
      )
      .join("") ||
    `<p class="blank">${!report.total ? "Connect an existing local ledger using the setup instructions in the README." : $("#query").value ? "No matching receipt. This does not rule out other backups." : "Enter a file name, folder, provider or SHA-256 to search."}</p>`;
}
function activity() {
  $("#asof").textContent =
    report.error ||
    (report.last
      ? "Last process sample " + when(report.last)
      : "Waiting for first process sample");
  $("#summary").innerHTML =
    '<p class="tip">Windows reports process I/O across the computer, including network traffic and pipes. These counters cannot be added to disk usage. A program holding a file open may be reading it.</p>';
  $("#results").innerHTML =
    title(
      "Files observed in use",
      "Windows samples up to four large growing files per batch. Last 12 observations from the past day.",
    ) +
    (report.paths.map((r) => line(r.process, when(r.t), r.path)).join("") ||
      '<p class="blank">No open-file matches yet. Short-lived writes can finish before sampling.</p>') +
    title(
      "Programs with high write activity",
      "Top sampled processes in the last 15 minutes. Some processes restrict access.",
    ) +
    (report.programs
      .map((r) => line(r.name, fmt(r.bytes), when(r.t)))
      .join("") ||
      '<p class="blank">Collecting two Windows process readings…</p>');
}
function daily() {
  $("#asof").textContent = report.date + " · Local calendar day";
  const trend = report.drives
    .map((d) => {
      const f = d.forecast,
        waiting = f.state === "Collecting";
      return `<article class="box"><h2>${d.letter}: forecast</h2>
   <strong>${f.state === "Estimated" ? fmt(f.daily) + " per day" : e(f.state)}</strong>
   <p>${waiting ? "Needs three days with at least 18 hours of coverage each." : f.state === "Estimated" ? f.untilLow + " days to " + f.critical + " GB free · " + f.untilZero + " days to full if this rate continues." : "There is no reliable date for running out of space."}</p>
   <progress class="barline" max="3" value="${Math.min(3, f.days)}" aria-label="Days toward minimum forecast coverage"></progress><div class="muted">${f.days} qualifying days · 14-day lookback</div></article>`;
    })
    .join("");
  $("#summary").innerHTML =
    `<div class="trends">${trend}</div><p class="blurb">Forecasts always use the latest readings. The report below follows the selected date. A local Markdown summary is saved after midnight or on the next start.</p>`;
  $("#results").innerHTML =
    report.drives
      .map((d) =>
        !d.count
          ? title("Drive " + d.letter, "No readings for this day.")
          : title(
              "Drive " +
                d.letter +
                " · " +
                fmt(d.before) +
                " → " +
                fmt(d.free) +
                " free",
              when(d.first) +
                " – " +
                when(d.last) +
                " · " +
                (d.covered / 3600).toFixed(1) +
                " hours measured · " +
                d.issues +
                " recorded interruptions",
            ) +
            line(
              "Windows capacity change",
              fmt(Math.abs(d.used)) + (d.used > 0 ? " consumed" : " released"),
              "Lowest free space " + fmt(d.minimum),
            ) +
            [...d.grew, ...d.shrank]
              .map((r) =>
                line(
                  r.name,
                  (r.net > 0 ? "+" : "") + fmt(r.net),
                  fmt(r.added) +
                    " added · " +
                    fmt(r.removed) +
                    " removed · " +
                    when(r.t),
                ),
              )
              .join(""),
      )
      .join("") +
    '<p class="small">Partial hours use retained file events. Gaps and system allocations affect comparisons.</p>';
}
$("#results").onclick = async (ev) => {
  const b = ev.target.closest("button,a");
  if (!b || !b.closest("details")) return;
  const index = Number(b.closest("details").dataset.row);
  const r = rows[index];
  if (b.dataset.receipt) {
    ev.preventDefault();
    sessionStorage.setItem("receipt", r.path);
    location.hash = "backups";
    return;
  }
  if (b.dataset.copy) {
    try {
      await navigator.clipboard.writeText(r.path);
      b.textContent = "Copied";
    } catch {
      error("Clipboard unavailable. Select the path text to copy it.");
    }
    return;
  }
  if (b.dataset.choice) {
    try {
      const choice = b.dataset.choice;
      const seq = turn;
      await api("review", { id: r.id, decision: choice });
      if (seq !== turn) return;
      r.mark = choice === "clear" ? "" : choice;
      if (view === "cleanup") await load();
      else render();
      const row = $("#results").querySelector(
        'details[data-row="' + index + '"]',
      );
      if (row && rows[index] === r) {
        row.open = true;
        row.querySelector("summary").focus({ preventScroll: true });
      }
    } catch {
      error("Could not save this review mark. Refresh and try again.");
    }
  }
};
$("#query").oninput = () => {
  offset = 0;
  clearTimeout(searchTimer);
  if (view === "backups") searchTimer = setTimeout(load, 350);
  else if (report) render();
};
for (const id of ["flag", "volume", "sort"])
  $("#" + id).onchange = () => {
    offset = 0;
    if (view === "daily") {
      dayIndex = Number($("#flag").value);
      load();
    } else if (report) render();
  };
$("#compare").onclick = () => {
  if (!report) return;
  compare = !compare;
  offset = 0;
  $("#sort").value = "size";
  $("#query").value = "";
  $("#volume").value = "";
  $("#flag").value = "";
  render();
};
$("#refresh").onclick = load;
$("#scan").onclick = async () => {
  $("#scan").disabled = true;
  try {
    status(await api("scan", { kind: view === "backups" ? "receipts" : view }));
  } catch {
    error("Cannot start this local scan. Refresh to check its status.");
    $("#scan").disabled = false;
  }
};
for (const [k, v] of [
  ["next", perPage],
  ["prev", -perPage],
])
  $("#" + k).onclick = () => {
    offset = Math.max(offset + v, 0);
    render();
    $("#pane").scrollIntoView();
  };
$("#export").onclick = () => {
  const quote = (s) =>
    '"' +
    String(s ?? "")
      .replace(/^[=+\-@\t\r]/, "'$&")
      .replaceAll('"', '""') +
    '"';
  const data = [
    [
      "path",
      "bytes",
      "generated_bytes",
      "drive",
      "status",
      "mark",
      "reason",
      "backup",
      "sha256",
      "duplicate_of",
    ],
    ...rows.map((r) => [
      r.path || r.repo,
      r.bytes,
      r.generated,
      r.drive,
      r.status || r.state || r.tier || "Possible overlap",
      r.mark,
      r.reason,
      r.backup,
      r.sha256,
      r.duplicateOf,
    ]),
  ];
  const file = new Blob(
    ["\uFEFF" + data.map((row) => row.map(quote).join(",")).join("\r\n")],
    { type: "text/csv;charset=utf-8" },
  );
  const a = document.createElement("a");
  a.download = "storage-" + (compare ? "comparison" : view) + ".csv";
  a.href = URL.createObjectURL(file);
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
};
function navigate() {
  setup();
  if (view === "backups" && sessionStorage.getItem("receipt")) {
    $("#query").value = sessionStorage.getItem("receipt");
    sessionStorage.removeItem("receipt");
    load();
  }
}
window.addEventListener("hashchange", navigate);
setInterval(() => {
  if (view === "activity" && !document.hidden) load();
}, 30000);
navigate();
