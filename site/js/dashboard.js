// Data-driven Live Compatibility Dashboard & Benchmark Summary loader.
// Reads site/data/compat_coverage.json and site/data/bench_summary.json.

const STATUS_META = {
  supported_verified: { label: "Verified", badge: "badge-success" },
  supported_partial: { label: "Partial", badge: "badge-warn" },
  supported_http_only: { label: "HTTP / CLI Only", badge: "badge-info" },
  fail_closed_unsupported: { label: "Fail-Closed", badge: "badge-crimson" },
  unverified: { label: "Unverified", badge: "badge-neutral" },
  not_implemented: { label: "Not Implemented", badge: "badge-neutral" },
};

function renderCompatDashboard(data) {
  const kpiWrap = document.getElementById("compat-kpis");
  const catWrap = document.getElementById("compat-categories");
  const searchInput = document.getElementById("compat-search");
  const catSelect = document.getElementById("compat-category-filter");
  const pillsWrap = document.getElementById("compat-status-pills");
  const tbody = document.getElementById("compat-table-body");
  const metaLine = document.getElementById("compat-result-meta");

  if (!kpiWrap || !catWrap || !tbody) return;

  const m = data.metrics;
  const kpis = [
    {
      label: "Live Driver Parity",
      value: `${m.driver_compatibility.overall.match}/${m.driver_compatibility.overall.total} (${m.driver_compatibility.overall.pass_rate_percent.toFixed(0)}%)`,
      sub: `pymongo ${data.driver_versions.pymongo} · mongodb ${data.driver_versions.node_driver} · mongoose ${data.driver_versions.mongoose_app}`,
    },
    {
      label: "Core CRUD Verified",
      value: `${m.core_crud_coverage.percent.toFixed(2)}%`,
      sub: `${m.core_crud_coverage.numerator}/${m.core_crud_coverage.denominator} strict (${m.core_crud_coverage.including_partial_numerator}/${m.core_crud_coverage.denominator} incl. partial)`,
    },
    {
      label: "Catalog Coverage",
      value: `${m.verified_feature_coverage.percent.toFixed(2)}%`,
      sub: `${m.verified_feature_coverage.numerator}/${m.verified_feature_coverage.denominator} strict (${m.verified_feature_coverage.including_partial_percent.toFixed(2)}% incl. partial)`,
    },
    {
      label: "Silent-Ignore Violations",
      value: String(m.driver_compatibility.overall.silent_ignore_violations),
      sub: `Verified ${data.last_verified_date} vs mongod ${data.target_mongodb_version}`,
    },
  ];

  kpiWrap.textContent = "";
  for (const item of kpis) {
    const card = document.createElement("div");
    card.className = "kpi-card";
    const lbl = document.createElement("div");
    lbl.className = "kpi-label";
    lbl.textContent = item.label;
    const val = document.createElement("div");
    val.className = "kpi-value";
    val.textContent = item.value;
    const sub = document.createElement("div");
    sub.className = "kpi-sub";
    sub.textContent = item.sub;
    card.append(lbl, val, sub);
    kpiWrap.appendChild(card);
  }

  // Category breakdown bars
  catWrap.textContent = "";
  const catTitles = new Map();
  for (const cat of data.categories) {
    catTitles.set(cat.id, cat.title);
    const total = Math.max(1, cat.counts.total);
    const card = document.createElement("div");
    card.className = "cat-card";

    const head = document.createElement("div");
    head.className = "cat-card-head";
    const title = document.createElement("span");
    title.className = "cat-card-title";
    title.textContent = cat.title;
    const stat = document.createElement("span");
    stat.className = "cat-card-stat";
    stat.textContent = `${cat.counts.supported_verified}/${cat.counts.total} verified`;
    head.append(title, stat);

    const bar = document.createElement("div");
    bar.className = "stacked-bar";
    bar.setAttribute("role", "img");
    bar.setAttribute(
      "aria-label",
      `${cat.title}: ${cat.counts.supported_verified} verified, ${cat.counts.supported_partial} partial, ${cat.counts.supported_http_only} HTTP-only, ${cat.counts.fail_closed_unsupported} fail-closed, ${cat.counts.unverified} unverified, ${cat.counts.not_implemented} not implemented out of ${cat.counts.total}`
    );

    const segs = [
      ["seg-verified", cat.counts.supported_verified],
      ["seg-partial", cat.counts.supported_partial],
      ["seg-http", cat.counts.supported_http_only],
      ["seg-failclosed", cat.counts.fail_closed_unsupported],
      ["seg-unverified", cat.counts.unverified],
      ["seg-notimpl", cat.counts.not_implemented],
    ];
    for (const [cls, count] of segs) {
      if (count > 0) {
        const seg = document.createElement("span");
        seg.className = cls;
        seg.style.width = `${(count / total) * 100}%`;
        bar.appendChild(seg);
      }
    }
    card.append(head, bar);
    catWrap.appendChild(card);

    if (catSelect) {
      const opt = document.createElement("option");
      opt.value = cat.id;
      opt.textContent = `${cat.title} (${cat.counts.total})`;
      catSelect.appendChild(opt);
    }
  }

  let activeStatus = "all";
  let activeCategory = "all";
  let queryText = "";

  // Status filter pills
  if (pillsWrap) {
    pillsWrap.textContent = "";
    const statusEntries = [
      ["all", `All (${data.total_catalog_features})`],
      ...Object.entries(STATUS_META).map(([key, info]) => [
        key,
        `${info.label} (${data.status_counts[key] || 0})`,
      ]),
    ];
    for (const [key, label] of statusEntries) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pill-btn";
      btn.dataset.status = key;
      btn.setAttribute("aria-pressed", String(key === activeStatus));
      btn.textContent = label;
      btn.addEventListener("click", () => {
        activeStatus = key;
        for (const p of pillsWrap.querySelectorAll(".pill-btn")) {
          p.setAttribute("aria-pressed", String(p.dataset.status === activeStatus));
        }
        renderRows();
      });
      pillsWrap.appendChild(btn);
    }
  }

  function renderRows() {
    const q = queryText.trim().toLowerCase();
    const filtered = data.features.filter((f) => {
      if (activeStatus !== "all" && f.status !== activeStatus) return false;
      if (activeCategory !== "all" && f.category !== activeCategory) return false;
      if (q) {
        const hay = `${f.name} ${f.id} ${f.category} ${catTitles.get(f.category) || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (metaLine) {
      metaLine.textContent = `Showing ${filtered.length} of ${data.features.length} cataloged MongoDB features`;
    }

    tbody.textContent = "";
    if (filtered.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.textContent = "No features match the current search and filter criteria.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const feat of filtered) {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const nameStrong = document.createElement("strong");
      nameStrong.textContent = feat.name;
      const idCode = document.createElement("div");
      idCode.className = "kpi-sub";
      const code = document.createElement("code");
      code.textContent = feat.id;
      idCode.appendChild(code);
      tdName.append(nameStrong, idCode);

      const tdCat = document.createElement("td");
      tdCat.textContent = catTitles.get(feat.category) || feat.category;

      const tdStatus = document.createElement("td");
      const meta = STATUS_META[feat.status] || { label: feat.status, badge: "badge-neutral" };
      const badge = document.createElement("span");
      badge.className = `badge ${meta.badge}`;
      badge.textContent = meta.label;
      tdStatus.appendChild(badge);

      const tdNotes = document.createElement("td");
      const parts = [];
      if (feat.evidence_count > 0) {
        parts.push(`${feat.evidence_count} live compat case${feat.evidence_count === 1 ? "" : "s"}`);
      }
      if (feat.wire_rejection_error && feat.wire_rejection_error.code !== undefined) {
        parts.push(`Wire error ${feat.wire_rejection_error.code} (${feat.wire_rejection_error.code_name || "error"})`);
      }
      if (feat.http_alternative) {
        parts.push(`Alt: ${feat.http_alternative}`);
      }
      if (Array.isArray(feat.caveats) && feat.caveats.length > 0) {
        parts.push(feat.caveats.join("; "));
      }
      tdNotes.textContent = parts.length ? parts.join(" · ") : "—";

      tr.append(tdName, tdCat, tdStatus, tdNotes);
      tbody.appendChild(tr);
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      queryText = searchInput.value;
      renderRows();
    });
  }
  if (catSelect) {
    catSelect.addEventListener("change", () => {
      activeCategory = catSelect.value;
      renderRows();
    });
  }

  renderRows();
}

function renderBenchSummary(data) {
  const tbody = document.getElementById("bench-table-body");
  const provEl = document.getElementById("bench-provenance");
  if (!tbody) return;

  const lc = data.lifecycle;
  const crud = data.crud_140;
  const mg = data.mongoose_suite;
  const fp = data.footprint;

  const rows = [
    [
      "Startup + Ping + Stop (median of 5)",
      `${lc.mongoms.total_ms.median.toFixed(1)} ms`,
      `${lc.bloodb_disk.total_ms.median.toFixed(1)} ms (${(lc.mongoms.total_ms.median / lc.bloodb_disk.total_ms.median).toFixed(1)}×)`,
      `${lc.bloodb_memory.total_ms.median.toFixed(1)} ms (${(lc.mongoms.total_ms.median / lc.bloodb_memory.total_ms.median).toFixed(1)}×)`,
    ],
    [
      "140-op OP_MSG CRUD Total (median of 5)",
      `${crud.mongoms_default.total_ms.median.toFixed(1)} ms (j:false) / ${crud.mongoms_j_true.total_ms.median.toFixed(1)} ms (j:true)`,
      `${crud.bloodb_disk.total_ms.median.toFixed(1)} ms (${(crud.mongoms_default.total_ms.median / crud.bloodb_disk.total_ms.median).toFixed(1)}× vs j:false)`,
      `${crud.bloodb_memory.total_ms.median.toFixed(1)} ms (${(crud.mongoms_default.total_ms.median / crud.bloodb_memory.total_ms.median).toFixed(1)}× vs j:false)`,
    ],
    [
      `Mongoose v9 Suite (${mg.cases} cases) Total`,
      `${mg.mongoms.total_ms.median.toFixed(1)} ms`,
      `${mg.bloodb_disk.total_ms.median.toFixed(1)} ms (${(mg.mongoms.total_ms.median / mg.bloodb_disk.total_ms.median).toFixed(1)}×)`,
      `${mg.bloodb_memory.total_ms.median.toFixed(1)} ms (${(mg.mongoms.total_ms.median / mg.bloodb_memory.total_ms.median).toFixed(1)}×)`,
    ],
    [
      "Peak RSS (VmHWM, Mongoose Suite)",
      `${fp.peak_rss_mongoms_mib.toFixed(1)} MiB`,
      `${fp.peak_rss_bloodb_mib.toFixed(1)} MiB (~${Math.round(fp.peak_rss_mongoms_mib / fp.peak_rss_bloodb_mib)}× less)`,
      `${fp.peak_rss_bloodb_mib.toFixed(1)} MiB (~${Math.round(fp.peak_rss_mongoms_mib / fp.peak_rss_bloodb_mib)}× less)`,
    ],
    [
      "Binary / npm Footprint",
      `${fp.mongod_binary_mib.toFixed(1)} MiB binary / ${fp.mongoms_npm_mib.toFixed(1)} MiB npm (${fp.mongoms_npm_packages} pkgs)`,
      `${fp.bloodb_portable_mib.toFixed(2)} MiB binary / ${fp.bloodb_npm_kib.toFixed(1)} KiB npm (${fp.bloodb_npm_deps} deps)`,
      `${fp.bloodb_portable_mib.toFixed(2)} MiB binary / ${fp.bloodb_npm_kib.toFixed(1)} KiB npm (${fp.bloodb_npm_deps} deps)`,
    ],
  ];

  tbody.textContent = "";
  for (const r of rows) {
    const tr = document.createElement("tr");
    r.forEach((cell, idx) => {
      const td = document.createElement(idx === 0 ? "th" : "td");
      if (idx === 0) td.scope = "row";
      td.textContent = cell;
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  }

  if (provEl) {
    const p = data.provenance;
    provEl.textContent = `Measured ${p.measured_date} on ${p.os} (${p.nproc} vCPU, Linux ${p.kernel}) comparing mongod ${p.mongo_version} vs BlooDB v${p.bloodb_version} (${p.bloodb_commit}, Blood ${p.blood_toolchain}). Disk mode uses per-append WAL fsync (SyncMode.Stable); --in-memory uses std.sys.MemFs with 0 sync calls.`;
  }
}

export async function initDashboards() {
  try {
    const [compatResp, benchResp] = await Promise.all([
      fetch("./data/compat_coverage.json"),
      fetch("./data/bench_summary.json"),
    ]);
    if (compatResp.ok) {
      const compatData = await compatResp.json();
      renderCompatDashboard(compatData);
    }
    if (benchResp.ok) {
      const benchData = await benchResp.json();
      renderBenchSummary(benchData);
    }
  } catch (err) {
    console.error("Failed to load site data:", err);
  }
}
