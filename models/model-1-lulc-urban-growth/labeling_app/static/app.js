let currentDataset = 't1';
let currentSamples = [];
let currentIndex = 0;
let currentEpoch = 1990;
let currentSampleData = { epochs: {} };
let unsavedChanges = false;
let verifiedImageryConfig = {};
let isMultiEpochView = false;

// Leaflet Map & Layers
const map = L.map('map').setView([18.5204, 73.8567], 12);

const esriLayer = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
  attribution: 'Tiles &copy; Esri &mdash; Modern Context',
  maxNativeZoom: 17,
  maxZoom: 19
});

const wayback2020Layer = L.tileLayer('https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/WMTS/1.0.0/default028mm/MapServer/tile/29260/{z}/{y}/{x}', {
  attribution: 'Esri World Imagery Wayback (2020-12-16)',
  maxNativeZoom: 17,
  maxZoom: 19
});

const osmLayer = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
  attribution: '&copy; OpenStreetMap contributors',
  maxZoom: 19
});

let landsatLayer = null;
let currentBaseLayer = null;
let polygonLayer = null;
let markerLayer = null;

// Multi-Epoch Maps
let subMaps = {};
let subPolygons = {};
let multiEpochZoom = 14;

document.addEventListener('DOMContentLoaded', async () => {
  initSidebarToggles();
  await fetchImageryConfig();
  setupEventListeners();
  loadDataset(currentDataset);
});

async function fetchImageryConfig() {
  try {
    const res = await fetch('/api/imagery');
    verifiedImageryConfig = await res.json();
  } catch (err) {
    console.error('Failed to load verified imagery config:', err);
  }
}

function setupEventListeners() {
  // Dataset change
  document.getElementById('datasetSelect').addEventListener('change', (e) => {
    if (unsavedChanges && !confirm('You have unsaved changes. Discard and switch dataset?')) {
      e.target.value = currentDataset;
      return;
    }
    currentDataset = e.target.value;
    loadDataset(currentDataset);
  });

  // Epoch tabs
  document.querySelectorAll('.epoch-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      selectEpoch(parseInt(tab.dataset.epoch));
    });
  });

  // Basemap switcher
  document.querySelectorAll('input[name="layerMode"]').forEach(radio => {
    radio.addEventListener('change', () => {
      updateMapHistoricalLayer();
    });
  });

  // Zoom controls
  document.getElementById('zoomCellBtn').addEventListener('click', zoomToCell);
  document.getElementById('zoomNeighborhoodBtn').addEventListener('click', zoomToNeighborhood);

  // Navigation (left sidebar + right annotation panel)
  document.querySelectorAll('.nav-prev-btn').forEach(btn => btn.addEventListener('click', () => navigateSample(-1)));
  document.querySelectorAll('.nav-next-btn').forEach(btn => btn.addEventListener('click', () => navigateSample(1)));

  // Search filter
  const onFilterChange = () => { renderSampleList(); updateNavigationUI(); };
  document.getElementById('searchIdInput').addEventListener('input', onFilterChange);
  document.getElementById('statusFilter').addEventListener('change', onFilterChange);

  // Copy coordinates (supports non-HTTPS LAN browsers gracefully)
  document.getElementById('copyCoordBtn').addEventListener('click', async () => {
    const sample = currentSamples[currentIndex];
    if (!sample) return;
    const coords = `${sample.lat}, ${sample.lon}`;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(coords);
        showFeedback('Coordinates copied for Google Earth Pro!', 'success');
        return;
      }
    } catch (_) {}
    showFeedback(`Coordinates: ${coords}`, 'success');
  });

  // Form submission
  document.getElementById('annotationForm').addEventListener('submit', (e) => {
    e.preventDefault();
    saveCurrentEpoch(false);
  });

  document.getElementById('saveCopyAllBtn').addEventListener('click', () => {
    saveCurrentEpoch(true);
  });

  // Keyboard shortcuts: Ctrl + S to save, Alt + Left/Right for Prev/Next Point
  window.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      saveCurrentEpoch(false);
    } else if (e.altKey && e.key === 'ArrowLeft') {
      e.preventDefault();
      navigateSample(-1);
    } else if (e.altKey && e.key === 'ArrowRight') {
      e.preventDefault();
      navigateSample(1);
    }
  });

  // Unified 1-click chip handler for all synced select fields
  document.querySelectorAll('.quick-select-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const targetId = btn.dataset.target;
      const val = btn.dataset.value;
      const selectEl = document.getElementById(targetId);
      if (!selectEl) return;
      selectEl.value = val;
      selectEl.dispatchEvent(new Event('change'));
      if (targetId === 'imagerySourceSelect') {
        const imgInfo = verifiedImageryConfig[currentEpoch];
        if (val === 'Landsat_context') {
          if (parseInt(document.getElementById('confidenceSelect').value) > 2) {
            document.getElementById('confidenceSelect').value = '2';
          }
          if (imgInfo) document.getElementById('imageryDateInput').value = imgInfo.acquisition_date;
        } else if (val === 'other_vhr' && currentEpoch === 2020) {
          document.getElementById('imageryDateInput').value = '2020-12-16';
        }
      }
      syncQuickChipHighlights();
      markFormUnsaved();
    });
  });

  // Quick 1-click acquisition date presets
  document.querySelectorAll('.quick-date-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.dateMode;
      const dateEl = document.getElementById('imageryDateInput');
      if (mode === 'vhr2020') {
        dateEl.value = '2020-12-16';
      } else {
        const imgInfo = verifiedImageryConfig[currentEpoch];
        dateEl.value = imgInfo ? imgInfo.acquisition_date : `${currentEpoch}-03-15`;
      }
      syncQuickChipHighlights();
      markFormUnsaved();
    });
  });

  // Quick 1-click constraint tags appended to Notes / Rationale
  document.querySelectorAll('.quick-tag-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const tag = btn.dataset.tag;
      const notesEl = document.getElementById('notesInput');
      const tokens = notesEl.value.trim() ? notesEl.value.trim().split(/\s+/) : [];
      const idx = tokens.indexOf(tag);
      if (idx >= 0) {
        tokens.splice(idx, 1);
      } else {
        tokens.push(tag);
      }
      notesEl.value = tokens.join(' ');
      syncQuickChipHighlights();
      markFormUnsaved();
    });
  });

  document.querySelectorAll('#annotationForm select').forEach(sel => {
    sel.addEventListener('change', syncQuickChipHighlights);
  });
  document.getElementById('imageryDateInput').addEventListener('input', syncQuickChipHighlights);
  document.getElementById('notesInput').addEventListener('input', syncQuickChipHighlights);

  // Track unsaved changes on input
  document.querySelectorAll('#annotationForm input, #annotationForm select, #annotationForm textarea').forEach(el => {
    el.addEventListener('input', markFormUnsaved);
  });

  // Dynamic status field adjustments
  document.getElementById('statusSelect').addEventListener('change', (e) => {
    const val = e.target.value;
    const isDone = val === 'done';
    document.getElementById('dominantClassGroup').style.display = (val === 'skipped') ? 'none' : 'flex';
    document.getElementById('shareGroup').style.display = isDone ? 'flex' : 'none';
    document.getElementById('secondClassGroup').style.display = isDone ? 'flex' : 'none';
    document.getElementById('confidenceGroup').style.display = isDone ? 'flex' : 'none';
  });

  // Export
  document.getElementById('exportBtn').addEventListener('click', exportDatasetCSV);

  // Multi-epoch toggle
  document.getElementById('toggleCompareBtn').addEventListener('click', toggleMultiEpochView);

  // QC modal toggle
  document.getElementById('toggleQcBtn').addEventListener('click', openQcModal);
  document.getElementById('closeQcModalBtn').addEventListener('click', closeQcModal);
}

const SIDEBAR_CONFIG = {
  left: { btnId: 'toggleLeftSidebarBtn', className: 'hide-left', storageKey: 'geoverse_hide_left' },
  right: { btnId: 'toggleRightSidebarBtn', className: 'hide-right', storageKey: 'geoverse_hide_right' }
};

function refreshMapLayouts() {
  const invalidateAll = () => {
    map.invalidateSize({ animate: false });
    if (isMultiEpochView) {
      [1990, 2000, 2010, 2020].forEach(ep => {
        if (subMaps[ep]) subMaps[ep].invalidateSize({ animate: false });
      });
    }
  };
  requestAnimationFrame(invalidateAll);
  setTimeout(invalidateAll, 60);
}

function setSidebarCollapsed(side, collapsed, persist = true) {
  const cfg = SIDEBAR_CONFIG[side];
  const layout = document.getElementById('mainLayout');
  const btn = document.getElementById(cfg.btnId);
  if (!cfg || !layout || !btn) return;

  layout.classList.toggle(cfg.className, collapsed);
  btn.classList.toggle('active', !collapsed);
  btn.setAttribute('aria-pressed', String(!collapsed));

  if (persist) {
    try {
      localStorage.setItem(cfg.storageKey, collapsed ? '1' : '0');
    } catch (_) {
      // Ignore storage errors in restricted contexts
    }
  }
  refreshMapLayouts();
}

function initSidebarToggles() {
  Object.entries(SIDEBAR_CONFIG).forEach(([side, cfg]) => {
    const btn = document.getElementById(cfg.btnId);
    if (!btn) return;
    let initialCollapsed = false;
    try {
      initialCollapsed = localStorage.getItem(cfg.storageKey) === '1';
    } catch (_) {
      initialCollapsed = false;
    }
    setSidebarCollapsed(side, initialCollapsed, false);
    btn.addEventListener('click', () => {
      const layout = document.getElementById('mainLayout');
      const currentlyCollapsed = layout && layout.classList.contains(cfg.className);
      setSidebarCollapsed(side, !currentlyCollapsed, true);
    });
  });
}

async function loadDataset(dataset) {
  try {
    const res = await fetch(`/api/manifest?dataset=${dataset}`);
    const data = await res.json();
    currentSamples = data.items || [];
    currentIndex = 0;
    renderSampleList();
    if (currentSamples.length > 0) {
      selectSample(0);
    }
    updateProgressStats();
  } catch (err) {
    console.error('Failed to load dataset:', err);
    showFeedback('Failed to load manifest.', 'error');
  }
}

function getFilteredIndices() {
  const searchVal = (document.getElementById('searchIdInput')?.value || '').trim().toLowerCase();
  const filterVal = document.getElementById('statusFilter')?.value || 'all';
  const indices = [];

  currentSamples.forEach((s, idx) => {
    if (searchVal && !s.anon_id.toLowerCase().includes(searchVal)) return;
    if (filterVal === 'double') {
      if (!s.is_double_interpretation) return;
    } else if (filterVal === 'perimeter') {
      if (s.inside_primary_landsat) return;
    } else if (filterVal !== 'all' && s.status !== filterVal) {
      return;
    }
    indices.push(idx);
  });
  return indices;
}

function getAdjacentSampleIndex(step) {
  const indices = getFilteredIndices();
  if (indices.length === 0) return -1;
  const pos = indices.indexOf(currentIndex);
  if (pos !== -1) {
    const targetPos = pos + step;
    return (targetPos >= 0 && targetPos < indices.length) ? indices[targetPos] : -1;
  }
  if (step > 0) {
    const nextMatch = indices.find(i => i > currentIndex);
    return nextMatch !== undefined ? nextMatch : indices[0];
  }
  const prevMatches = indices.filter(i => i < currentIndex);
  return prevMatches.length > 0 ? prevMatches[prevMatches.length - 1] : indices[indices.length - 1];
}

function updateNavigationUI() {
  const sample = currentSamples[currentIndex];
  const countText = currentSamples.length > 0 ? `${currentIndex + 1} / ${currentSamples.length}` : '0 / 0';
  const leftDisplay = document.getElementById('currentIndexDisplay');
  const rightId = document.getElementById('rightPointIdDisplay');
  const rightDisplay = document.getElementById('rightIndexDisplay');

  if (leftDisplay) leftDisplay.textContent = countText;
  if (rightId) rightId.textContent = sample ? sample.anon_id : '--';
  if (rightDisplay) rightDisplay.textContent = countText;

  const hasPrev = getAdjacentSampleIndex(-1) !== -1;
  const hasNext = getAdjacentSampleIndex(1) !== -1;
  document.querySelectorAll('.nav-prev-btn').forEach(btn => { btn.disabled = !hasPrev; });
  document.querySelectorAll('.nav-next-btn').forEach(btn => { btn.disabled = !hasNext; });
}

function renderSampleList() {
  const listEl = document.getElementById('sampleList');
  listEl.innerHTML = '';
  const indices = getFilteredIndices();

  indices.forEach(idx => {
    const s = currentSamples[idx];
    const item = document.createElement('div');
    item.className = `sample-item ${idx === currentIndex ? 'active' : ''}`;
    item.innerHTML = `
      <span><strong>${s.anon_id}</strong> (${s.done_epochs || 0}/4)</span>
      <span class="status-indicator ${s.status}">${s.status}</span>
    `;
    item.addEventListener('click', () => {
      if (unsavedChanges && !confirm('You have unsaved changes. Discard and navigate?')) return;
      selectSample(idx);
    });
    listEl.appendChild(item);
  });

  const activeEl = listEl.querySelector('.sample-item.active');
  if (activeEl) activeEl.scrollIntoView({ block: 'nearest' });
}

async function selectSample(idx) {
  if (idx < 0 || idx >= currentSamples.length) return;
  currentIndex = idx;
  unsavedChanges = false;
  selectEpoch(1990, false);
  const sample = currentSamples[currentIndex];

  document.getElementById('currentSampleBadge').textContent = sample.anon_id;
  document.getElementById('currentCoordTag').textContent = `Lat: ${sample.lat.toFixed(5)}, Lon: ${sample.lon.toFixed(5)}`;
  updateNavigationUI();

  // Update Main Map Marker and Target Cell
  if (markerLayer) map.removeLayer(markerLayer);
  if (polygonLayer) map.removeLayer(polygonLayer);

  markerLayer = L.circleMarker([sample.lat, sample.lon], {
    radius: 4,
    color: '#38bdf8',
    fillColor: '#0284c7',
    fillOpacity: 1
  }).addTo(map);

  if (sample.polygon && sample.polygon.length > 0) {
    polygonLayer = L.polygon(sample.polygon, {
      color: '#facc15',
      weight: 3,
      fillColor: '#fef08a',
      fillOpacity: 0.25
    }).addTo(map);
    zoomToCell();
  } else {
    map.setView([sample.lat, sample.lon], 17);
  }

  // Load sample annotations
  try {
    const res = await fetch(`/api/annotation/${currentDataset}/${sample.anon_id}`);
    currentSampleData = await res.json();
    if (!currentSampleData.epochs) currentSampleData.epochs = {};
    updateFormView();
    updateTrajectoryAssistant();
  } catch (err) {
    console.error('Error loading annotation:', err);
    currentSampleData = { epochs: {} };
    updateFormView();
    updateTrajectoryAssistant();
  }

  updateMapHistoricalLayer();
  if (isMultiEpochView) updateMultiEpochSubmaps();
  renderSampleList();
}

function zoomToCell() {
  multiEpochZoom = 17;
  if (polygonLayer) {
    map.fitBounds(polygonLayer.getBounds(), { maxZoom: 17, padding: [60, 60] });
  } else {
    const sample = currentSamples[currentIndex];
    if (sample) map.setView([sample.lat, sample.lon], 17);
  }
  if (isMultiEpochView) updateMultiEpochSubmaps();
}

function zoomToNeighborhood() {
  multiEpochZoom = 14;
  const sample = currentSamples[currentIndex];
  if (sample) map.setView([sample.lat, sample.lon], 14);
  if (isMultiEpochView) updateMultiEpochSubmaps();
}

function updateMapHistoricalLayer() {
  const mode = document.querySelector('input[name="layerMode"]:checked').value;
  const pill = document.getElementById('historicalPill');
  const pillText = document.getElementById('historicalPillText');

  if (landsatLayer) map.removeLayer(landsatLayer);
  if (currentBaseLayer) map.removeLayer(currentBaseLayer);

  if (mode === 'landsat') {
    const imgInfo = verifiedImageryConfig[currentEpoch];
    if (imgInfo && imgInfo.tile_url) {
      landsatLayer = L.tileLayer(imgInfo.tile_url, {
        maxNativeZoom: 14,
        maxZoom: 18,
        className: 'landsat-crisp-tile',
        attribution: 'USGS/NASA Landsat'
      }).addTo(map);
      pill.className = 'historical-pill verified';
      pillText.innerHTML = `<strong>Verified ${imgInfo.sensor}:</strong> ${imgInfo.acquisition_date}`;
      pill.style.display = 'flex';
      syncImageryMetadataForLayer('landsat', imgInfo);
    } else {
      currentBaseLayer = osmLayer.addTo(map);
      pill.className = 'historical-pill context';
      pillText.innerHTML = `Historical Landsat not mapped for ${currentEpoch}`;
      pill.style.display = 'flex';
    }
  } else if (mode === 'wayback2020') {
    if (currentEpoch !== 2020) {
      if (unsavedChanges && !confirm('VHR 2020-12-16 is valid for Epoch 2020 only. Discard unsaved edits and switch to Epoch 2020?')) {
        const landsatRadio = document.querySelector('input[name="layerMode"][value="landsat"]');
        if (landsatRadio) landsatRadio.checked = true;
        return updateMapHistoricalLayer();
      }
      selectEpoch(2020);
      return;
    }
    if (isMultiEpochView) toggleMultiEpochView();
    currentBaseLayer = wayback2020Layer.addTo(map);
    pill.className = 'historical-pill verified';
    pillText.innerHTML = '<strong>Historical VHR (2020-12-16):</strong> Sub-meter Epoch 2020 (auto-filled other_vhr)';
    pill.style.display = 'flex';
    syncImageryMetadataForLayer('wayback2020', null);
  } else if (mode === 'esri') {
    currentBaseLayer = esriLayer.addTo(map);
    pill.className = 'historical-pill context';
    pillText.innerHTML = '<strong>Modern Satellite:</strong> Spatial context only (NOT historical)';
    pill.style.display = 'flex';
  } else {
    currentBaseLayer = osmLayer.addTo(map);
    pill.className = 'historical-pill context';
    pillText.innerHTML = '<strong>OSM Streets:</strong> Reference context';
    pill.style.display = 'flex';
  }

  if (polygonLayer) polygonLayer.bringToFront();
  if (markerLayer) markerLayer.bringToFront();
}

function getPreviousSavedEpochFallback(targetEpoch, epochsMap) {
  if (!epochsMap) return null;
  const earlierEpochs = [1990, 2000, 2010, 2020].filter(ep => ep < targetEpoch).reverse();
  for (const prevEp of earlierEpochs) {
    const prevData = epochsMap[String(prevEp)];
    if (prevData && prevData.status === 'done' && prevData.dominant_class) {
      return { epoch: prevEp, data: prevData };
    }
  }
  return null;
}

function updateFormView() {
  document.getElementById('epochTitleDisplay').textContent = `Epoch ${currentEpoch} Annotation`;
  const epKey = String(currentEpoch);
  const data = (currentSampleData.epochs && currentSampleData.epochs[epKey]) || {};
  const isSaved = Boolean(data.status);
  const fallback = isSaved ? null : getPreviousSavedEpochFallback(currentEpoch, currentSampleData.epochs);
  const seed = isSaved ? data : (fallback ? fallback.data : {});
  const imgInfo = verifiedImageryConfig[currentEpoch];

  const statusBadge = document.getElementById('epochStatusTag');
  if (isSaved) {
    statusBadge.textContent = `Status: ${data.status}`;
    statusBadge.className = 'status-badge saved';
  } else if (fallback) {
    statusBadge.textContent = `Defaulted from ${fallback.epoch} (Unsaved)`;
    statusBadge.className = 'status-badge unsaved';
  } else {
    statusBadge.textContent = 'Unsaved';
    statusBadge.className = 'status-badge empty';
  }

  document.getElementById('statusSelect').value = data.status || 'done';
  document.getElementById('statusSelect').dispatchEvent(new Event('change'));

  document.getElementById('dominantClassSelect').value = seed.dominant_class || '';
  document.getElementById('shareSelect').value = seed.dominant_share_3bins || '>=75';
  document.getElementById('secondClassSelect').value = seed.second_class || 'none';

  const activeMode = document.querySelector('input[name="layerMode"]:checked');
  const isWayback2020 = (currentEpoch === 2020 && activeMode && activeMode.value === 'wayback2020');
  const defaultSource = data.imagery_source || (isWayback2020 ? 'other_vhr' : (seed.imagery_source || (imgInfo ? 'Landsat_context' : 'GEP_historical')));
  const defaultDate = data.imagery_date || (isWayback2020 ? '2020-12-16' : (imgInfo ? imgInfo.acquisition_date : `${currentEpoch}-03-15`));
  let defaultConf = data.confidence_1to3;
  if (!defaultConf) {
    if (seed.confidence_1to3) {
      const prevConf = parseInt(seed.confidence_1to3) || 2;
      defaultConf = defaultSource === 'Landsat_context' ? Math.min(prevConf, 2) : prevConf;
    } else {
      defaultConf = defaultSource === 'Landsat_context' ? '2' : '3';
    }
  }

  document.getElementById('confidenceSelect').value = String(defaultConf);
  document.getElementById('imagerySourceSelect').value = defaultSource;
  document.getElementById('imageryDateInput').value = defaultDate;
  document.getElementById('notesInput').value = seed.notes || '';

  syncQuickChipHighlights();
  hideFeedback();
}

function updateTrajectoryAssistant() {
  const body = document.getElementById('trajectoryBody');
  const alertBadge = document.getElementById('transitionAlertBadge');
  body.innerHTML = '';

  const epochs = [1990, 2000, 2010, 2020];
  const classesRecorded = [];

  epochs.forEach(ep => {
    const epData = (currentSampleData.epochs && currentSampleData.epochs[String(ep)]) || null;
    const row = document.createElement('div');
    row.className = 'trajectory-row';
    if (epData && epData.dominant_class) {
      classesRecorded.push(epData.dominant_class);
      row.innerHTML = `
        <span><strong>${ep}:</strong> ${epData.dominant_class} (${epData.dominant_share_3bins || 'N/A'})</span>
        <span style="color:#86efac;">conf: ${epData.confidence_1to3}/3</span>
      `;
    } else {
      row.innerHTML = `<span><strong>${ep}:</strong> <em style="color:#64748b;">Not annotated</em></span>`;
    }
    body.appendChild(row);
  });

  const uniqueClasses = new Set(classesRecorded.filter(c => !['unavailable', 'uncertain', 'ambiguous'].includes(c)));
  if (uniqueClasses.size > 1) {
    alertBadge.textContent = 'Transition Detected';
    alertBadge.style.background = '#854d0e';
    alertBadge.style.color = '#fde047';
  } else if (uniqueClasses.size === 1) {
    alertBadge.textContent = 'Stable';
    alertBadge.style.background = '#166534';
    alertBadge.style.color = '#86efac';
  } else {
    alertBadge.textContent = 'Pending';
    alertBadge.style.background = '#334155';
    alertBadge.style.color = '#cbd5e1';
  }
}

function markFormUnsaved() {
  unsavedChanges = true;
  const statusBadge = document.getElementById('epochStatusTag');
  statusBadge.textContent = 'Unsaved Changes';
  statusBadge.className = 'status-badge unsaved';
}

function syncQuickChipHighlights() {
  document.querySelectorAll('.quick-select-btn').forEach(btn => {
    const selectEl = document.getElementById(btn.dataset.target);
    btn.classList.toggle('active', Boolean(selectEl) && selectEl.value === btn.dataset.value);
  });
  const dateVal = document.getElementById('imageryDateInput').value.trim();
  const imgInfo = verifiedImageryConfig[currentEpoch];
  const landsatDate = imgInfo ? imgInfo.acquisition_date : '';
  document.querySelectorAll('.quick-date-btn').forEach(btn => {
    const isVhrBtn = btn.dataset.dateMode === 'vhr2020';
    if (isVhrBtn) {
      btn.style.display = (currentEpoch === 2020) ? 'inline-block' : 'none';
      btn.classList.toggle('active', dateVal === '2020-12-16');
    } else {
      btn.classList.toggle('active', Boolean(landsatDate) && dateVal === landsatDate);
    }
  });
  const notesVal = document.getElementById('notesInput').value;
  document.querySelectorAll('.quick-tag-btn').forEach(btn => {
    btn.classList.toggle('active', notesVal.includes(btn.dataset.tag));
  });
}

function syncImageryMetadataForLayer(layerMode, imgInfo) {
  const existing = (currentSampleData.epochs && currentSampleData.epochs[String(currentEpoch)]) || {};
  if (existing.status) return;
  const srcEl = document.getElementById('imagerySourceSelect');
  const dateEl = document.getElementById('imageryDateInput');
  const confEl = document.getElementById('confidenceSelect');
  if (layerMode === 'wayback2020' && currentEpoch === 2020) {
    if (srcEl.value === 'Landsat_context' || srcEl.value === 'other_vhr') {
      srcEl.value = 'other_vhr';
      dateEl.value = '2020-12-16';
      confEl.value = '3';
    }
  } else if (layerMode === 'landsat' && imgInfo) {
    if (srcEl.value === 'other_vhr' && dateEl.value === '2020-12-16') {
      srcEl.value = 'Landsat_context';
      dateEl.value = imgInfo.acquisition_date;
      if (parseInt(confEl.value) > 2) confEl.value = '2';
    }
  }
  syncQuickChipHighlights();
}

async function saveCurrentEpoch(copyToEmptyEpochs = false) {
  const sample = currentSamples[currentIndex];
  if (!sample) return;

  const epKey = String(currentEpoch);
  const status = document.getElementById('statusSelect').value;
  const domClass = document.getElementById('dominantClassSelect').value;
  const share = document.getElementById('shareSelect').value;
  const secondClass = document.getElementById('secondClassSelect').value;
  const conf = parseInt(document.getElementById('confidenceSelect').value) || 2;
  const source = document.getElementById('imagerySourceSelect').value;
  const imgDate = document.getElementById('imageryDateInput').value.trim();
  const notes = document.getElementById('notesInput').value.trim();

  if (status === 'done') {
    if (!domClass) {
      showFeedback(`Epoch ${currentEpoch}: Please select a Dominant Class before saving.`, 'error');
      document.getElementById('dominantClassSelect').focus();
      return;
    }
    if (source === 'Landsat_context' && conf > 2) {
      showFeedback(`Epoch ${currentEpoch}: Protocol rule: with 'Landsat_context', confidence must be at most 2.`, 'error');
      document.getElementById('confidenceSelect').focus();
      return;
    }
    if ((domClass === 'other' || domClass === 'ambiguous') && !notes) {
      showFeedback(`Epoch ${currentEpoch}: Notes are mandatory when dominant_class is '${domClass}'.`, 'error');
      document.getElementById('notesInput').focus();
      return;
    }
    if (secondClass && secondClass !== 'none' && secondClass === domClass) {
      showFeedback(`Epoch ${currentEpoch}: Secondary Class cannot be identical to Dominant Class.`, 'error');
      document.getElementById('secondClassSelect').focus();
      return;
    }
    if (!imgDate) {
      showFeedback(`Epoch ${currentEpoch}: Acquisition Date (YYYY-MM-DD) is required.`, 'error');
      document.getElementById('imageryDateInput').focus();
      return;
    }
  }

  const payload = {
    status: status,
    dominant_class: domClass,
    dominant_share_3bins: share,
    second_class: secondClass,
    confidence_1to3: conf,
    imagery_source: source,
    imagery_date: imgDate,
    notes: notes
  };

  const epochsToSave = { [epKey]: payload };
  if (copyToEmptyEpochs && status === 'done') {
    [1990, 2000, 2010, 2020].forEach(ep => {
      const k = String(ep);
      if (ep === currentEpoch) return;
      const existing = (currentSampleData.epochs && currentSampleData.epochs[k]) || {};
      if (existing.status === 'done' || existing.status === 'unavailable') return;
      const epImg = verifiedImageryConfig[ep];
      epochsToSave[k] = {
        status: 'done',
        dominant_class: domClass,
        dominant_share_3bins: share,
        second_class: secondClass,
        confidence_1to3: Math.min(conf, 2),
        imagery_source: epImg ? 'Landsat_context' : 'GEP_historical',
        imagery_date: epImg ? epImg.acquisition_date : `${ep}-03-15`,
        notes: notes
      };
    });
  }

  const savePayload = { epochs: epochsToSave };

  try {
    const res = await fetch(`/api/annotation/${currentDataset}/${sample.anon_id}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(savePayload)
    });
    const result = await res.json();

    if (!res.ok) {
      let errorMessages = [];
      if (result.errors) {
        // First look for errors on the epoch being validated
        if (result.errors[epKey] && Array.isArray(result.errors[epKey].errors) && result.errors[epKey].errors.length > 0) {
          errorMessages.push(...result.errors[epKey].errors);
        } else {
          for (const [ep, report] of Object.entries(result.errors)) {
            if (report && Array.isArray(report.errors) && report.errors.length > 0) {
              errorMessages.push(...report.errors);
            }
          }
        }
      }
      if (errorMessages.length === 0) {
        errorMessages = [result.error || `Epoch ${currentEpoch}: Validation failed. Please verify required fields.`];
      }
      showFeedback(errorMessages.join('<br>'), 'error');
      return;
    }

    // Merge saved epoch into in-memory sample data
    if (result.epochs) {
      currentSampleData.epochs = result.epochs;
    } else {
      currentSampleData.epochs[epKey] = payload;
    }

    unsavedChanges = false;
    const savedEpoch = currentEpoch;
    const savedCount = Object.keys(epochsToSave).length;
    const nextEpoch = (!copyToEmptyEpochs) ? NEXT_EPOCH_CHAIN[savedEpoch] : null;
    if (nextEpoch) {
      selectEpoch(nextEpoch);
      showFeedback(`Epoch ${savedEpoch} saved! Opened Epoch ${nextEpoch}.`, 'success');
    } else {
      updateFormView();
      showFeedback(savedCount > 1 ? `Saved ${savedCount} epochs (${Object.keys(epochsToSave).join(', ')})!` : `Epoch ${savedEpoch} saved successfully!`, 'success');
    }
    updateTrajectoryAssistant();

    const doneEpochs = Object.values(currentSampleData.epochs).filter(e => e.status === 'done' || e.status === 'unavailable').length;
    sample.done_epochs = doneEpochs;
    sample.status = (doneEpochs === 4) ? 'completed' : (doneEpochs > 0 ? 'in_progress' : 'unlabeled');

    updateProgressStats();
    renderSampleList();
    updateNavigationUI();

  } catch (err) {
    console.error('Save failed:', err);
    showFeedback(`Epoch ${currentEpoch}: Network or server error while saving.`, 'error');
  }
}

const NEXT_EPOCH_CHAIN = { 1990: 2000, 2000: 2010, 2010: 2020 };

function selectEpoch(targetEp, refresh = true) {
  if (!targetEp || (refresh && targetEp === currentEpoch)) return;
  document.querySelectorAll('.epoch-tab').forEach(t => {
    t.classList.toggle('active', parseInt(t.dataset.epoch) === targetEp);
  });
  currentEpoch = targetEp;
  const activeMode = document.querySelector('input[name="layerMode"]:checked');
  if (targetEp !== 2020 && activeMode && activeMode.value === 'wayback2020') {
    const landsatRadio = document.querySelector('input[name="layerMode"][value="landsat"]');
    if (landsatRadio) landsatRadio.checked = true;
  }
  if (refresh) {
    updateFormView();
    updateMapHistoricalLayer();
  }
}

function navigateSample(step) {
  if (unsavedChanges && !confirm('You have unsaved changes. Discard and navigate?')) return;
  const nextIdx = getAdjacentSampleIndex(step);
  if (nextIdx !== -1) {
    selectSample(nextIdx);
  }
}

function updateProgressStats() {
  const total = currentSamples.length;
  const completed = currentSamples.filter(s => s.status === 'completed').length;
  const pct = total > 0 ? Math.round((completed / total) * 100) : 0;

  document.getElementById('progressText').textContent = `${completed} / ${total} (${pct}%)`;
  document.getElementById('progressBar').style.width = `${pct}%`;
}

// Multi-Epoch Comparison Workspace
function toggleMultiEpochView() {
  isMultiEpochView = !isMultiEpochView;
  const mapContainer = document.getElementById('mapContainer');
  const multiContainer = document.getElementById('multiEpochContainer');
  const btn = document.getElementById('toggleCompareBtn');

  if (isMultiEpochView) {
    mapContainer.style.display = 'none';
    multiContainer.style.display = 'grid';
    btn.innerHTML = '<i class="fa-solid fa-map"></i> Single Map View';
    btn.className = 'btn btn-primary';
    initMultiEpochSubmaps();
  } else {
    multiContainer.style.display = 'none';
    mapContainer.style.display = 'flex';
    btn.innerHTML = '<i class="fa-solid fa-table-cells-large"></i> Multi-Epoch View';
    btn.className = 'btn btn-outline';
    map.invalidateSize();
  }
}

function syncMultiEpochPanel(ep, sample) {
  const elId = `map${ep}`;
  if (!subMaps[ep]) {
    const subMap = L.map(elId, { zoomControl: false }).setView([sample.lat, sample.lon], multiEpochZoom);
    const imgInfo = verifiedImageryConfig[ep];
    if (imgInfo && imgInfo.tile_url) {
      L.tileLayer(imgInfo.tile_url, {
        maxNativeZoom: 14,
        maxZoom: 18,
        className: 'landsat-crisp-tile'
      }).addTo(subMap);
    } else {
      osmLayer.addTo(subMap);
    }
    subMaps[ep] = subMap;
  }
  const subMap = subMaps[ep];
  if (subPolygons[ep]) {
    subMap.removeLayer(subPolygons[ep]);
    subPolygons[ep] = null;
  }
  if (sample.polygon && sample.polygon.length > 0) {
    subPolygons[ep] = L.polygon(sample.polygon, {
      color: '#facc15', weight: 2, fillColor: '#fef08a', fillOpacity: 0.2
    }).addTo(subMap);
  }
  subMap.invalidateSize();
  subMap.setView([sample.lat, sample.lon], multiEpochZoom);
}

function initMultiEpochSubmaps() {
  const sample = currentSamples[currentIndex];
  if (!sample) return;
  requestAnimationFrame(() => {
    [1990, 2000, 2010, 2020].forEach(ep => syncMultiEpochPanel(ep, sample));
  });
}

function updateMultiEpochSubmaps() {
  const sample = currentSamples[currentIndex];
  if (!sample) return;
  [1990, 2000, 2010, 2020].forEach(ep => {
    if (subMaps[ep]) syncMultiEpochPanel(ep, sample);
  });
}

// Quality Control Modal
async function openQcModal() {
  document.getElementById('qcModal').style.display = 'flex';
  const body = document.getElementById('qcModalBody');
  body.innerHTML = '<p>Loading Quality-Control Analytics...</p>';

  try {
    const res = await fetch(`/api/qc?dataset=${currentDataset}`);
    const qc = await res.json();
    body.innerHTML = `
      <div class="qc-grid">
        <div class="qc-card"><div class="number">${qc.total_samples}</div><div class="label">Total Samples</div></div>
        <div class="qc-card"><div class="number" style="color:#22c55e;">${qc.completed_samples}</div><div class="label">Fully Completed</div></div>
        <div class="qc-card"><div class="number" style="color:#eab308;">${qc.in_progress_samples}</div><div class="label">In Progress</div></div>
        <div class="qc-card"><div class="number" style="color:#94a3b8;">${qc.unlabeled_samples}</div><div class="label">Unlabeled</div></div>
        <div class="qc-card"><div class="number" style="color:#f97316;">${qc.low_confidence_count}</div><div class="label">Weak Confidence (1)</div></div>
        <div class="qc-card"><div class="number" style="color:#ef4444;">${qc.unavailable_count}</div><div class="label">Unavailable Imagery</div></div>
      </div>

      <h4 style="margin-top:10px; font-size:0.85rem; color:#38bdf8;">Epoch Progress Breakdown</h4>
      <table class="epoch-table">
        <thead>
          <tr><th>Epoch</th><th>Done</th><th>Unavailable</th><th>Skipped</th><th>Unlabeled</th></tr>
        </thead>
        <tbody>
          ${[1990, 2000, 2010, 2020].map(ep => `
            <tr>
              <td><strong>${ep}</strong></td>
              <td style="color:#86efac;">${qc.epoch_progress[String(ep)].done}</td>
              <td style="color:#fca5a5;">${qc.epoch_progress[String(ep)].unavailable}</td>
              <td>${qc.epoch_progress[String(ep)].skipped}</td>
              <td>${qc.epoch_progress[String(ep)].unlabeled}</td>
            </tr>
          `).join('')}
        </tbody>
      </table>
    `;
  } catch (err) {
    body.innerHTML = '<p style="color:#ef4444;">Failed to calculate QC analytics.</p>';
  }
}

function closeQcModal() {
  document.getElementById('qcModal').style.display = 'none';
}

async function exportDatasetCSV() {
  try {
    const res = await fetch(`/api/export/${currentDataset}`, { method: 'POST' });
    const result = await res.json();
    if (res.ok) {
      alert(`Export Successful!\nSaved to: ${result.export_path}\nCompleted: ${result.summary.fully_labeled}/${result.summary.total_samples}`);
    } else {
      alert(`Export failed: ${result.error || 'Unknown error'}`);
    }
  } catch (err) {
    alert(`Export error: ${err.message}`);
  }
}

function showFeedback(msg, type) {
  const box = document.getElementById('validationFeedback');
  box.className = `feedback-box ${type}`;
  box.innerHTML = msg;
  box.style.display = 'block';
}

function hideFeedback() {
  const box = document.getElementById('validationFeedback');
  box.className = 'feedback-box';
  box.style.display = 'none';
  box.innerHTML = '';
}
