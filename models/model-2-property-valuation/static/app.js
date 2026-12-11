let localitiesData = [];
let mapInstance = null;
let selectedPin = null;
let selectedHorizon = 5;
let lastPrediction = null;
let lastMetroComparison = null;
let lulcMapInstance = null;
let lulcLayerGroup = null;
let lulcSummaryLoaded = false;
let m3MapInstance = null;
let m3NetworkLayerGroup = null;
let m3RouteLayerGroup = null;
let m3LocationsData = null;
let m3Waypoints = [];

function apiUrl(path) {
  const base = (window.GEOVERSE_API_BASE || "").replace(/\/+$/, "");
  return `${base}${path}`;
}

function apiFetch(path, options) {
  return fetch(apiUrl(path), options);
}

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

function activateSubtab(subtabId) {
  document.querySelectorAll(".subtab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.subtab === subtabId);
  });
  document.querySelectorAll(".subview-panel").forEach((p) => {
    p.classList.toggle("active", p.id === subtabId);
  });
  if (subtabId === "subview-predict" && mapInstance) {
    setTimeout(() => mapInstance.invalidateSize(), 120);
  }
  if (subtabId === "subview-hotspots") {
    loadHotspots();
  }
  if (subtabId === "subview-scenarios") {
    runScenarios();
  }
}

function setupTabs() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "predict") {
        if (mapInstance) setTimeout(() => mapInstance.invalidateSize(), 120);
      }
      if (btn.dataset.tab === "lulc") {
        loadLulcTab();
      }
      if (btn.dataset.tab === "model3") {
        initRoutingTab();
      }
      if (btn.dataset.tab === "benchmark") {
        ensureM1SummaryLoaded();
      }
    });
  });

  document.querySelectorAll(".subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateSubtab(btn.dataset.subtab));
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
    include_urbanisation_boost: Boolean(document.getElementById("toggle-urban-boost")?.checked),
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
  const health = await healthRes.json();
  const bench = await benchRes.json();

  const metrics = health.evaluation_metrics || {};
  document.getElementById("pill-model").textContent =
    `${health.active_model_name} · R² ${metrics.r2_score ?? "—"}`;

  const provPill = document.getElementById("pill-provenance");
  const banner = document.getElementById("provenance-banner");
  const badge = document.getElementById("prov-badge");
  const provText = document.getElementById("provenance-text");

  const provM2Badge = document.getElementById("prov-m2-badge");
  if (health.is_synthetic_training_data) {
    provPill.textContent = "SYNTHETIC PRICE DATA (REAL GEO)";
    provPill.className = "pill pill-provenance synthetic";
    banner.className = "provenance-banner";
    badge.textContent = "SYNTHETIC CALIBRATION";
    if (provM2Badge) {
      provM2Badge.textContent = "Calibrated Synthetic";
      provM2Badge.className = "badge badge-info";
    }
    provText.textContent =
      `Using documented Pune synthetic transaction data paired with real geospatial coordinates and live Model 3 transit times. ` +
      `2024 holdout: R²=${metrics.r2_score}, MAPE=${metrics.mape_pct}%. Multi-year projections compound infrastructure-driven appreciation.`;
  } else {
    provPill.textContent = "REAL UPLOADED CSV DATASET";
    provPill.className = "pill pill-provenance real";
    banner.className = "provenance-banner real";
    badge.textContent = "REAL CSV ACTIVE";
    if (provM2Badge) {
      provM2Badge.textContent = "Real CSV Active";
      provM2Badge.className = "badge badge-success";
    }
    provText.textContent =
      `Trained on uploaded real Pune transaction CSV (${bench.dataset_summary?.total_rows || "?"} rows). ` +
      `Holdout: R²=${metrics.r2_score}, MAPE=${metrics.mape_pct}%.`;
  }

  renderBenchmarkTable(bench);
}

function renderBenchmarkTable(bench) {
  const metrics = bench.evaluation_metrics || {};
  document.getElementById("bench-split-info").textContent =
    `Holdout year ${metrics.evaluation_holdout_year || "—"} (${metrics.train_samples || 0} train / ${metrics.test_samples || 0} test)`;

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
}

async function loadLocalities() {
  const res = await apiFetch("/api/v1/localities");
  const data = await res.json();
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
    const u30 = loc.urban_growth_prob_2030 !== undefined
      ? `${Math.round(Number(loc.urban_growth_prob_2030) * 100)}%`
      : "—";
    tr.innerHTML = `
      <td><strong>${escapeHtml(loc.locality_name)}</strong></td>
      <td>${escapeHtml(loc.zone)}</td>
      <td>${loc.latest_avg_psf_inr ? "₹" + Number(loc.latest_avg_psf_inr).toLocaleString("en-IN") : "—"}</td>
      <td>${escapeHtml(loc.infrastructure_score)}/100</td>
      <td>${escapeHtml(loc.transit_accessibility_score)}/100</td>
      <td>${escapeHtml(u30)}</td>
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

  setTimeout(() => {
    if (mapInstance) mapInstance.invalidateSize();
  }, 150);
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
  const boostBadgeHtml = data.urbanisation_boost_applied
    ? ` <span class="pill-boost">+${escapeHtml(data.urbanisation_cagr_boost_pct)}% M1 boost</span>`
    : "";
  document.getElementById("res-appreciation").innerHTML =
    `+${escapeHtml(target.cumulative_gain_pct)}% total · ${escapeHtml(data.expected_annual_appreciation_pct)}% CAGR${boostBadgeHtml}`;

  const acc = data.accessibility_context || {};
  document.getElementById("res-transit-score").textContent = `${acc.transit_accessibility_score} / 100`;
  document.getElementById("res-infra-sub").textContent =
    `Infra ${data.infrastructure_score}/100 · ${data.zone}`;
  const m3SummaryEl = document.getElementById("m3-quick-summary");
  if (m3SummaryEl) {
    m3SummaryEl.textContent =
      `Nearest: ${acc.nearest_station || "—"} (${acc.first_mile_distance_km ?? "—"} km) · ` +
      `Mean hub commute: ${acc.mean_hub_travel_time_mins ?? "—"} min · Open Tab 3 for A→B commute, TSP & ψ(Ũ) friction`;
  }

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
  renderLulcContextCard(data.lulc_growth_context);
}

function formatLulcClass(cls) {
  const names = {
    built_up: "Built-up Urban",
    agriculture: "Agriculture",
    natural_vegetation: "Natural Vegetation",
    water: "Water Body",
    bare_sparse: "Bare / Sparse",
  };
  return names[cls] || String(cls || "—").replace(/_/g, " ");
}

function renderLulcContextCard(lulc) {
  if (!lulc) return;
  const badge = document.getElementById("res-lulc-badge");
  const sub = document.getElementById("res-lulc-sub");
  if (badge) {
    badge.textContent = lulc.urban_growth_pressure_tier || "Pilot / Exploratory";
    badge.className = "badge badge-warn";
  }
  if (sub && lulc.nearest_grid_point) {
    sub.textContent = `Nearest Model 1 grid ${lulc.nearest_grid_point.anon_id} (${lulc.nearest_grid_point.distance_km} km) · ${lulc.grid_points_within_10km || 0} cells <=10km · Pilot Exploratory`;
  }
  const u1990 = Math.round(Number(lulc.urban_growth_prob_1990 || 0) * 100);
  const u2020 = Math.round(Number(lulc.urban_growth_prob_2020 || 0) * 100);
  const u2030 = Math.round(Number((lulc.urban_growth_prob_2030 ?? lulc.urban_growth_prob_2020) || 0) * 100);
  const c2020 = formatLulcClass(lulc.dominant_lulc_2020);
  const c2030 = formatLulcClass(lulc.dominant_lulc_2030 || lulc.dominant_lulc_2020);
  document.getElementById("res-lulc-class").textContent = c2020 === c2030 ? c2020 : `${c2020} → ${c2030}*`;
  document.getElementById("res-lulc-urban-delta").textContent = `${u1990}% → ${u2020}% → ${u2030}%*`;
  document.getElementById("res-lulc-indices").textContent = `${lulc.mean_ndvi_2020 ?? "—"} / ${lulc.mean_ndbi_2020 ?? "—"}`;
  document.getElementById("res-lulc-dem").textContent = `${lulc.elevation_m ?? "—"} m · ${lulc.slope_deg ?? "—"}°`;

  const strip = document.getElementById("lulc-epoch-strip");
  if (strip) {
    strip.innerHTML = "";
    const traj = lulc.trajectory_by_epoch || {};
    ["1990", "2010", "2020", "2025", "2030"].forEach((ep) => {
      const item = traj[ep];
      const isFc = ep === "2025" || ep === "2030";
      const cell = document.createElement("div");
      cell.className = `lulc-epoch-pill${isFc ? " forecast" : ""}`;
      if (item) {
        const bPct = Math.round(Number(item.built_up_prob || 0) * 100);
        cell.innerHTML =
          `<span class="mini-label">${ep}${isFc ? "* Forecast" : ""}</span>` +
          `<strong>${escapeHtml(formatLulcClass(item.dominant_class))}</strong>` +
          `<span class="subtle">Built-up: ${bPct}%</span>`;
      } else {
        cell.innerHTML = `<span class="mini-label">${ep}${isFc ? "* Forecast" : ""}</span><strong>—</strong>`;
      }
      strip.appendChild(cell);
    });
  }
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
      <td>${r.urban_growth_prob_2020 !== undefined ? `${Math.round(Number(r.urban_growth_prob_2020) * 100)}% → ${Math.round(Number((r.urban_growth_prob_2030 ?? r.urban_growth_prob_2020) || 0) * 100)}%*` : "—"}</td>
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
  activateSubtab("subview-predict");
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

  const urbanBoostToggle = document.getElementById("toggle-urban-boost");
  if (urbanBoostToggle) {
    urbanBoostToggle.addEventListener("change", () => runPrediction());
  }

  const m3OpenTabBtn = document.getElementById("m3-open-tab-btn");
  if (m3OpenTabBtn) {
    m3OpenTabBtn.addEventListener("click", () => {
      const m3Tab = document.querySelector('.tab-btn[data-tab="model3"]');
      if (m3Tab) m3Tab.click();
    });
  }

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
}

document.addEventListener("DOMContentLoaded", async () => {
  setupTabs();
  setupEventListeners();
  await loadLocalities();
  await loadHealthAndBenchmarks();
  await runPrediction();
  ensureM1SummaryLoaded();
});

const LULC_COLORS = {
  built_up: "#ef4444",
  agriculture: "#f59e0b",
  natural_vegetation: "#10b981",
  water: "#3b82f6",
  bare_sparse: "#a16207",
};

const CORRIDOR_TO_LOCALITY = {
  "Baner-Balewadi": "Baner",
  "Hinjawadi IT Park": "Hinjawadi",
  "Wakad": "Wakad",
  "Viman Nagar-Kharadi": "Kharadi",
  "Hadapsar-Magarpatta": "Hadapsar",
  "Kothrud": "Kothrud",
};

function jumpToCorridorProperty(corr) {
  const matchedLoc = CORRIDOR_TO_LOCALITY[corr.corridor_name];
  const useCoordsEl = document.getElementById("use-custom-coords");
  const coordFields = document.getElementById("coord-fields");
  if (matchedLoc) {
    useCoordsEl.checked = false;
    coordFields.style.display = "none";
    document.getElementById("locality_name").value = matchedLoc;
    syncQuickChips(matchedLoc);
  } else {
    useCoordsEl.checked = true;
    coordFields.style.display = "grid";
    document.getElementById("latitude").value = Number(corr.lat).toFixed(4);
    document.getElementById("longitude").value = Number(corr.lon).toFixed(4);
  }
  document.querySelector('.tab-btn[data-tab="predict"]').click();
  activateSubtab("subview-predict");
  runPrediction();
}

async function ensureM1SummaryLoaded() {
  if (lulcSummaryLoaded) return;
  try {
    const res = await apiFetch("/api/v1/lulc/summary");
    if (res.ok) {
      const s = await res.json();
      lulcSummaryLoaded = true;
      renderLulcSummary(s);
    }
  } catch (err) {
    console.warn("Model 1 summary preload skipped:", err);
  }
}

async function loadLulcTab() {
  if (typeof L !== "undefined" && !lulcMapInstance) {
    lulcMapInstance = L.map("lulc-map").setView([18.55, 74.15], 9);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    }).addTo(lulcMapInstance);
    lulcLayerGroup = L.layerGroup().addTo(lulcMapInstance);

    document.getElementById("lulc-epoch-select").addEventListener("change", renderLulcSurfaceMap);
    document.getElementById("lulc-color-mode").addEventListener("change", renderLulcSurfaceMap);
  }
  setTimeout(() => {
    if (lulcMapInstance) lulcMapInstance.invalidateSize();
  }, 120);

  await ensureM1SummaryLoaded();
  await renderLulcSurfaceMap();
}

function renderLulcSummary(s) {
  const pt = s.pilot_training || {};
  const rd = s.readiness || {};
  const sharesByEp = s.epoch_class_shares_pct || {};

  // Outcome 1 Tab: District Built-up KPI strip
  const urbanKpis = document.getElementById("m1-urban-kpis");
  if (urbanKpis) {
    const b1990 = sharesByEp["1990"]?.built_up ?? "—";
    const b2020 = sharesByEp["2020"]?.built_up ?? "—";
    const b2025 = sharesByEp["2025"]?.built_up ?? "—";
    const b2030 = sharesByEp["2030"]?.built_up ?? "—";
    urbanKpis.innerHTML = `
      <div><span class="mini-label">1990 Built-up Share</span><strong>${escapeHtml(b1990)}%</strong></div>
      <div><span class="mini-label">2020 Built-up Share</span><strong>${escapeHtml(b2020)}%</strong></div>
      <div><span class="mini-label">2025* Forecast Share</span><strong>${escapeHtml(b2025)}%</strong></div>
      <div><span class="mini-label">2030* Forecast Share</span><strong>${escapeHtml(b2030)}%</strong></div>
    `;
  }

  // Outcome 1 Tab: Top Growth Corridors Table
  const corrBody = document.querySelector("#m1-corridors-table tbody");
  if (corrBody) {
    corrBody.innerHTML = "";
    (s.urbanisation_corridors || []).slice(0, 10).forEach((c) => {
      const tr = document.createElement("tr");
      tr.className = "clickable-row";
      const p90 = Math.round(Number(c.built_up_prob_1990 || 0) * 100);
      const p20 = Math.round(Number(c.built_up_prob_2020 || 0) * 100);
      const p25 = Math.round(Number(c.built_up_prob_2025 || 0) * 100);
      const p30 = Math.round(Number(c.built_up_prob_2030 || 0) * 100);
      const d2030 = Math.round(Number(c.delta_2020_2030 || 0) * 100);
      tr.innerHTML = `
        <td><strong>${escapeHtml(c.corridor_name)}</strong><div class="subtle">${escapeHtml(c.pressure_tier || "")}</div></td>
        <td>${p90}%</td>
        <td>${p20}%</td>
        <td>${p25}%*</td>
        <td><strong>${p30}%*</strong></td>
        <td style="color:var(--emerald); font-weight:700;">+${d2030}%</td>
        <td><span class="badge badge-info">Predict Price →</span></td>
      `;
      tr.addEventListener("click", () => jumpToCorridorProperty(c));
      corrBody.appendChild(tr);
    });
  }

  // Outcome 1 Tab: PMR Class Distribution Table (1990..2030*)
  const tbody = document.querySelector("#m1-epoch-table tbody");
  if (tbody) {
    tbody.innerHTML = "";
    Object.entries(sharesByEp).forEach(([ep, shares]) => {
      const tr = document.createElement("tr");
      const isFc = ep === "2025" || ep === "2030";
      tr.innerHTML = `
        <td><strong>${escapeHtml(ep)}${isFc ? "*" : ""}</strong>${isFc ? ' <span class="subtle">(Forecast)</span>' : ""}</td>
        <td>${escapeHtml(shares.built_up ?? 0)}%</td>
        <td>${escapeHtml(shares.agriculture ?? 0)}%</td>
        <td>${escapeHtml(shares.natural_vegetation ?? 0)}%</td>
        <td>${escapeHtml(shares.water ?? 0)}%</td>
        <td>${escapeHtml(shares.bare_sparse ?? 0)}%</td>
      `;
      tbody.appendChild(tr);
    });
  }

  // Benchmark & Data Tab: Model 1 Pilot Evaluation & Protocol v2 Readiness
  const badge = document.getElementById("m1-readiness-badge");
  if (badge) {
    badge.textContent = `Confirmatory: ${rd.overall_decision || "BLOCKED"}`;
    badge.className = rd.overall_decision === "READY" ? "badge badge-success" : "badge badge-warn";
  }
  const subEl = document.getElementById("m1-pilot-subtitle");
  if (subEl) {
    subEl.textContent =
      `Pilot ${pt.selected_model || "RandomForest"} · Trained on ${pt.t1_samples || "?"} T1 pts, blind-tested on ${pt.gold_samples || "?"} Gold pts`;
  }

  const kpis = document.getElementById("m1-pilot-kpis");
  if (kpis) {
    kpis.innerHTML = `
      <div><span class="mini-label">Pilot Gold Accuracy</span><strong>${pt.gold_accuracy ? (Number(pt.gold_accuracy) * 100).toFixed(1) + "%" : "—"}</strong></div>
      <div><span class="mini-label">Pilot Macro-F1 / κ</span><strong>${pt.gold_macro_f1 ?? "—"} / ${pt.gold_cohens_kappa ?? "—"}</strong></div>
      <div><span class="mini-label">PMR Grid Surface</span><strong>${s.total_pmr_grid_points || 0} pts × 6 epochs</strong></div>
      <div><span class="mini-label">Predictor Features</span><strong>${pt.feature_count || 230} cols (Landsat + DEM)</strong></div>
    `;
  }

  const rdList = document.getElementById("m1-readiness-list");
  if (rdList) {
    rdList.innerHTML = "";
    (rd.checklist || []).forEach((item) => {
      const row = document.createElement("div");
      row.className = "route-step-row";
      const ok = item.status === "PASS";
      row.innerHTML = `
        <div><strong>${escapeHtml(item.gate)}</strong><div class="subtle">${escapeHtml(item.current)}</div></div>
        <span class="badge ${ok ? "badge-success" : "badge-warn"}">${escapeHtml(item.status)}</span>
      `;
      rdList.appendChild(row);
    });
  }
}

async function renderLulcSurfaceMap() {
  if (!lulcMapInstance || !lulcLayerGroup) return;
  const epoch = document.getElementById("lulc-epoch-select").value;
  const mode = document.getElementById("lulc-color-mode").value;
  const res = await apiFetch(`/api/v1/lulc/surface?epoch=${encodeURIComponent(epoch)}&limit=1340`);
  if (!res.ok) return;
  const payload = await res.json();

  const fcBadge = document.getElementById("lulc-forecast-badge");
  if (fcBadge) {
    if (payload.is_forecast) {
      fcBadge.textContent = `Exploratory Forecast ${epoch}*`;
      fcBadge.className = "badge badge-warn";
    } else {
      fcBadge.textContent = `Historical Landsat ${epoch}`;
      fcBadge.className = "badge badge-info";
    }
  }

  lulcLayerGroup.clearLayers();
  (payload.points || []).forEach((pt) => {
    let color = LULC_COLORS[pt.pred_class] || "#64748b";
    if (mode === "delta") {
      const d = Number(pt.urban_delta || 0);
      color = d >= 0.25 ? "#dc2626" : d >= 0.10 ? "#f97316" : d >= 0.02 ? "#eab308" : "#3b82f6";
    }
    L.circleMarker([pt.lat, pt.lon], {
      radius: 4,
      color: color,
      fillColor: color,
      fillOpacity: 0.78,
      weight: 1,
    })
      .bindTooltip(
        `${escapeHtml(pt.anon_id)} (${escapeHtml(epoch)}${payload.is_forecast ? "*" : ""})<br/>` +
        `Class: <b>${escapeHtml(formatLulcClass(pt.pred_class))}</b><br/>` +
        `Built-up prob: ${Math.round(pt.built_up_prob * 100)}% · Δ90→${escapeHtml(epoch.slice(2))}: ${(pt.urban_delta >= 0 ? "+" : "") + Math.round(pt.urban_delta * 100)}%<br/>` +
        `NDVI: ${pt.dry_ndvi} · Elev: ${pt.elevation_m} m`
      )
      .addTo(lulcLayerGroup);
  });
}

const MODE_COLORS = {
  Metro: "#7c3aed",
  Bus: "#2563eb",
  Auto: "#f59e0b",
  Cab: "#059669",
  Walk: "#64748b",
  Train: "#dc2626",
  START: "#0f172a",
};

function renderWaypointChips() {
  const wrap = document.getElementById("m3-waypoints-chips");
  if (!wrap) return;
  wrap.innerHTML = "";
  m3Waypoints.forEach((wp) => {
    const chip = document.createElement("span");
    chip.className = "chip active";
    chip.innerHTML = `${escapeHtml(wp)} <button type="button" class="chip-remove" aria-label="Remove stop">×</button>`;
    chip.querySelector(".chip-remove").addEventListener("click", async () => {
      m3Waypoints = m3Waypoints.filter((item) => item !== wp);
      renderWaypointChips();
      await runModel3Route();
    });
    wrap.appendChild(chip);
  });
}

function renderM3NetworkNodes() {
  if (!m3NetworkLayerGroup || !m3LocationsData) return;
  m3NetworkLayerGroup.clearLayers();
  const coords = m3LocationsData.coordinates || {};
  Object.entries(coords).forEach(([name, pt]) => {
    L.circleMarker(pt, {
      radius: 4,
      color: "#475569",
      fillColor: "#94a3b8",
      fillOpacity: 0.72,
      weight: 1,
    })
      .bindPopup(
        `<strong>${escapeHtml(name)}</strong><br/>` +
        `<button type="button" class="chip" onclick="window.__setM3Node('source', ${JSON.stringify(name).replace(/"/g, "&quot;")})">Set Origin</button> ` +
        `<button type="button" class="chip" onclick="window.__setM3Node('destination', ${JSON.stringify(name).replace(/"/g, "&quot;")})">Set Dest</button>`
      )
      .bindTooltip(escapeHtml(name))
      .addTo(m3NetworkLayerGroup);
  });
}

window.__setM3Node = async (field, name) => {
  const el = document.getElementById(field === "source" ? "m3-source" : "m3-destination");
  if (!el) return;
  el.value = name;
  if (m3MapInstance) m3MapInstance.closePopup();
  await runModel3Route();
};

function syncPropertyToAccessibilityInputs() {
  if (!lastPrediction) return;
  const latEl = document.getElementById("m3-acc-lat");
  const lonEl = document.getElementById("m3-acc-lon");
  if (latEl && lonEl && lastPrediction.latitude && lastPrediction.longitude) {
    latEl.value = Number(lastPrediction.latitude).toFixed(4);
    lonEl.value = Number(lastPrediction.longitude).toFixed(4);
  }
}

async function runModel3Accessibility() {
  const latEl = document.getElementById("m3-acc-lat");
  const lonEl = document.getElementById("m3-acc-lon");
  if (!latEl || !lonEl) return;
  const lat = Number(latEl.value);
  const lon = Number(lonEl.value);
  if (Number.isNaN(lat) || Number.isNaN(lon)) return;

  const [nearRes, accRes] = await Promise.all([
    apiFetch("/api/v1/m3/nearest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat, lon }),
    }),
    apiFetch("/api/v1/m3/accessibility", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat, lon, include_growth_friction: true }),
    }),
  ]);

  if (nearRes.ok) {
    const nearData = await nearRes.json();
    document.getElementById("m3-acc-nearest").textContent = nearData.nearest_node || nearData.nearest || "—";
    const kdUs = nearData.kdTreeTimeUs;
    document.getElementById("m3-acc-kdtree").textContent = kdUs !== undefined ? `${Number(kdUs).toFixed(1)} µs` : "fallback";
  }

  if (accRes.ok) {
    const accData = await accRes.json();
    document.getElementById("m3-acc-score").textContent = `${accData.accessibility_score ?? "—"} / 100`;
    document.getElementById("m3-acc-firstmile").textContent = `${accData.first_mile_distance_km ?? "—"} km (${accData.first_mile_time_mins ?? "—"} min)`;
    document.getElementById("m3-acc-tier").textContent =
      `${accData.isochrone_tier || ""} · Mean Hub Commute: ${accData.mean_travel_time_mins ?? "—"} min`;

    const tbody = document.querySelector("#m3-hub-table tbody");
    if (tbody) {
      tbody.innerHTML = "";
      const times = accData.hub_travel_times_mins || {};
      const costs = accData.hub_costs_inr || {};
      const modes = accData.hub_primary_modes || {};
      Object.entries(times).forEach(([hub, mins]) => {
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td><strong>${escapeHtml(hub)}</strong></td>
          <td>${escapeHtml(mins)} min</td>
          <td>₹${Math.round(Number(costs[hub] || 0))}</td>
          <td><span class="badge badge-info">${escapeHtml(modes[hub] || "Transit")}</span></td>
        `;
        tbody.appendChild(tr);
      });
    }
  } else {
    const err = await accRes.json().catch(() => ({}));
    document.getElementById("m3-acc-tier").textContent = err.error || "Coordinates outside PMR envelope";
  }
}

async function initRoutingTab() {
  if (typeof L !== "undefined" && !m3MapInstance) {
    m3MapInstance = L.map("m3-route-map").setView([18.525, 73.855], 12);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    }).addTo(m3MapInstance);
    m3NetworkLayerGroup = L.layerGroup().addTo(m3MapInstance);
    m3RouteLayerGroup = L.layerGroup().addTo(m3MapInstance);

    document.getElementById("m3-route-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await runModel3Route();
    });
    ["m3-source", "m3-destination", "m3-preference", "m3-traffic-toggle", "m3-growth-toggle", "m3-tsp-toggle"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener("change", runModel3Route);
    });
    document.getElementById("m3-swap-btn")?.addEventListener("click", async () => {
      const s = document.getElementById("m3-source");
      const d = document.getElementById("m3-destination");
      if (!s || !d) return;
      [s.value, d.value] = [d.value, s.value];
      await runModel3Route();
    });
    document.getElementById("m3-add-stop-btn")?.addEventListener("click", async () => {
      const viaVal = document.getElementById("m3-via")?.value;
      const src = document.getElementById("m3-source")?.value;
      const dst = document.getElementById("m3-destination")?.value;
      if (viaVal && viaVal !== src && viaVal !== dst && !m3Waypoints.includes(viaVal)) {
        m3Waypoints.push(viaVal);
        renderWaypointChips();
        await runModel3Route();
      }
    });
    document.getElementById("m3-sync-prop-btn")?.addEventListener("click", async () => {
      syncPropertyToAccessibilityInputs();
      await runModel3Accessibility();
    });
    document.getElementById("m3-acc-btn")?.addEventListener("click", runModel3Accessibility);
    document.getElementById("m3-jump-predict-btn")?.addEventListener("click", () => {
      const dst = document.getElementById("m3-destination")?.value;
      const coords = m3LocationsData?.coordinates?.[dst];
      if (!coords) return;
      const matched = localitiesData.find((l) => l.name.toLowerCase() === dst.toLowerCase());
      const useCoordsEl = document.getElementById("use-custom-coords");
      const coordFields = document.getElementById("coord-fields");
      if (matched) {
        useCoordsEl.checked = false;
        coordFields.style.display = "none";
        document.getElementById("locality_name").value = matched.name;
        syncQuickChips(matched.name);
      } else {
        useCoordsEl.checked = true;
        coordFields.style.display = "grid";
        document.getElementById("latitude").value = Number(coords[0]).toFixed(4);
        document.getElementById("longitude").value = Number(coords[1]).toFixed(4);
      }
      document.querySelector('.tab-btn[data-tab="predict"]').click();
      activateSubtab("subview-predict");
      runPrediction();
    });
  }
  setTimeout(() => {
    if (m3MapInstance) m3MapInstance.invalidateSize();
  }, 150);

  if (!m3LocationsData) {
    const [res, healthRes] = await Promise.all([
      apiFetch("/api/v1/m3/locations"),
      apiFetch("/api/v1/m3/health").catch(() => null),
    ]);
    if (!res.ok) return;
    m3LocationsData = await res.json();
    const locs = m3LocationsData.locations || [];
    const srcSel = document.getElementById("m3-source");
    const viaSel = document.getElementById("m3-via");
    const dstSel = document.getElementById("m3-destination");
    srcSel.innerHTML = "";
    dstSel.innerHTML = "";
    viaSel.innerHTML = '<option value="">Select via stop to add...</option>';

    const preferredOrigin =
      (lastPrediction?.accessibility_context?.nearest_station &&
        locs.includes(lastPrediction.accessibility_context.nearest_station) &&
        lastPrediction.accessibility_context.nearest_station) ||
      (lastPrediction?.locality_name && locs.includes(lastPrediction.locality_name) && lastPrediction.locality_name) ||
      "Baner";

    locs.forEach((name) => {
      const o1 = document.createElement("option");
      o1.value = name;
      o1.textContent = name;
      if (name === preferredOrigin) o1.selected = true;
      srcSel.appendChild(o1);

      const o2 = document.createElement("option");
      o2.value = name;
      o2.textContent = name;
      if (name === "Pune Railway Station") o2.selected = true;
      dstSel.appendChild(o2);

      const o3 = document.createElement("option");
      o3.value = name;
      o3.textContent = name;
      viaSel.appendChild(o3);
    });

    const w = m3LocationsData.weather || {};
    const rainNote = w.raining
      ? ' · <span class="m3-weather-alert">Rain active: C++ engine penalizes open Walk/Auto legs</span>'
      : "";
    document.getElementById("m3-weather-strip").innerHTML =
      `<strong>Pune Live Weather:</strong> ${escapeHtml(w.temp ?? 25)}°C (${escapeHtml(w.description || "Clear")})${rainNote} · ` +
      `<span class="subtle">${escapeHtml(m3LocationsData.total_nodes || 63)} Pune/PCMC multimodal transit nodes loaded</span>`;

    if (healthRes && healthRes.ok) {
      const h = await healthRes.json();
      const engBadge = document.getElementById("m3-engine-badge");
      if (engBadge) {
        engBadge.textContent = h.binary_available ? "C++17 Engine Active" : "Fallback Mode";
        engBadge.className = h.binary_available ? "badge badge-success" : "badge badge-warn";
      }
    }

    renderM3NetworkNodes();
    syncPropertyToAccessibilityInputs();
    await Promise.all([runModel3Route(), runModel3Accessibility()]);
  } else {
    renderM3NetworkNodes();
    syncPropertyToAccessibilityInputs();
    if (lastPrediction?.accessibility_context?.nearest_station) {
      const near = lastPrediction.accessibility_context.nearest_station;
      const srcSel = document.getElementById("m3-source");
      if (srcSel && (m3LocationsData.locations || []).includes(near) && srcSel.value !== near) {
        srcSel.value = near;
      }
    }
    await runModel3Route();
  }
}

async function runModel3Route() {
  if (!m3LocationsData) return;
  const source = document.getElementById("m3-source").value;
  const destination = document.getElementById("m3-destination").value;
  const viaSingle = document.getElementById("m3-via").value;
  const preference = document.getElementById("m3-preference").value;
  const traffic = document.getElementById("m3-traffic-toggle").checked;
  const futureGrowth = document.getElementById("m3-growth-toggle").checked;
  const optimizeTSP = Boolean(document.getElementById("m3-tsp-toggle")?.checked ?? true);

  const waypoints = [...m3Waypoints];
  if (viaSingle && viaSingle !== source && viaSingle !== destination && !waypoints.includes(viaSingle)) {
    waypoints.push(viaSingle);
  }

  const payload = {
    source,
    destination,
    preference,
    traffic,
    future_growth_friction: futureGrowth,
    waypoints,
    optimizeTSP,
  };

  const res = await apiFetch("/api/v1/m3/route", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("m3-itinerary-sub").textContent = data.error || "Routing error";
    document.getElementById("m3-telemetry-stats").textContent = `Route note: ${data.error || "Invalid pair"}`;
    return;
  }

  document.getElementById("m3-res-time").textContent = `${data.totalTime ?? "—"} min`;
  document.getElementById("m3-res-cost").textContent = `₹${Math.round(Number(data.totalCost || 0))}`;
  document.getElementById("m3-res-carbon").textContent = `${Number(data.totalCarbon || 0).toFixed(2)} kg`;
  const path = data.path || [];
  document.getElementById("m3-res-stops").textContent = `${path.length} stops`;
  document.getElementById("m3-res-prov").textContent = data.data_provenance || "c_plus_plus_graph";

  const g = data.future_growth_context;
  if (g) {
    document.getElementById("m3-res-time-sub").textContent = `Baseline: ${g.baseline_time_mins} min`;
    document.getElementById("m3-res-friction").textContent = `×${g.growth_friction_factor}`;
    document.getElementById("m3-res-friction-sub").textContent =
      `Corridor Ũ₂₀₂₀=${Math.round(g.corridor_urban_prob_2020 * 100)}% (Δ+${Math.round(g.corridor_expansion_delta_1990_2020 * 100)}%)`;
  } else {
    document.getElementById("m3-res-time-sub").textContent = traffic ? "With simulated rush traffic" : "Baseline unimpeded graph";
    document.getElementById("m3-res-friction").textContent = "Off (×1.00)";
    document.getElementById("m3-res-friction-sub").textContent = "Enable Model 1 ψ(Ũ) toggle on left";
  }

  const telemetryEl = document.getElementById("m3-telemetry-stats");
  if (telemetryEl) {
    const tel = data.telemetry || {};
    const ms = tel.executionTimeMs ?? data.executionTimeMs ?? "—";
    const nodes = tel.nodesExpanded ?? data.nodesExpanded ?? "—";
    const memStr = tel.memoryPeakKb !== undefined ? ` · Peak RAM: ${tel.memoryPeakKb} KB` : "";
    const trafficTag = data.trafficAlert ? " · Simulated Rush-Hour Traffic Applied" : "";
    telemetryEl.textContent = `A* Execution: ${ms} ms · Graph Vertices Expanded: ${nodes}${memStr}${trafficTag}`;
  }
  const tspEl = document.getElementById("m3-tsp-order");
  if (tspEl) {
    const stops = data.orderedStops || [];
    tspEl.textContent = stops.length > 2 ? `TSP Order: ${stops.join(" → ")}` : "";
  }

  // Draw route on Leaflet map
  const coords = m3LocationsData.coordinates || {};
  if (m3RouteLayerGroup) {
    m3RouteLayerGroup.clearLayers();
    const latlngs = [];
    for (let i = 0; i < path.length; i++) {
      const step = path[i];
      const pt = coords[step.location];
      if (!pt) continue;
      latlngs.push(pt);
      const isEnd = i === 0 || i === path.length - 1;
      L.circleMarker(pt, {
        radius: isEnd ? 8 : 5.5,
        color: isEnd ? "#0f172a" : (MODE_COLORS[step.mode] || "#2563eb"),
        fillColor: isEnd ? "#ef4444" : (MODE_COLORS[step.mode] || "#3b82f6"),
        fillOpacity: 0.95,
      })
        .bindTooltip(`${i + 1}. ${escapeHtml(step.location)} (${escapeHtml(step.mode)})`)
        .addTo(m3RouteLayerGroup);
      if (i > 0 && coords[path[i - 1].location]) {
        L.polyline([coords[path[i - 1].location], pt], {
          color: MODE_COLORS[step.mode] || "#2563eb",
          weight: 5,
          opacity: 0.92,
        }).addTo(m3RouteLayerGroup);
      }
    }
    if (latlngs.length > 1) {
      m3MapInstance.fitBounds(latlngs, { padding: [36, 36] });
    }
  }

  document.getElementById("m3-itinerary-sub").textContent = `${source} → ${destination} (${path.length} nodes)`;
  const listEl = document.getElementById("m3-itinerary-list");
  listEl.innerHTML = "";
  path.forEach((step, idx) => {
    const row = document.createElement("div");
    row.className = "route-step-row";
    row.innerHTML = `
      <div><strong>${idx + 1}. ${escapeHtml(step.location)}</strong></div>
      <span class="badge badge-info">${escapeHtml(step.mode)}</span>
    `;
    listEl.appendChild(row);
  });
}
