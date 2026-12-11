let localitiesData = [];
let mapInstance = null;
let selectedPin = null;
let selectedHorizon = 5;
let lastPrediction = null;
let lastMetroComparison = null;

function resolveApiBase() {
  try {
    const params = new URLSearchParams(window.location.search);
    const paramBase = params.get("api");
    if (paramBase === "reset") {
      localStorage.removeItem("geoverse_api_base");
    } else if (paramBase && /^https?:\/\//i.test(paramBase.trim())) {
      const cleaned = paramBase.trim().replace(/\/+$/, "");
      localStorage.setItem("geoverse_api_base", cleaned);
      return cleaned;
    }
    const stored = localStorage.getItem("geoverse_api_base");
    if (stored && /^https?:\/\//i.test(stored)) {
      return stored.replace(/\/+$/, "");
    }
  } catch (_) {
    // ignore storage access errors
  }
  return (window.GEOVERSE_API_BASE || "").replace(/\/+$/, "");
}

const API_BASE = resolveApiBase();

function apiUrl(path) {
  return `${API_BASE}${path}`;
}

function apiFetch(path, options) {
  return fetch(apiUrl(path), options);
}

async function parseJsonOrThrow(res) {
  const ct = (res.headers.get("content-type") || "").toLowerCase();
  if (!ct.includes("application/json")) {
    throw new Error(`API returned HTTP ${res.status} (${ct || "non-JSON"})`);
  }
  return res.json();
}

// Model 3 Auxiliary Engine State
let m3Meta = null;
let m3MapInstance = null;
let m3RouteLayers = [];
let m3ClickState = 0;
let m3DoorstepOrigin = null; // { lat, lon, stationName, firstMile }
let m3DoorstepPreviewLayer = null;
let m3HasInitialRun = false;
let m3SimState = { active: false, timerId: null, marker: null, points: [], idx: 0 };

const M3_CORRIDOR_1 = [
  "PCMC", "Sant Tukaram Nagar", "Nashik Phata", "Kasarwadi", "Phugewadi",
  "Dapodi", "Bopodi", "Khadki", "Range Hill", "Shivaji Nagar",
  "District Court", "Kasba Peth", "Mahatma Phule Mandai", "Swargate",
];
const M3_CORRIDOR_2 = [
  "Vanaz", "Anand Nagar", "Paud Phata", "S.N.D.T College", "Garware College",
  "Deccan Gymkhana", "Chhatrapati Sambhaji Udyan", "PMC", "R.T.O Pune",
  "Pune Railway Station", "Ruby Hall Clinic", "Bund Garden", "Yerawada",
  "Kalyani Nagar", "Ramwadi",
];

function formatCompactINR(num) {
  if (num === null || num === undefined || Number.isNaN(Number(num))) return "—";
  const val = Number(num);
  const abs = Math.abs(val);
  const sign = val < 0 ? "-" : "";
  if (abs >= 10000000) return `${sign}₹${(abs / 10000000).toFixed(2)} Cr`;
  if (abs >= 100000) return `${sign}₹${(abs / 100000).toFixed(2)} L`;
  return `${sign}₹${Math.round(abs).toLocaleString("en-IN")}`;
}

function formatSignedINR(num) {
  const val = Number(num);
  return `${val > 0 ? "+" : ""}${formatCompactINR(val)}`;
}

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[&<>"'`]/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
    "`": "&#96;",
  }[ch]));
}

function formatPolicyCode(code) {
  const map = {
    None: "Standard Zone",
    Smart_City_Zone: "Smart City Zone",
    Ring_Road_Corridor: "Ring Road Corridor",
    PMAY_Affordable: "PMAY Affordable",
    PMC_PCMC_Piped: "PMC/PCMC Piped",
    Mixed_Borewell: "Mixed Borewell",
    Tanker_Dependent: "Tanker Dependent",
    Basic: "Basic",
    Standard: "Standard",
    Premium_Gated: "Premium Gated",
  };
  return map[code] || String(code || "—").replace(/_/g, " ");
}

function switchTab(tabName) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  if (tabName === "predict" && mapInstance) {
    setTimeout(() => mapInstance.invalidateSize(), 120);
  }
  if (tabName === "hotspots") {
    loadHotspots();
  }
  if (tabName === "model3") {
    ensureModel3Ready();
  }
}

function setupTabs() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
}

function getPropertyPayload() {
  const useCustom = document.getElementById("use-custom-coords").checked;
  const payload = {
    locality_name: document.getElementById("locality_name").value,
    property_type: document.getElementById("property_type").value,
    area_sqft: Number(document.getElementById("area_sqft").value),
    bedrooms: Number(document.getElementById("bedrooms").value),
    property_age_years: Number(document.getElementById("property_age_years").value),
    year_observed: Number(document.getElementById("year_observed").value),
    forecast_horizon_years: selectedHorizon,
    rera_registered: Number(document.getElementById("rera_registered").value),
    amenities_tier: document.getElementById("amenities_tier").value,
  };

  const schemeEl = document.getElementById("govt_scheme_benefit");
  if (schemeEl && schemeEl.value !== "") {
    payload.govt_scheme_benefit = schemeEl.value;
  }

  const waterEl = document.getElementById("water_supply_type");
  if (waterEl && waterEl.value !== "") {
    payload.water_supply_type = waterEl.value;
  }

  const rrEl = document.getElementById("ready_reckoner_psf");
  if (rrEl && rrEl.value !== "") {
    payload.ready_reckoner_psf = Number(rrEl.value);
  }

  const repoEl = document.getElementById("rbi_repo_rate_pct");
  if (repoEl && repoEl.value !== "") {
    payload.rbi_repo_rate_pct = Number(repoEl.value);
  }

  const metroOverride = document.getElementById("distance_to_metro_km").value;
  if (metroOverride !== "") {
    payload.distance_to_metro_km = Number(metroOverride);
  }

  if (useCustom) {
    const lat = Number(document.getElementById("latitude").value);
    const lon = Number(document.getElementById("longitude").value);
    if (!Number.isNaN(lat) && !Number.isNaN(lon) && lat !== 0 && lon !== 0) {
      delete payload.locality_name;
      payload.latitude = lat;
      payload.longitude = lon;
    }
  }
  return payload;
}

async function loadHealthAndBenchmarks() {
  const [healthRes, benchRes] = await Promise.all([
    apiFetch("/api/v1/health"),
    apiFetch("/api/v1/benchmark"),
  ]);
  const health = await parseJsonOrThrow(healthRes);
  const bench = await parseJsonOrThrow(benchRes);

  const metrics = health.evaluation_metrics || {};
  document.getElementById("pill-model").textContent =
    `${health.active_model_name} · R² ${metrics.r2_score ?? "—"}`;

  const provPill = document.getElementById("pill-provenance");
  const banner = document.getElementById("provenance-banner");
  const badge = document.getElementById("prov-badge");
  const provText = document.getElementById("provenance-text");

  if (health.is_synthetic_training_data) {
    provPill.textContent = "SYNTHETIC PRICE DATA (REAL GEO)";
    provPill.className = "pill pill-provenance synthetic";
    banner.className = "provenance-banner";
    badge.textContent = "SYNTHETIC CALIBRATION";
    provText.textContent =
      `Using documented Pune synthetic transaction data paired with real geospatial coordinates and live Model 3 transit times. ` +
      `2024 holdout: R²=${metrics.r2_score}, MAPE=${metrics.mape_pct}%. Multi-year projections compound infrastructure-driven appreciation.`;
  } else {
    provPill.textContent = "REAL UPLOADED CSV DATASET";
    provPill.className = "pill pill-provenance real";
    banner.className = "provenance-banner real";
    badge.textContent = "REAL CSV ACTIVE";
    provText.textContent =
      `Trained on uploaded real Pune transaction CSV (${bench.dataset_summary?.total_rows || "?"} rows). ` +
      `Holdout: R²=${metrics.r2_score}, MAPE=${metrics.mape_pct}%.`;
  }

  renderBenchmarkTable(bench);
}

function renderBenchmarkTable(bench) {
  const metrics = bench.evaluation_metrics || {};
  const ds = bench.dataset_summary || {};
  document.getElementById("bench-split-info").textContent =
    `Holdout year ${metrics.evaluation_holdout_year || "—"} (${metrics.train_samples || 0} train / ${metrics.test_samples || 0} test)`;

  // Populate Tab 4 Data & Model Readiness Overview Ribbon
  const rowsEl = document.getElementById("data-ov-rows");
  if (rowsEl) {
    const yrs = ds.years || [];
    const yrSpan = yrs.length ? `${Math.min(...yrs)}–${Math.max(...yrs)}` : "—";
    rowsEl.textContent = `${Number(ds.total_rows || 0).toLocaleString("en-IN")} rows`;
    document.getElementById("data-ov-sub").textContent =
      `${(ds.localities || []).length} micro-markets · ${yrSpan} · ${bench.is_synthetic_training_data ? "Synthetic + Real Geo" : "Real Uploaded CSV"}`;
    document.getElementById("data-ov-r2").textContent =
      `R² ${metrics.r2_score ?? "—"} · MAPE ${metrics.mape_pct ?? "—"}%`;
    document.getElementById("data-ov-acc-sub").textContent =
      `${bench.active_model_name || "Active Model"} · MAE ₹${Math.round(Number(metrics.mae_psf_inr || 0)).toLocaleString("en-IN")}/sf`;

    const m3Net = bench.model3_network_summary || {};
    if (m3Net.total_nodes) {
      document.getElementById("data-ov-m3-nodes").textContent =
        `${m3Net.total_nodes} hubs · ${m3Net.total_edges} edges`;
      const modeSummary = Object.entries(m3Net.mode_edge_counts || {})
        .map(([m, c]) => `${m}:${c}`)
        .join(" · ");
      document.getElementById("data-ov-m3-sub").textContent =
        `${m3Net.binary_available ? "C++17 Native" : "Python Fallback"}${modeSummary ? ` · ${modeSummary}` : ""}`;
    }

    const m1 = bench.model1_status || {};
    if (m1.status) {
      document.getElementById("data-ov-m1-status").textContent = "Frozen";
      document.getElementById("data-ov-m1-sub").textContent =
        `${Number(m1.annotated_samples_target || 1340).toLocaleString("en-IN")} reference coords preserved on disk`;
    }
  }

  const tbody = document.querySelector("#benchmark-table tbody");
  tbody.innerHTML = "";
  (bench.model_comparison || []).forEach((row) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${escapeHtml(row.model_name)}</strong></td>
      <td>${escapeHtml(row.r2_score)}</td>
      <td>${escapeHtml(row.mape_pct)}%</td>
      <td>₹${Math.round(Number(row.mae_inr)).toLocaleString("en-IN")}</td>
      <td>₹${Math.round(Number(row.mae_psf_inr)).toLocaleString("en-IN")}</td>
      <td>${row.is_active ? '<span class="badge badge-success">Active</span>' : '<span class="subtle">Benchmarked</span>'}</td>
    `;
    tbody.appendChild(tr);
  });

  const impContainer = document.getElementById("global-importances");
  impContainer.innerHTML = "";
  const imps = (bench.feature_importances || []).slice(0, 8);
  const maxImp = Math.max(...imps.map((i) => Number(i.importance_pct) || 0), 1);
  imps.forEach((item) => {
    const row = document.createElement("div");
    row.className = "driver-row";
    const impPct = Math.max(0, Math.min(100, (Number(item.importance_pct) / maxImp) * 100));
    row.innerHTML = `
      <span>${escapeHtml(item.label)}</span>
      <div class="driver-bar-track">
        <div class="driver-bar-fill neutral" style="width:${impPct.toFixed(1)}%"></div>
      </div>
      <span class="driver-val">${escapeHtml(item.importance_pct)}%</span>
    `;
    impContainer.appendChild(row);
  });

  renderYearlyTrendsTable(bench.yearly_trends || []);
}

function renderYearlyTrendsTable(trends) {
  const table = document.getElementById("yearly-trends-table");
  if (!table) return;
  const thead = table.querySelector("thead");
  const tbody = table.querySelector("tbody");
  if (!trends.length) {
    thead.innerHTML = "";
    tbody.innerHTML = '<tr><td class="subtle">No yearly trend records available.</td></tr>';
    return;
  }

  const years = [...new Set(trends.map((r) => Number(r.year_observed)))].sort((a, b) => a - b);
  const byLoc = {};
  trends.forEach((r) => {
    if (!byLoc[r.locality_name]) byLoc[r.locality_name] = {};
    byLoc[r.locality_name][Number(r.year_observed)] = Number(r.price_per_sqft);
  });

  thead.innerHTML = `
    <tr>
      <th>Micro-Market</th>
      ${years.map((y) => `<th>${escapeHtml(y)}</th>`).join("")}
      <th>Span Growth</th>
    </tr>
  `;

  tbody.innerHTML = "";
  Object.keys(byLoc)
    .sort()
    .forEach((loc) => {
      const vals = byLoc[loc];
      const firstYr = years.find((y) => vals[y] !== undefined);
      const lastYr = [...years].reverse().find((y) => vals[y] !== undefined);
      let growthStr = "—";
      if (firstYr !== undefined && lastYr !== undefined && firstYr !== lastYr && vals[firstYr] > 0) {
        const pct = ((vals[lastYr] - vals[firstYr]) / vals[firstYr]) * 100;
        growthStr = `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
      }
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${escapeHtml(loc)}</strong></td>
        ${years
          .map((y) =>
            vals[y] !== undefined
              ? `<td>₹${Math.round(vals[y]).toLocaleString("en-IN")}</td>`
              : `<td class="subtle">—</td>`
          )
          .join("")}
        <td style="color:var(--emerald); font-weight:700;">${escapeHtml(growthStr)}</td>
      `;
      tbody.appendChild(tr);
    });
}

async function loadLocalities() {
  const res = await apiFetch("/api/v1/localities");
  const data = await parseJsonOrThrow(res);
  localitiesData = data.localities || [];

  const select = document.getElementById("locality_name");
  select.innerHTML = "";
  const quickLocs = document.getElementById("quick-locs");
  quickLocs.innerHTML = "";

  localitiesData.forEach((loc) => {
    const opt = document.createElement("option");
    opt.value = loc.locality_name;
    opt.textContent = `${loc.locality_name} (${loc.zone})`;
    if (loc.locality_name === "Baner") opt.selected = true;
    select.appendChild(opt);

    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = `loc-chip${loc.locality_name === "Baner" ? " active" : ""}`;
    chip.textContent = loc.locality_name;
    chip.dataset.locality = loc.locality_name;
    chip.addEventListener("click", () => {
      document.getElementById("use-custom-coords").checked = false;
      document.getElementById("coord-fields").style.display = "none";
      select.value = loc.locality_name;
      syncQuickChips(loc.locality_name);
      runPrediction();
    });
    quickLocs.appendChild(chip);
  });

  const sumBody = document.querySelector("#localities-summary-table tbody");
  sumBody.innerHTML = "";
  localitiesData.forEach((loc) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${escapeHtml(loc.locality_name)}</strong></td>
      <td>${escapeHtml(loc.zone)}</td>
      <td>${loc.latest_avg_psf_inr ? "₹" + Number(loc.latest_avg_psf_inr).toLocaleString("en-IN") : "—"}</td>
      <td>${escapeHtml(loc.infrastructure_score)}/100</td>
      <td>${escapeHtml(loc.transit_accessibility_score)}/100</td>
    `;
    sumBody.appendChild(tr);
  });

  initMap(data);
}

function syncQuickChips(activeName) {
  document.querySelectorAll(".loc-chip").forEach((c) => {
    c.classList.toggle("active", c.dataset.locality === activeName);
  });
}

function initMap(locPayload) {
  if (typeof L === "undefined" || mapInstance) return;
  mapInstance = L.map("pune-map").setView([18.555, 73.84], 11);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
  }).addTo(mapInstance);

  (locPayload.localities || []).forEach((loc) => {
    const marker = L.circleMarker([loc.latitude, loc.longitude], {
      radius: 7,
      color: "#2563eb",
      fillColor: "#3b82f6",
      fillOpacity: 0.85,
    }).addTo(mapInstance);
    marker.bindTooltip(`${escapeHtml(loc.locality_name)} · Transit ${escapeHtml(loc.transit_accessibility_score)}/100`);
    marker.on("click", () => {
      document.getElementById("use-custom-coords").checked = false;
      document.getElementById("coord-fields").style.display = "none";
      document.getElementById("locality_name").value = loc.locality_name;
      syncQuickChips(loc.locality_name);
      runPrediction();
    });
  });

  Object.entries(locPayload.metro_stations || {}).forEach(([name, coords]) => {
    L.circleMarker([coords.lat, coords.lon], {
      radius: 5,
      color: "#7c3aed",
      fillColor: "#8b5cf6",
      fillOpacity: 0.9,
    }).addTo(mapInstance).bindTooltip(`Metro: ${escapeHtml(name)}`);
  });

  Object.entries(locPayload.it_hubs || {}).forEach(([name, coords]) => {
    L.circleMarker([coords.lat, coords.lon], {
      radius: 5,
      color: "#059669",
      fillColor: "#10b981",
      fillOpacity: 0.9,
    }).addTo(mapInstance).bindTooltip(`IT Hub: ${escapeHtml(name)}`);
  });

  Object.entries(locPayload.ring_road_nodes || {}).forEach(([name, coords]) => {
    L.circleMarker([coords.lat, coords.lon], {
      radius: 4.5,
      color: "#d97706",
      fillColor: "#f59e0b",
      fillOpacity: 0.9,
    }).addTo(mapInstance).bindTooltip(`Ring Road: ${escapeHtml(name)}`);
  });

  mapInstance.on("click", (e) => {
    document.getElementById("use-custom-coords").checked = true;
    document.getElementById("coord-fields").style.display = "grid";
    document.getElementById("latitude").value = e.latlng.lat.toFixed(4);
    document.getElementById("longitude").value = e.latlng.lng.toFixed(4);
    placeSelectedPin(e.latlng.lat, e.latlng.lng);
    runPrediction();
  });
}

function placeSelectedPin(lat, lon) {
  if (!mapInstance || typeof L === "undefined") return;
  if (selectedPin) mapInstance.removeLayer(selectedPin);
  selectedPin = L.circleMarker([lat, lon], {
    radius: 8,
    color: "#dc2626",
    fillColor: "#ef4444",
    fillOpacity: 0.95,
  }).addTo(mapInstance);
}

function renderTrajectoryChart(baseProj, metroProj = null) {
  const svg = document.getElementById("trajectory-svg");
  const tooltip = document.getElementById("trajectory-tooltip");
  if (!baseProj || baseProj.length === 0) return;

  const W = 760, H = 265;
  const pad = { top: 24, right: 26, bottom: 36, left: 72 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  const allVals = baseProj.flatMap((p) => [p.lower_bound_inr, p.upper_bound_inr, p.estimated_valuation_inr]);
  if (metroProj) {
    metroProj.forEach((p) => allVals.push(p.estimated_valuation_inr, p.upper_bound_inr));
  }
  const minY = Math.max(0, Math.min(...allVals) * 0.88);
  const maxY = Math.max(...allVals) * 1.06;
  const spanY = Math.max(maxY - minY, 1);

  const xPos = (idx) => pad.left + (idx / Math.max(baseProj.length - 1, 1)) * plotW;
  const yPos = (val) => pad.top + plotH - ((val - minY) / spanY) * plotH;

  let html = `
    <defs>
      <linearGradient id="fanGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#3b82f6" stop-opacity="0.22"></stop>
        <stop offset="100%" stop-color="#10b981" stop-opacity="0.06"></stop>
      </linearGradient>
    </defs>
  `;

  // Horizontal grid lines
  for (let i = 0; i <= 4; i++) {
    const val = minY + (spanY * i) / 4;
    const y = yPos(val);
    html += `<line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="#e2e8f0" stroke-dasharray="3,3" />`;
    html += `<text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" fill="#64748b" font-size="11" font-family="JetBrains Mono, monospace">${formatCompactINR(val)}</text>`;
  }

  // 95% Confidence Fan polygon
  const upperPts = baseProj.map((p, i) => `${xPos(i)},${yPos(p.upper_bound_inr)}`);
  const lowerPts = [...baseProj].reverse().map((p, i) => `${xPos(baseProj.length - 1 - i)},${yPos(p.lower_bound_inr)}`);
  html += `<polygon points="${[...upperPts, ...lowerPts].join(" ")}" fill="url(#fanGrad)" />`;

  // Optional Metro overlay line
  if (metroProj && metroProj.length === baseProj.length) {
    const metroLine = metroProj.map((p, i) => `${xPos(i)},${yPos(p.estimated_valuation_inr)}`).join(" ");
    html += `<polyline points="${metroLine}" fill="none" stroke="#10b981" stroke-width="2.5" stroke-dasharray="6,4" />`;
    metroProj.forEach((p, i) => {
      html += `<circle cx="${xPos(i)}" cy="${yPos(p.estimated_valuation_inr)}" r="4" fill="#10b981" stroke="#fff" stroke-width="1.5" />`;
    });
  }

  // Baseline trajectory line
  const baseLine = baseProj.map((p, i) => `${xPos(i)},${yPos(p.estimated_valuation_inr)}`).join(" ");
  html += `<polyline points="${baseLine}" fill="none" stroke="#2563eb" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" />`;

  // Year labels and interactive points
  baseProj.forEach((p, i) => {
    const cx = xPos(i), cy = yPos(p.estimated_valuation_inr);
    html += `<text x="${cx}" y="${H - 10}" text-anchor="middle" fill="#475569" font-size="11.5" font-weight="600">${p.year}${p.offset_years === 0 ? " (Base)" : ` (+${p.offset_years}y)`}</text>`;
    html += `<circle class="traj-pt" data-idx="${i}" cx="${cx}" cy="${cy}" r="5.5" fill="${i === baseProj.length - 1 ? "#059669" : "#2563eb"}" stroke="#fff" stroke-width="2" style="cursor:pointer;" />`;
  });

  svg.innerHTML = html;

  svg.querySelectorAll(".traj-pt").forEach((pt) => {
    pt.addEventListener("mouseenter", (e) => {
      const idx = Number(pt.dataset.idx);
      const p = baseProj[idx];
      const m = metroProj ? metroProj[idx] : null;
      tooltip.style.display = "block";
      tooltip.innerHTML = `
        <strong>${p.year} (${p.offset_years === 0 ? "Base Year" : `+${p.offset_years} Yr`})</strong><br/>
        Projected: <strong>${formatCompactINR(p.estimated_valuation_inr)}</strong><br/>
        Rate: ₹${Math.round(p.price_per_sqft_inr).toLocaleString("en-IN")}/sq.ft.<br/>
        95% Band: ${formatCompactINR(p.lower_bound_inr)} – ${formatCompactINR(p.upper_bound_inr)}
        ${m ? `<br/><span style="color:#6ee7b7">With Metro (0.4km): ${formatCompactINR(m.estimated_valuation_inr)}</span>` : ""}
      `;
      const rect = svg.getBoundingClientRect();
      const leftPct = (Number(pt.getAttribute("cx")) / W) * rect.width;
      const topPct = (Number(pt.getAttribute("cy")) / H) * rect.height;
      tooltip.style.left = `${Math.min(rect.width - 185, Math.max(10, leftPct - 70))}px`;
      tooltip.style.top = `${Math.max(8, topPct - 86)}px`;
    });
    pt.addEventListener("mouseleave", () => {
      tooltip.style.display = "none";
    });
  });

  // Render year strip cards
  const strip = document.getElementById("year-strip");
  strip.innerHTML = "";
  baseProj.forEach((p, idx) => {
    const cell = document.createElement("div");
    cell.className = `year-cell${idx === baseProj.length - 1 ? " target" : ""}`;
    cell.innerHTML = `
      <span class="yr-lbl">${p.year} ${p.offset_years === 0 ? "(Base)" : `(+${p.offset_years}Y)`}</span>
      <span class="yr-val">${formatCompactINR(p.estimated_valuation_inr)}</span>
      <span class="yr-psf">₹${Math.round(p.price_per_sqft_inr).toLocaleString("en-IN")}/sf</span>
    `;
    strip.appendChild(cell);
  });
}

async function runPrediction() {
  const payload = getPropertyPayload();
  const res = await apiFetch("/api/v1/predict", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.details || data.error || "Prediction failed");
    return;
  }

  lastPrediction = data;
  syncQuickChips(data.locality_name);

  const projs = data.future_projections || [];
  const target = projs[projs.length - 1] || {
    year: data.valuation_year + 1,
    offset_years: 1,
    estimated_valuation_inr: data.future_valuation_1yr_inr,
    price_per_sqft_inr: data.price_per_sqft_inr * (1 + data.expected_annual_appreciation_pct / 100),
    cumulative_gain_inr: data.future_valuation_1yr_inr - data.estimated_valuation_inr,
    cumulative_gain_pct: data.expected_annual_appreciation_pct,
  };

  document.getElementById("kpi-future-label").textContent =
    `PROJECTED VALUE (+${target.offset_years} YR · ${target.year})`;
  document.getElementById("res-future-horizon").textContent = formatCompactINR(target.estimated_valuation_inr);
  document.getElementById("res-future-psf").textContent =
    `₹${Math.round(target.price_per_sqft_inr).toLocaleString("en-IN")} / sq.ft. · ${data.locality_name}`;

  document.getElementById("kpi-base-label").textContent =
    `BASE VALUATION (${data.valuation_year})`;
  document.getElementById("res-price").textContent = formatCompactINR(data.estimated_valuation_inr);
  const pi = data.prediction_interval_95 || {};
  document.getElementById("res-psf").textContent =
    `₹${Math.round(data.price_per_sqft_inr).toLocaleString("en-IN")}/sf · 95% PI: ${formatCompactINR(pi.lower_bound_inr)}–${formatCompactINR(pi.upper_bound_inr)}`;

  document.getElementById("res-gain-val").textContent = formatSignedINR(target.cumulative_gain_inr);
  document.getElementById("res-appreciation").textContent =
    `+${target.cumulative_gain_pct}% total · ${data.expected_annual_appreciation_pct}% CAGR`;

  const acc = data.accessibility_context || {};
  document.getElementById("res-transit-score").textContent = `${acc.transit_accessibility_score} / 100`;
  document.getElementById("res-infra-sub").textContent =
    `Infra ${data.infrastructure_score}/100 · ${data.zone}`;

  // Statutory, Govt Policy & Civic Utility Context Strip
  const rrPsf = Math.round(Number(data.ready_reckoner_psf_inr || 0));
  document.getElementById("res-rr-psf").textContent =
    rrPsf ? `₹${rrPsf.toLocaleString("en-IN")}/sf (${formatCompactINR(data.ready_reckoner_valuation_inr)})` : "—";
  const premPct = Number(data.govt_market_premium_pct || 0);
  document.getElementById("res-rr-premium").textContent =
    `${premPct >= 0 ? "+" : ""}${premPct}% above Govt RR Circle Rate`;

  document.getElementById("res-ring-road").textContent =
    `${data.distance_to_ring_road_km ?? "—"} km · ${data.nearest_ring_road_node || "Ring Node"}`;
  const todEl = document.getElementById("res-tod-badge");
  if (data.tod_metro_zone) {
    todEl.textContent = "TOD <= 500m FSI Zone";
    todEl.className = "badge badge-success";
  } else {
    todEl.textContent = `Standard FSI (${data.distance_to_metro_km} km Metro)`;
    todEl.className = "badge badge-neutral";
  }

  document.getElementById("res-govt-scheme").textContent = formatPolicyCode(data.govt_scheme_benefit);
  const reraEl = document.getElementById("res-rera-badge");
  if (data.rera_registered) {
    reraEl.textContent = "MahaRERA Compliant";
    reraEl.className = "badge badge-info";
  } else {
    reraEl.textContent = "Unregistered (Legal Risk)";
    reraEl.className = "badge badge-danger";
  }

  document.getElementById("res-water-amenities").textContent =
    `${formatPolicyCode(data.water_supply_type)} · ${formatPolicyCode(data.amenities_tier)}`;
  document.getElementById("res-rbi-repo").textContent = `RBI Repo Rate: ${data.rbi_repo_rate_pct}%`;

  document.getElementById("res-transport-badge").textContent = acc.integration_transport || "model3";
  document.getElementById("res-nearest-station").textContent = acc.nearest_station || "—";
  document.getElementById("res-first-mile").textContent = `${acc.first_mile_distance_km} km`;
  document.getElementById("res-mean-travel").textContent = `${acc.mean_hub_travel_time_mins} min`;
  document.getElementById("res-metro-it-dist").textContent = `${data.distance_to_metro_km} / ${data.distance_to_it_hub_km} km`;
  document.getElementById("res-isochrone").textContent = acc.isochrone_tier || "—";

  const hubGrid = document.getElementById("hub-times-grid");
  hubGrid.innerHTML = "";
  Object.entries(acc.hub_travel_times_mins || {}).forEach(([hub, mins]) => {
    const chip = document.createElement("div");
    chip.className = "hub-chip";
    chip.innerHTML = `<span>${escapeHtml(hub)}</span><strong>${escapeHtml(mins)} min</strong>`;
    hubGrid.appendChild(chip);
  });

  const expl = data.feature_contributions || {};
  document.getElementById("res-explain-method").textContent = expl.method || "attribution";
  const driversEl = document.getElementById("shap-drivers");
  driversEl.innerHTML = "";
  const drivers = (expl.top_drivers || []).slice(0, 8);
  const maxAbs = Math.max(...drivers.map((d) => Math.abs(d.impact_inr)), 1);
  drivers.forEach((d) => {
    const cls = d.impact_inr >= 0 ? "pos" : "neg";
    const widthPct = Math.max(4, (Math.abs(d.impact_inr) / maxAbs) * 100);
    const row = document.createElement("div");
    row.className = "driver-row";
    row.innerHTML = `
      <span>${escapeHtml(d.label)}</span>
      <div class="driver-bar-track">
        <div class="driver-bar-fill ${cls}" style="width:${widthPct}%"></div>
      </div>
      <span class="driver-val ${cls}">${escapeHtml(formatSignedINR(d.impact_inr))}</span>
    `;
    driversEl.appendChild(row);
  });

  lastMetroComparison = null;
  if (document.getElementById("toggle-metro-overlay").checked) {
    await fetchAndOverlayMetro(payload);
  } else {
    renderTrajectoryChart(projs, null);
  }

  placeSelectedPin(data.latitude, data.longitude);
  await runScenarios();
}

async function fetchAndOverlayMetro(basePayload) {
  const scRes = await apiFetch("/api/v1/compare-scenarios", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      base_property: basePayload,
      scenarios: [{ scenario_name: "New Metro", modifications: { distance_to_metro_km: 0.4 } }],
    }),
  });
  const scData = await scRes.json();
  if (scRes.ok && scData.scenarios && scData.scenarios[0]) {
    lastMetroComparison = scData.scenarios[0].future_projections;
    renderTrajectoryChart(lastPrediction.future_projections, lastMetroComparison);
  }
}

async function loadHotspots() {
  const ptype = document.getElementById("hotspot-type").value;
  const areaMap = { Apartment: 1100, Villa: 2200, "Row House": 1600 };
  const horizon = Number(document.getElementById("hotspot-horizon").value);
  const res = await apiFetch(
    `/api/v1/hotspots?property_type=${encodeURIComponent(ptype)}&area_sqft=${areaMap[ptype]}&horizon_years=${horizon}`
  );
  const data = await res.json();
  const rows = data.hotspots || [];

  const podium = document.getElementById("hotspot-podium");
  podium.innerHTML = "";
  rows.slice(0, 3).forEach((r, idx) => {
    const card = document.createElement("div");
    card.className = "podium-card";
    card.innerHTML = `
      <span class="podium-rank">#${idx + 1} Growth Corridor · ${escapeHtml(r.zone)}</span>
      <div class="podium-title">${escapeHtml(r.locality_name)}</div>
      <div class="podium-gain">+${escapeHtml(r.cumulative_gain_pct)}% (${escapeHtml(formatSignedINR(r.cumulative_gain_inr))})</div>
      <div class="subtle">Base ${escapeHtml(formatCompactINR(r.current_valuation_inr))} → <strong>${escapeHtml(formatCompactINR(r.future_valuation_inr))}</strong> by ${escapeHtml(r.target_year)}</div>
      <div class="subtle" style="margin-top:4px;">Infra ${escapeHtml(r.infrastructure_score)}/100 · M3 Transit ${escapeHtml(r.transit_accessibility_score)}/100 · RR ₹${Math.round(Number(r.ready_reckoner_psf_inr || 0)).toLocaleString("en-IN")}</div>
    `;
    card.addEventListener("click", () => jumpToLocality(r.locality_name, ptype, areaMap[ptype], horizon));
    podium.appendChild(card);
  });

  const tbody = document.querySelector("#hotspots-table tbody");
  tbody.innerHTML = "";
  rows.forEach((r, idx) => {
    const tr = document.createElement("tr");
    tr.className = "clickable-row";
    tr.innerHTML = `
      <td><strong>#${idx + 1}</strong></td>
      <td><strong>${escapeHtml(r.locality_name)}</strong></td>
      <td>${escapeHtml(r.zone)}</td>
      <td>${escapeHtml(formatCompactINR(r.current_valuation_inr))}</td>
      <td>₹${Math.round(Number(r.current_psf_inr)).toLocaleString("en-IN")}</td>
      <td><strong>${escapeHtml(formatCompactINR(r.future_valuation_inr))}</strong></td>
      <td><strong>₹${Math.round(Number(r.future_psf_inr)).toLocaleString("en-IN")}</strong></td>
      <td style="color:var(--emerald); font-weight:700;">${escapeHtml(formatSignedINR(r.cumulative_gain_inr))} (+${escapeHtml(r.cumulative_gain_pct)}%)</td>
      <td>${escapeHtml(r.expected_annual_appreciation_pct)}%</td>
      <td>${escapeHtml(r.infrastructure_score)} / ${escapeHtml(r.transit_accessibility_score)}</td>
      <td><span class="subtle">${escapeHtml(formatPolicyCode(r.govt_scheme_benefit))} · RR ₹${Math.round(Number(r.ready_reckoner_psf_inr || 0)).toLocaleString("en-IN")}</span></td>
    `;
    tr.addEventListener("click", () => jumpToLocality(r.locality_name, ptype, areaMap[ptype], horizon));
    tbody.appendChild(tr);
  });
}

function jumpToLocality(locName, ptype, area, horizon) {
  document.getElementById("use-custom-coords").checked = false;
  document.getElementById("coord-fields").style.display = "none";
  document.getElementById("locality_name").value = locName;
  document.getElementById("property_type").value = ptype;
  document.getElementById("area_sqft").value = area;
  selectedHorizon = horizon;
  document.querySelectorAll(".horizon-btn").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.horizon) === horizon);
  });
  document.querySelector('.tab-btn[data-tab="predict"]').click();
  runPrediction();
}

async function runScenarios() {
  const baseProp = getPropertyPayload();
  const customMetro = Number(document.getElementById("sc-metro-km").value);
  const customArea = Number(document.getElementById("sc-area-sqft").value);
  const customComm = Number(document.getElementById("sc-comm-density").value);
  const customPolicyEl = document.getElementById("sc-policy-preset");
  const customPolicy = customPolicyEl ? customPolicyEl.value : "Smart_City_Zone";

  const curWater = (baseProp.water_supply_type || (lastPrediction && lastPrediction.water_supply_type) || "PMC_PCMC_Piped");
  const nextWater = curWater === "Tanker_Dependent" ? "PMC_PCMC_Piped" : "Tanker_Dependent";
  const curAmen = baseProp.amenities_tier || "Standard";
  const nextAmen = curAmen === "Premium_Gated" ? "Basic" : "Premium_Gated";
  const nextRera = baseProp.rera_registered === 0 ? 1 : 0;

  const scenarios = [
    {
      scenario_name: `New Metro Station (${customMetro} km)`,
      modifications: { distance_to_metro_km: customMetro },
    },
    {
      scenario_name: `Policy Shift: ${formatPolicyCode(customPolicy)}`,
      modifications: { govt_scheme_benefit: customPolicy },
    },
    {
      scenario_name: nextRera ? "Register Under MahaRERA" : "Non-RERA Legal Risk",
      modifications: { rera_registered: nextRera },
    },
    {
      scenario_name: `Water Source: ${formatPolicyCode(nextWater)}`,
      modifications: { water_supply_type: nextWater },
    },
    {
      scenario_name: `Amenities: ${formatPolicyCode(nextAmen)}`,
      modifications: { amenities_tier: nextAmen },
    },
    {
      scenario_name: "Complete Interior Renovation (Age = 0)",
      modifications: { property_age_years: 0 },
    },
    {
      scenario_name: `Floorplan Expansion (${customArea} sq.ft.)`,
      modifications: { area_sqft: customArea, bedrooms: Math.min(12, Math.max(1, Math.round(customArea / 500))) },
    },
    {
      scenario_name: `Commercial Corridor Boom (Density ${customComm})`,
      modifications: { commercial_density: customComm },
    },
  ];

  const res = await apiFetch("/api/v1/compare-scenarios", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ base_property: baseProp, scenarios }),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.details || data.error || "Scenario simulation failed");
    return;
  }

  const base = data.baseline_property;
  document.getElementById("scenarios-baseline").innerHTML =
    `<strong>Baseline (${escapeHtml(base.locality_name)} · ${escapeHtml(base.property_type)} · ${escapeHtml(base.area_sqft)} sq.ft.):</strong> ` +
    `Base <strong>${escapeHtml(formatCompactINR(base.baseline_valuation_inr))}</strong> → ` +
    `Future (+${selectedHorizon}y) <strong>${escapeHtml(formatCompactINR(base.baseline_future_5yr_inr))}</strong>`;

  const grid = document.getElementById("scenarios-grid");
  grid.innerHTML = "";
  (data.scenarios || []).forEach((sc) => {
    const cls = sc.delta_inr >= 0 ? "pos" : "neg";
    const card = document.createElement("div");
    card.className = "scenario-card";
    card.innerHTML = `
      <span class="eyebrow">${escapeHtml(sc.primary_driver)}</span>
      <h3>${escapeHtml(sc.scenario_name)}</h3>
      <div class="scenario-delta ${cls}">${escapeHtml(formatSignedINR(sc.delta_inr))} (${sc.delta_pct >= 0 ? "+" : ""}${escapeHtml(sc.delta_pct)}%)</div>
      <div class="subtle">Immediate Value: <strong>${escapeHtml(formatCompactINR(sc.scenario_valuation_inr))}</strong> (₹${Math.round(Number(sc.scenario_price_per_sqft_inr)).toLocaleString("en-IN")}/sf)</div>
      <div class="scenario-future-pill">
        Future (+${selectedHorizon}y): <strong>${escapeHtml(formatCompactINR(sc.scenario_future_5yr_inr))}</strong>
        (${escapeHtml(formatSignedINR(sc.future_5yr_delta_inr))} vs base future) · CAGR ${escapeHtml(sc.expected_annual_appreciation_pct)}%
      </div>
    `;
    grid.appendChild(card);
  });
}

function setupEventListeners() {
  document.querySelectorAll(".horizon-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedHorizon = Number(btn.dataset.horizon);
      document.querySelectorAll(".horizon-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      runPrediction();
    });
  });

  document.getElementById("toggle-metro-overlay").addEventListener("change", async (e) => {
    if (!lastPrediction) return;
    if (e.target.checked) {
      await fetchAndOverlayMetro(getPropertyPayload());
    } else {
      renderTrajectoryChart(lastPrediction.future_projections, null);
    }
  });

  document.getElementById("use-custom-coords").addEventListener("change", (e) => {
    document.getElementById("coord-fields").style.display = e.target.checked ? "grid" : "none";
  });

  document.getElementById("locality_name").addEventListener("change", () => {
    syncQuickChips(document.getElementById("locality_name").value);
    runPrediction();
  });

  ["property_type", "govt_scheme_benefit", "rera_registered", "water_supply_type", "amenities_tier"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("change", runPrediction);
  });

  document.getElementById("predict-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await runPrediction();
  });

  document.getElementById("hotspot-type").addEventListener("change", loadHotspots);
  document.getElementById("hotspot-horizon").addEventListener("change", loadHotspots);

  document.getElementById("sc-metro-km").addEventListener("input", (e) => {
    document.getElementById("sc-metro-val").textContent = `${e.target.value} km`;
  });
  document.getElementById("sc-area-sqft").addEventListener("input", (e) => {
    document.getElementById("sc-area-val").textContent = `${Number(e.target.value).toLocaleString("en-IN")} sq.ft.`;
  });
  document.getElementById("sc-comm-density").addEventListener("input", (e) => {
    document.getElementById("sc-comm-val").textContent = `${e.target.value} POIs`;
  });
  const policyPresetEl = document.getElementById("sc-policy-preset");
  if (policyPresetEl) {
    policyPresetEl.addEventListener("change", runScenarios);
  }
  document.getElementById("run-scenarios-btn").addEventListener("click", runScenarios);

  document.getElementById("retrain-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById("csv-file-input");
    const statusEl = document.getElementById("retrain-status");
    if (!fileInput.files.length) {
      statusEl.textContent = "Select a .csv file first.";
      return;
    }
    statusEl.textContent = "Validating, enriching with Model 3 transit scores, and retraining...";
    const fd = new FormData();
    fd.append("file", fileInput.files[0]);
    const res = await apiFetch("/api/v1/retrain", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) {
      statusEl.textContent = `Error: ${data.details || data.error}`;
      return;
    }
    statusEl.textContent = `Retrained on real CSV! Active model: ${data.active_model_name} (R² ${data.evaluation_metrics.r2_score})`;
    await loadHealthAndBenchmarks();
    await loadLocalities();
    await runPrediction();
  });

  document.getElementById("reset-default-btn").addEventListener("click", async () => {
    const statusEl = document.getElementById("retrain-status");
    statusEl.textContent = "Resetting to built-in Pune dataset...";
    const res = await apiFetch("/api/v1/retrain", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reset_default: true }),
    });
    const data = await res.json();
    if (res.ok) {
      statusEl.textContent = `Restored built-in dataset. Active R²: ${data.evaluation_metrics.r2_score}`;
      await loadHealthAndBenchmarks();
      await loadLocalities();
      await runPrediction();
    }
  });

  document.getElementById("download-sample-csv").addEventListener("click", () => {
    const sample = [
      "locality_name,year,property_type,area_sqft,bedrooms,property_age_years,price,price_per_sqft",
      "Baner,2023,Apartment,1100,2,3,11550000,10500",
      "Baner,2024,Apartment,1150,2,2,12880000,11200",
      "Hinjawadi,2023,Apartment,980,2,4,7644000,7800",
      "Hinjawadi,2024,Villa,2200,4,1,24640000,11200",
      "Kharadi,2023,Row House,1600,3,5,15680000,9800",
      "Kharadi,2024,Apartment,1250,3,2,12125000,9700",
    ].join("\n");
    const blob = new Blob([sample], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "pune_property_template.csv";
    a.click();
    URL.revokeObjectURL(url);
  });

  setupModel3EventListeners();
}

// =============================================================================
// MODEL 3 AUXILIARY ENGINE: MULTIMODAL ROUTE OPTIMIZER & ACCESSIBILITY BRIDGE
// =============================================================================

async function loadModel3Meta() {
  const res = await apiFetch("/api/v1/model3/meta");
  if (!res.ok) return;
  const ct = (res.headers.get("content-type") || "").toLowerCase();
  if (!ct.includes("application/json")) return;
  m3Meta = await res.json();

  const engBadge = document.getElementById("m3-engine-badge");
  if (engBadge) {
    engBadge.textContent = m3Meta.binary_available ? "C++17 NATIVE BINARY" : "PYTHON FALLBACK MODE";
    engBadge.className = `badge ${m3Meta.binary_available ? "badge-success" : "badge-warn"}`;
  }

  const weatherBadge = document.getElementById("m3-weather-badge");
  if (weatherBadge && m3Meta.weather) {
    const w = m3Meta.weather;
    weatherBadge.textContent = w.raining
      ? `Pune: ${w.temp}°C · Rain Penalty Active`
      : `Pune: ${w.temp}°C · ${w.description}`;
    weatherBadge.className = `badge ${w.raining ? "badge-warn" : "badge-info"}`;
  }

  populateModel3Selectors();
  renderModel3HubsDirectory("");
}

function populateModel3Selectors() {
  if (!m3Meta) return;
  const hubs = m3Meta.locations || [];
  const srcEl = document.getElementById("m3-source");
  const destEl = document.getElementById("m3-destination");
  const accEl = document.getElementById("m3-acc-target");
  const doorstepOpt = document.getElementById("m3-doorstep-option");

  if (srcEl) {
    srcEl.innerHTML = "";
    if (doorstepOpt) srcEl.appendChild(doorstepOpt);
    hubs.forEach((loc) => {
      const opt = document.createElement("option");
      opt.value = loc;
      opt.textContent = loc;
      if (loc === "Baner") opt.selected = true;
      srcEl.appendChild(opt);
    });
  }

  if (destEl) {
    destEl.innerHTML = "";
    hubs.forEach((loc) => {
      const opt = document.createElement("option");
      opt.value = loc;
      opt.textContent = loc;
      if (loc === "Pune Railway Station") opt.selected = true;
      destEl.appendChild(opt);
    });
  }

  if (accEl) {
    accEl.innerHTML = "";
    if (localitiesData.length) {
      const mmGroup = document.createElement("optgroup");
      mmGroup.label = "Model 2 Micro-Markets";
      localitiesData.forEach((l) => {
        const opt = document.createElement("option");
        opt.value = l.locality_name;
        opt.textContent = `${l.locality_name} (${l.zone})`;
        if (l.locality_name === "Baner") opt.selected = true;
        mmGroup.appendChild(opt);
      });
      accEl.appendChild(mmGroup);
    }
    const hubGroup = document.createElement("optgroup");
    hubGroup.label = `Model 3 Transit Hubs (${hubs.length})`;
    hubs.forEach((loc) => {
      const opt = document.createElement("option");
      opt.value = loc;
      opt.textContent = loc;
      hubGroup.appendChild(opt);
    });
    accEl.appendChild(hubGroup);
  }
}

function clearModel3Doorstep() {
  m3DoorstepOrigin = null;
  const doorstepOpt = document.getElementById("m3-doorstep-option");
  if (doorstepOpt) doorstepOpt.style.display = "none";
  if (m3DoorstepPreviewLayer && m3MapInstance) {
    m3MapInstance.removeLayer(m3DoorstepPreviewLayer);
    m3DoorstepPreviewLayer = null;
  }
}

function applyModel3Doorstep(lat, lon, nearestData, labelPrefix = "Doorstep") {
  const fm = nearestData.first_mile;
  m3DoorstepOrigin = {
    lat,
    lon,
    stationName: nearestData.nearest_node,
    firstMile: fm,
    label: labelPrefix,
  };
  const distLabel = fm.distance_meters < 1000
    ? `${Math.round(fm.distance_meters)}m`
    : `${fm.distance_km.toFixed(1)}km`;
  const doorstepOpt = document.getElementById("m3-doorstep-option");
  if (doorstepOpt) {
    doorstepOpt.textContent = `${labelPrefix} (${distLabel} ${fm.mode} -> ${fm.station_name})`;
    doorstepOpt.style.display = "block";
  }
  const srcEl = document.getElementById("m3-source");
  if (srcEl) srcEl.value = "__DOORSTEP__";

  if (m3MapInstance) {
    if (m3DoorstepPreviewLayer) m3MapInstance.removeLayer(m3DoorstepPreviewLayer);
    m3DoorstepPreviewLayer = L.polyline([[lat, lon], fm.station_coords], {
      color: fm.mode === "Walk" ? "#059669" : "#d97706",
      dashArray: "5, 8",
      weight: 3.5,
    }).addTo(m3MapInstance);
  }
}

async function ensureModel3Ready() {
  if (!m3Meta) {
    await loadModel3Meta();
  }
  initModel3Map();
  if (m3MapInstance) {
    setTimeout(() => m3MapInstance.invalidateSize(), 120);
  }
  if (!m3HasInitialRun && m3Meta && (m3Meta.locations || []).length > 1) {
    m3HasInitialRun = true;
    await runModel3Route();
    const targetVal = document.getElementById("m3-acc-target")?.value || "Baner";
    await inspectModel3Accessibility({ location: targetVal });
  }
}

function initModel3Map() {
  if (typeof L === "undefined" || m3MapInstance || !m3Meta) return;
  const el = document.getElementById("m3-map");
  if (!el) return;

  m3MapInstance = L.map("m3-map").setView([18.535, 73.845], 12);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
  }).addTo(m3MapInstance);

  const coords = m3Meta.coordinates || {};
  Object.entries(coords).forEach(([name, pt]) => {
    const marker = L.circleMarker(pt, {
      radius: 5.5,
      color: "#1d4ed8",
      fillColor: "#3b82f6",
      fillOpacity: 0.85,
      weight: 1.5,
    }).addTo(m3MapInstance);
    marker.bindTooltip(escapeHtml(name));
    marker.on("click", (e) => {
      L.DomEvent.stopPropagation(e);
      const clickMode = document.getElementById("m3-map-click-mode")?.value || "route";
      if (clickMode === "access") {
        inspectModel3Accessibility({ location: name });
        return;
      }
      if (m3ClickState === 0) {
        clearModel3Doorstep();
        document.getElementById("m3-source").value = name;
        m3ClickState = 1;
        document.getElementById("m3-map-hint").textContent = `Origin set to ${name}. Click map or hub next for Destination.`;
        marker.bindPopup(`<b>Origin:</b> ${escapeHtml(name)}<br><span class="subtle">Click destination hub next</span>`).openPopup();
      } else {
        document.getElementById("m3-destination").value = name;
        m3ClickState = 0;
        document.getElementById("m3-map-hint").textContent = `Click any location on the map to set Doorstep Origin, Destination, and Accessibility Probe`;
        marker.bindPopup(`<b>Destination:</b> ${escapeHtml(name)}`).openPopup();
        runModel3Route();
      }
    });
  });

  m3MapInstance.on("click", async (e) => {
    const { lat, lng } = e.latlng;
    const clickMode = document.getElementById("m3-map-click-mode")?.value || "route";
    if (clickMode === "access") {
      await inspectModel3Accessibility({ lat, lon: lng }, `Pin (${lat.toFixed(4)}, ${lng.toFixed(4)})`);
      return;
    }

    try {
      const res = await apiFetch("/api/v1/model3/nearest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lat, lon: lng }),
      });
      const data = await res.json();
      if (!res.ok) {
        alert(data.details || data.error || "Coordinate outside Pune network");
        return;
      }

      if (m3ClickState === 0) {
        if (data.first_mile.distance_meters > 100) {
          applyModel3Doorstep(lat, lng, data, "Map Doorstep");
        } else {
          clearModel3Doorstep();
          document.getElementById("m3-source").value = data.nearest_node;
        }
        m3ClickState = 1;
        document.getElementById("m3-map-hint").textContent = `Origin snapped to ${data.nearest_node}. Click map or hub next for Destination.`;
        await inspectModel3Accessibility({ lat, lon: lng }, `Doorstep (${lat.toFixed(4)}, ${lng.toFixed(4)})`);
      } else {
        document.getElementById("m3-destination").value = data.nearest_node;
        m3ClickState = 0;
        document.getElementById("m3-map-hint").textContent = `Click any location on the map to set Doorstep Origin, Destination, and Accessibility Probe`;
        await runModel3Route();
      }
    } catch (err) {
      console.error("Model 3 KD-Tree click failed:", err);
    }
  });
}

function clearModel3RouteLayers() {
  stopModel3Simulation();
  if (!m3MapInstance) return;
  if (m3DoorstepPreviewLayer) {
    m3MapInstance.removeLayer(m3DoorstepPreviewLayer);
    m3DoorstepPreviewLayer = null;
  }
  m3RouteLayers.forEach((layer) => m3MapInstance.removeLayer(layer));
  m3RouteLayers = [];
}

function interpolateSegmentPoints(p1, p2, mode, nextStop, stepMeters = 60) {
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(p2[0] - p1[0]);
  const dLon = toRad(p2[1] - p1[1]);
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(p1[0])) * Math.cos(toRad(p2[0])) * Math.sin(dLon / 2) ** 2;
  const distM = 6371000 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  const steps = Math.max(2, Math.ceil(distM / stepMeters));
  const out = [];
  for (let i = 0; i < steps; i++) {
    const t = i / steps;
    out.push({
      coords: [p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1])],
      mode,
      nextStop,
    });
  }
  return out;
}

function renderModel3RouteOnMap(pathSteps, intermediateStops) {
  clearModel3RouteLayers();
  if (!m3MapInstance || !pathSteps || !pathSteps.length) return;

  const boundsPts = [];
  m3SimState.points = [];

  for (let i = 0; i < pathSteps.length - 1; i++) {
    const a = pathSteps[i];
    const b = pathSteps[i + 1];
    if (!a.coords || !b.coords) continue;

    const mode = b.mode || "Bus";
    if (mode === "Walk") {
      const walkLine = L.polyline([a.coords, b.coords], {
        color: "#059669",
        weight: 4.5,
        dashArray: "6, 8",
      }).addTo(m3MapInstance);
      m3RouteLayers.push(walkLine);
    } else if (mode === "Metro") {
      let metroColor = "#7c3aed";
      if (M3_CORRIDOR_2.includes(a.location) && M3_CORRIDOR_2.includes(b.location)) {
        metroColor = "#0891b2";
      }
      const bg = L.polyline([a.coords, b.coords], { color: metroColor, weight: 7, opacity: 0.95 }).addTo(m3MapInstance);
      const fg = L.polyline([a.coords, b.coords], { color: "#ffffff", weight: 2.5, dashArray: "8, 12" }).addTo(m3MapInstance);
      m3RouteLayers.push(bg, fg);
    } else {
      const modeColorMap = { Bus: "#d97706", Auto: "#ea580c", Cab: "#2563eb", Train: "#0e7490" };
      const line = L.polyline([a.coords, b.coords], {
        color: modeColorMap[mode] || "#2563eb",
        weight: 4.5,
        opacity: 0.9,
      }).addTo(m3MapInstance);
      m3RouteLayers.push(line);
    }

    m3SimState.points.push(...interpolateSegmentPoints(a.coords, b.coords, mode, b.location));
  }
  const lastStep = pathSteps[pathSteps.length - 1];
  if (lastStep && lastStep.coords) {
    m3SimState.points.push({
      coords: lastStep.coords,
      mode: lastStep.mode || "Arrival",
      nextStop: lastStep.location,
    });
  }

  pathSteps.forEach((step, idx) => {
    if (!step.coords) return;
    boundsPts.push(step.coords);
    const isStart = idx === 0;
    const isEnd = idx === pathSteps.length - 1;
    const isVia = intermediateStops.includes(step.location);
    if (!isStart && !isEnd && !isVia) return;

    const color = isStart ? "#059669" : isEnd ? "#dc2626" : "#7c3aed";
    const marker = L.circleMarker(step.coords, {
      radius: isStart || isEnd ? 8 : 7,
      color: "#ffffff",
      weight: 2,
      fillColor: color,
      fillOpacity: 1,
    }).addTo(m3MapInstance);
    const roleLabel = isStart ? "Origin" : isEnd ? "Destination" : `Via Stop`;
    marker.bindPopup(`<b>${escapeHtml(roleLabel)}:</b> ${escapeHtml(step.location)}`);
    m3RouteLayers.push(marker);
  });

  if (boundsPts.length > 1) {
    m3MapInstance.fitBounds(L.latLngBounds(boundsPts), { padding: [36, 36] });
  }
}

async function runModel3Route() {
  if (!m3Meta) await loadModel3Meta();
  const srcVal = document.getElementById("m3-source").value;
  const destVal = document.getElementById("m3-destination").value;
  const prefVal = document.getElementById("m3-preference").value;
  const traffic = document.getElementById("m3-traffic-toggle").checked;
  const optimizeTSP = document.getElementById("m3-tsp-toggle").checked;

  const isDoorstep = srcVal === "__DOORSTEP__" && m3DoorstepOrigin !== null;
  const actualSource = isDoorstep ? m3DoorstepOrigin.stationName : srcVal;

  const waypoints = [];
  document.querySelectorAll(".m3-waypoint-select").forEach((sel) => {
    if (sel.value && sel.value !== actualSource && sel.value !== destVal && !waypoints.includes(sel.value)) {
      waypoints.push(sel.value);
    }
  });

  if (actualSource === destVal) {
    alert("Origin hub and destination hub cannot be the same station.");
    return;
  }

  const res = await apiFetch("/api/v1/model3/route", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source: actualSource,
      destination: destVal,
      preference: prefVal,
      traffic,
      waypoints,
      optimizeTSP,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.details || data.error || "Route computation failed");
    return;
  }

  // Prepend doorstep first-mile connector if active
  const steps = [...(data.path || [])];
  let totalTime = Number(data.totalTime || 0);
  let totalCost = Number(data.totalCost || 0);
  let totalCarbon = Number(data.totalCarbon || 0);

  if (isDoorstep && m3DoorstepOrigin) {
    const fm = m3DoorstepOrigin.firstMile;
    totalTime += Number(fm.time_mins || 0);
    totalCost += Number(fm.cost_inr || 0);
    totalCarbon += Number(fm.carbon_units || 0);

    const doorStep = {
      location: `${m3DoorstepOrigin.label}`,
      mode: "START",
      coords: [m3DoorstepOrigin.lat, m3DoorstepOrigin.lon],
    };
    const connectorStep = {
      location: fm.station_name,
      mode: fm.mode,
      coords: fm.station_coords,
    };
    if (steps.length > 0 && steps[0].location === fm.station_name) {
      steps.splice(0, 1, doorStep, connectorStep);
    } else {
      steps.unshift(doorStep, connectorStep);
    }
  }

  // Update Tab 3 KPIs & Telemetry
  document.getElementById("m3-res-time").textContent = `${Math.round(totalTime)} min`;
  document.getElementById("m3-res-time-sub").textContent =
    data.is_simulated_traffic ? "Includes simulated rush-hour penalty" : "Uncongested graph schedule";

  document.getElementById("m3-res-cost").textContent = `₹${Math.round(totalCost).toLocaleString("en-IN")}`;
  const prefLabels = { cost: "Cheapest Fare", time: "Fastest Time", eco: "Eco-Friendly" };
  document.getElementById("m3-res-cost-sub").textContent = `Objective: ${prefLabels[data.preference] || data.preference}`;

  document.getElementById("m3-res-carbon").textContent = `${Number(totalCarbon.toFixed(1))} units`;
  document.getElementById("m3-res-stops-sub").textContent = `${steps.length} itinerary legs`;

  const tel = data.telemetry || {};
  document.getElementById("m3-res-exec").textContent = `${Number(tel.executionTimeMs || 0).toFixed(2)} ms`;
  document.getElementById("m3-res-telemetry-sub").textContent =
    `${tel.nodesExpanded || 0} nodes · KD ${Number(tel.kdTreeTimeUs || 0).toFixed(1)} µs · ${tel.memoryPeakKb || 0} KB`;

  document.getElementById("m3-provenance-label").textContent =
    `Provenance: ${data.data_provenance || "unknown"}${data.is_fallback ? " (Geometric Fallback)" : ""}`;

  // Render context banners
  const bannersWrap = document.getElementById("m3-banners-wrap");
  bannersWrap.innerHTML = "";
  if (isDoorstep && m3DoorstepOrigin) {
    const fm = m3DoorstepOrigin.firstMile;
    const distTxt = fm.distance_meters < 1000 ? `${Math.round(fm.distance_meters)}m` : `${fm.distance_km.toFixed(1)} km`;
    const div = document.createElement("div");
    div.className = "m3-banner m3-banner-info";
    div.innerHTML =
      `<strong>First-Mile Feeder Connected:</strong> ${escapeHtml(m3DoorstepOrigin.label)} is ` +
      `<strong>${escapeHtml(distTxt)}</strong> from <strong>${escapeHtml(fm.station_name)}</strong> ` +
      `(${escapeHtml(fm.mode)}: +${escapeHtml(fm.time_mins)} min, ₹${escapeHtml(fm.cost_inr)}).`;
    bannersWrap.appendChild(div);
  }
  if (data.orderedStops && data.orderedStops.length > 2) {
    const div = document.createElement("div");
    div.className = "m3-banner m3-banner-tsp";
    div.innerHTML =
      `<strong>Held-Karp TSP Optimal Stop Sequence:</strong> ` +
      `${data.orderedStops.map((s) => escapeHtml(s)).join(" → ")}`;
    bannersWrap.appendChild(div);
  }
  if (data.is_simulated_traffic && data.traffic_alert_message) {
    const div = document.createElement("div");
    div.className = "m3-banner m3-banner-warn";
    div.innerHTML = `<strong>Simulated Traffic Active:</strong> ${escapeHtml(data.traffic_alert_message)}`;
    bannersWrap.appendChild(div);
  }
  if (data.weather_context && data.weather_context.raining) {
    const div = document.createElement("div");
    div.className = "m3-banner m3-banner-warn";
    div.innerHTML =
      `<strong>Rain Weather Penalty Applied (${escapeHtml(data.weather_context.temp)}°C):</strong> ` +
      `Open transport modes (Auto/Bus) weighted ×${escapeHtml(data.weather_context.penalty_applied)} in C++ graph search.`;
    bannersWrap.appendChild(div);
  }

  // Render timeline list
  const intermediateStops = (data.orderedStops || []).slice(1, -1);
  const listEl = document.getElementById("m3-path-list");
  listEl.innerHTML = "";
  steps.forEach((step, idx) => {
    const li = document.createElement("li");
    li.className = `m3-path-step mode-${escapeHtml(step.mode)}`;
    const isStart = idx === 0;
    const isVia = intermediateStops.includes(step.location);
    const stepText = isStart
      ? `Start at <strong>${escapeHtml(step.location)}</strong>`
      : isVia
      ? `Via Stop — Arrive via <strong>${escapeHtml(step.mode)}</strong> at <strong>${escapeHtml(step.location)}</strong>`
      : `Take <strong>${escapeHtml(step.mode)}</strong> to <strong>${escapeHtml(step.location)}</strong>`;
    li.innerHTML = `
      <span>${stepText}</span>
      <span class="m3-mode-pill">${escapeHtml(step.mode)}</span>
    `;
    if (step.coords && m3MapInstance) {
      li.addEventListener("mouseenter", () => m3MapInstance.panTo(step.coords, { animate: true }));
    }
    listEl.appendChild(li);
  });

  renderModel3RouteOnMap(steps, intermediateStops);
}

async function inspectModel3Accessibility(targetPayload, customLabel = null) {
  const res = await apiFetch("/api/v1/model3/accessibility", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(targetPayload),
  });
  const acc = await res.json();
  if (!res.ok) {
    alert(acc.details || acc.error || "Accessibility inspection failed");
    return;
  }

  document.getElementById("m3-acc-transport").textContent = acc.integration_transport || "model3";
  document.getElementById("m3-acc-nearest").textContent = acc.nearest_station || "—";
  document.getElementById("m3-acc-firstmile").textContent =
    `${acc.first_mile_distance_km ?? "—"} km (${acc.first_mile_time_mins ?? "—"} min)`;
  document.getElementById("m3-acc-score").textContent = `${acc.accessibility_score ?? "—"} / 100`;
  document.getElementById("m3-acc-times").textContent =
    `${acc.mean_travel_time_mins ?? "—"} / ${acc.min_travel_time_mins ?? "—"} min`;
  document.getElementById("m3-acc-isochrone").textContent =
    `${customLabel || acc.resolved_label || "Selected Location"} · ${acc.isochrone_tier || ""}`;

  const grid = document.getElementById("m3-acc-hubs-grid");
  grid.innerHTML = "";
  const times = acc.hub_travel_times_mins || {};
  const modes = acc.hub_primary_modes || {};
  const costs = acc.hub_costs_inr || {};
  Object.entries(times).forEach(([hub, mins]) => {
    const row = document.createElement("div");
    row.className = "m3-acc-hub-row";
    const modeStr = modes[hub] ? `${modes[hub]}` : "Transit";
    const costStr = costs[hub] !== undefined ? `₹${Math.round(Number(costs[hub]))}` : "";
    row.innerHTML = `
      <span><strong>${escapeHtml(hub)}</strong></span>
      <span class="m3-acc-hub-meta">
        <span class="badge badge-neutral">${escapeHtml(modeStr)}</span>
        ${costStr ? `<span>${escapeHtml(costStr)}</span>` : ""}
        <strong>${escapeHtml(mins)} min</strong>
      </span>
    `;
    grid.appendChild(row);
  });
}

function addModel3Waypoint(defaultStation = null) {
  if (!m3Meta) return;
  const container = document.getElementById("m3-waypoints-container");
  if (!container) return;
  if (container.children.length >= 4) {
    alert("Maximum 4 intermediate stops supported.");
    return;
  }

  const hubs = m3Meta.locations || [];
  const row = document.createElement("div");
  row.className = "m3-waypoint-row";
  const optionsHtml = hubs
    .map((loc) => `<option value="${escapeHtml(loc)}"${loc === defaultStation ? " selected" : ""}>${escapeHtml(loc)}</option>`)
    .join("");

  row.innerHTML = `
    <span class="m3-waypoint-lbl">Via ${container.children.length + 1}:</span>
    <select class="input m3-waypoint-select">${optionsHtml}</select>
    <button type="button" class="btn btn-secondary m3-tiny-btn m3-remove-wp">Remove</button>
  `;
  row.querySelector(".m3-remove-wp").addEventListener("click", () => {
    row.remove();
    container.querySelectorAll(".m3-waypoint-row").forEach((r, idx) => {
      const lbl = r.querySelector(".m3-waypoint-lbl");
      if (lbl) lbl.textContent = `Via ${idx + 1}:`;
    });
  });
  container.appendChild(row);
}

function startModel3Simulation() {
  if (!m3MapInstance || !m3SimState.points.length) {
    alert("Compute a route first to simulate the commute.");
    return;
  }
  stopModel3Simulation();

  m3SimState.active = true;
  m3SimState.idx = 0;
  document.getElementById("m3-sim-start-btn").style.display = "none";
  document.getElementById("m3-sim-stop-btn").style.display = "inline-flex";
  const progEl = document.getElementById("m3-sim-progress");
  progEl.style.display = "block";

  m3SimState.marker = L.circleMarker(m3SimState.points[0].coords, {
    radius: 9,
    color: "#ffffff",
    weight: 3,
    fillColor: "#2563eb",
    fillOpacity: 1,
  }).addTo(m3MapInstance);

  m3SimState.timerId = setInterval(() => {
    if (!m3SimState.active) return;
    if (m3SimState.idx >= m3SimState.points.length) {
      progEl.textContent = "Simulation complete — Arrived at destination hub.";
      clearInterval(m3SimState.timerId);
      m3SimState.timerId = null;
      m3SimState.active = false;
      document.getElementById("m3-sim-start-btn").style.display = "inline-flex";
      document.getElementById("m3-sim-stop-btn").style.display = "none";
      return;
    }
    const pt = m3SimState.points[m3SimState.idx];
    m3SimState.marker.setLatLng(pt.coords);
    const pct = Math.round(((m3SimState.idx + 1) / m3SimState.points.length) * 100);
    progEl.textContent = `Live Sim ${pct}% · ${pt.mode} toward ${pt.nextStop}`;
    m3SimState.idx++;
  }, 85);
}

function stopModel3Simulation() {
  m3SimState.active = false;
  if (m3SimState.timerId) {
    clearInterval(m3SimState.timerId);
    m3SimState.timerId = null;
  }
  if (m3SimState.marker && m3MapInstance) {
    m3MapInstance.removeLayer(m3SimState.marker);
    m3SimState.marker = null;
  }
  const startBtn = document.getElementById("m3-sim-start-btn");
  const stopBtn = document.getElementById("m3-sim-stop-btn");
  const progEl = document.getElementById("m3-sim-progress");
  if (startBtn) startBtn.style.display = "inline-flex";
  if (stopBtn) stopBtn.style.display = "none";
  if (progEl) progEl.style.display = "none";
}

function renderModel3HubsDirectory(filterText) {
  const tbody = document.querySelector("#m3-hubs-directory-table tbody");
  if (!tbody || !m3Meta) return;
  const q = String(filterText || "").trim().toLowerCase();
  const coords = m3Meta.coordinates || {};
  const hubs = (m3Meta.locations || []).filter((name) => !q || name.toLowerCase().includes(q));

  const sub = document.getElementById("m3-dir-subtitle");
  if (sub) {
    sub.textContent = `Showing ${hubs.length} of ${m3Meta.total_nodes || hubs.length} Pune/PCMC vertices`;
  }

  tbody.innerHTML = "";
  hubs.forEach((name) => {
    const pt = coords[name] || [0, 0];
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${escapeHtml(name)}</strong></td>
      <td class="mono">${Number(pt[0]).toFixed(4)}</td>
      <td class="mono">${Number(pt[1]).toFixed(4)}</td>
      <td>
        <div class="m3-dir-actions">
          <button type="button" class="btn btn-secondary m3-tiny-btn m3-dir-route">Route</button>
          <button type="button" class="btn btn-secondary m3-tiny-btn m3-dir-access">Access</button>
        </div>
      </td>
    `;
    tr.querySelector(".m3-dir-route").addEventListener("click", async () => {
      switchTab("model3");
      await ensureModel3Ready();
      clearModel3Doorstep();
      document.getElementById("m3-source").value = name;
      if (document.getElementById("m3-destination").value === name) {
        document.getElementById("m3-destination").value = name === "Pune Railway Station" ? "Swargate" : "Pune Railway Station";
      }
      await runModel3Route();
    });
    tr.querySelector(".m3-dir-access").addEventListener("click", async () => {
      switchTab("model3");
      await ensureModel3Ready();
      const accEl = document.getElementById("m3-acc-target");
      if (accEl) accEl.value = name;
      await inspectModel3Accessibility({ location: name });
    });
    tbody.appendChild(tr);
  });
}

function setupModel3EventListeners() {
  const form = document.getElementById("m3-route-form");
  if (form) {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      await runModel3Route();
    });
  }

  const srcEl = document.getElementById("m3-source");
  if (srcEl) {
    srcEl.addEventListener("change", (e) => {
      if (e.target.value !== "__DOORSTEP__") {
        clearModel3Doorstep();
      }
    });
  }

  document.getElementById("m3-add-stop-btn")?.addEventListener("click", () => addModel3Waypoint());
  document.getElementById("m3-acc-btn")?.addEventListener("click", () => {
    const val = document.getElementById("m3-acc-target")?.value;
    if (val) inspectModel3Accessibility({ location: val });
  });
  document.getElementById("m3-acc-target")?.addEventListener("change", (e) => {
    if (e.target.value) inspectModel3Accessibility({ location: e.target.value });
  });

  document.getElementById("m3-gps-btn")?.addEventListener("click", () => {
    if (!navigator.geolocation) {
      alert("Geolocation is not supported by your browser.");
      return;
    }
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        const res = await apiFetch("/api/v1/model3/nearest", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ lat, lon }),
        });
        const data = await res.json();
        if (!res.ok) {
          alert(data.details || data.error || "GPS location outside Pune network bounds");
          return;
        }
        applyModel3Doorstep(lat, lon, data, "Live GPS");
        await inspectModel3Accessibility({ lat, lon }, "Live GPS Origin");
        if (m3MapInstance) m3MapInstance.setView([lat, lon], 13);
      },
      () => alert("Unable to access device GPS location."),
      { enableHighAccuracy: true, timeout: 8000 }
    );
  });

  document.getElementById("m3-sync-property-btn")?.addEventListener("click", async () => {
    if (!lastPrediction) return;
    await ensureModel3Ready();
    const { latitude: lat, longitude: lon, locality_name: locName } = lastPrediction;
    const res = await apiFetch("/api/v1/model3/nearest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat, lon }),
    });
    const data = await res.json();
    if (!res.ok) {
      alert(data.details || data.error || "Sync failed");
      return;
    }
    applyModel3Doorstep(lat, lon, data, `${locName} Property`);
    if (document.getElementById("m3-destination").value === data.nearest_node) {
      document.getElementById("m3-destination").value =
        data.nearest_node === "Pune Railway Station" ? "Swargate" : "Pune Railway Station";
    }
    await inspectModel3Accessibility({ lat, lon }, `${locName} Property`);
    await runModel3Route();
  });

  document.getElementById("m3-send-to-tab1-btn")?.addEventListener("click", async () => {
    let lat, lon;
    if (m3DoorstepOrigin) {
      lat = m3DoorstepOrigin.lat;
      lon = m3DoorstepOrigin.lon;
    } else if (m3Meta) {
      const srcName = document.getElementById("m3-source")?.value;
      const pt = (m3Meta.coordinates || {})[srcName];
      if (pt) [lat, lon] = pt;
    }
    if (lat === undefined || lon === undefined) return;
    document.getElementById("use-custom-coords").checked = true;
    document.getElementById("coord-fields").style.display = "grid";
    document.getElementById("latitude").value = Number(lat).toFixed(4);
    document.getElementById("longitude").value = Number(lon).toFixed(4);
    switchTab("predict");
    await runPrediction();
  });

  document.getElementById("m3-sim-start-btn")?.addEventListener("click", startModel3Simulation);
  document.getElementById("m3-sim-stop-btn")?.addEventListener("click", stopModel3Simulation);

  document.getElementById("m3-hub-filter")?.addEventListener("input", (e) => {
    renderModel3HubsDirectory(e.target.value);
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  setupTabs();
  setupEventListeners();
  try {
    await loadLocalities();
    await loadModel3Meta();
    await loadHealthAndBenchmarks();
    await runPrediction();
  } catch (err) {
    console.error("GeoVerse API initialization error:", err);
    const pill = document.getElementById("pill-model");
    const provPill = document.getElementById("pill-provenance");
    const badge = document.getElementById("prov-badge");
    const provText = document.getElementById("provenance-text");
    if (pill) pill.textContent = "Backend Starting / Unreachable";
    if (provPill) provPill.textContent = "API STANDBY";
    if (badge) badge.textContent = "BACKEND NOTICE";
    if (provText) {
      provText.textContent =
        "Waiting for Flask + C++17 backend API (Render cold-start or proxy target not yet live). " +
        "Once your Render service is active, refresh or append ?api=https://<your-render-service>.onrender.com";
    }
  }
});
