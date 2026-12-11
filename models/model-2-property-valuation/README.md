# Model 2: Property Valuation & Urban Spatial Analytics

## 1. Overview
Model 2 is the primary **GeoVerse Pune Property Price Prediction & Spatial Analytics** application. It predicts property prices, 95% confidence intervals, feature attributions, and infrastructure what-if scenario impacts across Pune micro-markets by combining:
1. **Real geospatial indicator layers** (distances to Metro stations, major highways, IT parks, and OpenStreetMap Points of Interest).
2. **Model 3 multimodal transit accessibility integration** (live REST / in-process travel times to Pune employment and interchange hubs + composite transit score).
3. **Trend-decomposed ML valuation pipeline** (chronological benchmarking of Random Forest, XGBoost, and Trend-Decomposed Ridge + XGBoost with TreeSHAP feature drivers).
4. **Interactive Web Dashboard & Real-CSV Swap** (Leaflet map appraisal, scenario simulator, model benchmark table, and `/api/v1/retrain` CSV uploader).

---

## 2. Directory Layout
```
models/model-2-property-valuation/
├── README.md
├── requirements.txt
├── src/
│   ├── real_geo_data.py        # Verified WGS-84 coordinates for localities, metro, IT hubs, highways
│   ├── data_processing.py      # Dataset builder, real CSV ingestion, and Model 3 transit enrichment
│   ├── valuation_model.py      # Trend-decomposed Ridge+XGBoost / RF benchmark, TreeSHAP, scenarios
│   ├── api.py                  # Flask REST API microservice & interactive Web UI host
│   └── accessibility_client.py # Client bridge querying Model 3 transit travel times
├── templates/
│   └── index.html              # Interactive Pune Property Price Prediction web dashboard
├── static/
│   ├── app.js                  # Leaflet map, valuation UI, TreeSHAP bars, scenario & CSV handlers
│   └── style.css               # Dashboard styles
├── data/
│   ├── raw/
│   │   └── localities_real.csv # Verified Pune locality metrics & infrastructure scores
│   ├── processed/
│   │   └── master_training_data.csv # Master feature table for ML training (1,260 rows)
│   └── model_checkpoint.joblib # Serialized model checkpoint & validation metrics
├── reports/
│   └── MODEL_2_PROGRESS_AUDIT.md # Historical baseline audit report
└── tests/
    └── test_model2.py          # Automated test suite (unit, API, UI, real-CSV, and integration tests)
```

---

## 3. Installation & Usage

### Setup
```bash
cd models/model-2-property-valuation
pip install -r requirements.txt
```

### Build / Regenerate Datasets
```bash
python src/data_processing.py
```
This produces:
- `data/raw/localities_real.csv` (Real coordinates, Haversine distances, POI counts, infrastructure score)
- `data/raw/property_history_synthetic.csv` (Documented synthetic micro-market growth)
- `data/processed/properties_synthetic.csv` (Property records)
- `data/processed/master_training_data.csv` (Time-consistent master dataset for model training)

### Run Web Dashboard & API Microservice
```bash
python src/api.py
```
Starts the interactive Web UI and Flask REST service on `http://127.0.0.1:5001` (configurable via `PORT` and `MODEL3_SERVICE_URL`).

### Run Tests
```bash
pytest tests/test_model2.py -v
```

---

## 4. API Endpoints Specification

| Method | Endpoint | Description | Status |
| :--- | :--- | :--- | :---: |
| `GET` | `/` | Interactive Pune Property Valuation Web Dashboard (Leaflet + TreeSHAP + Simulator) | Verified |
| `GET` | `/api/v1/health` | Health check, model version, active model, and holdout evaluation metrics | Verified |
| `GET` | `/api/v1/localities` | List verified Pune micro-markets, geospatial anchors, and Model 3 transit scores | Verified |
| `GET` | `/api/v1/benchmark` | Chronological holdout comparison (RF, XGBoost, Trend+XGBoost) & global importances | Verified |
| `GET` | `/api/v1/hotspots` | Future appreciation ranking across all 10 Pune micro-markets | Verified |
| `POST` | `/api/v1/predict` | Predict property valuation with 95% CI, Model 3 transit context & feature drivers | Verified |
| `POST` | `/api/v1/compare-scenarios` | Evaluate what-if scenarios (e.g. Metro extension, renovation, area expansion) | Verified |
| `POST` | `/api/v1/retrain` | Upload a real Pune transaction CSV to retrain/benchmark or reset to built-in data | Verified |

### Prediction Target & Units
- **Primary Target:** `price` (Total property valuation in Indian Rupees, INR, ₹).
- **Secondary Target:** `price_per_sqft` (Price per square foot, ₹/sq.ft.).
- **Evaluation Strategy:** Strict chronological split (Train: years $\le 2023$, Test: year $2024$) to prevent future lookahead leakage.

---

## 5. Data Provenance & Ethics Specification

This section exists so nobody (including you, a reviewer, or a future contributor) mistakes synthetic data for real transaction records.

### ✅ REAL DATA

| Field | Source | Notes |
|---|---|---|
| `latitude`, `longitude` (locality centroids) | Publicly known locality center coordinates | `src/real_geo_data.py` |
| `distance_to_metro_km` | Haversine calc vs real Pune Metro station coordinates | Computed, not estimated |
| `distance_to_highway_km` | Haversine calc vs real highway reference points | Computed, not estimated |
| `distance_to_it_hub_km` | Haversine calc vs real IT park coordinates (Hinjawadi IT Park, EON Kharadi, Magarpatta) | Computed, not estimated |
| `schools_nearby`, `hospitals_nearby`, `commercial_density` | OpenStreetMap Overpass API (live query attempted first) | **Falls back to a static snapshot table (`FALLBACK_POI_COUNTS` in `data_processing.py`) if no network is available.** That fallback table was derived from a one-time manual Overpass query, not invented. Check `poi_data_source` column in `localities_real.csv` to see which was used for your run. |

### ⚠️ SYNTHETIC DATA (documented formulas, not random noise)

| Field | How it's generated | Why it's not "real" |
|---|---|---|
| `infrastructure_score` | Fixed weighted formula over the REAL fields above (see `compute_infrastructure_score()`) | No standardized public "infrastructure score" metric exists for Indian localities |
| `avg_price_per_sqft` / `price` | Seeded from **directional, publicly-reported broad price ranges** for Pune micro-markets (2019 baseline), then grown using a rate driven by each locality's real `infrastructure_score`, plus small bounded noise | No open, licensed, per-property historical transaction registry exists for Pune |
| `population_growth_pct` | Random within a plausible bounded range (1.0%–4.5%/yr) | No open ward-level annual growth series was integrated in this version |
| `new_projects_count` | Poisson-distributed, scaled by infrastructure score | No open real-time "new projects" registry integrated in this version |
| `property_age_years`, `bedrooms`, `area_sqft` (individual properties) | Randomly distributed within realistic ranges per property type | Individual-property-level open data does not exist publicly |

### Why this design is still meaningful for ML

The synthetic fields are **not random noise disconnected from reality** — price growth is deliberately driven by real geospatial features (distance to metro/IT hub, POI density). This means ML models will learn genuine, explainable relationships between **real location characteristics** and price/growth outcomes. It also means the pipeline is a drop-in replacement target: swap `properties_synthetic.csv` / `property_history_synthetic.csv` for a real licensed dataset later, and everything downstream keeps working.

### To replace with real data later

Provide a CSV with these exact columns and drop it in `data/raw/`:
```csv
locality_name, year, property_type, area_sqft, bedrooms, property_age_years, price, price_per_sqft
```
Then re-run `src/data_processing.py`'s merge stage (Stage C) instead of Stage B's generator.

### Reproducibility

`RANDOM_SEED = 42` is fixed in `data_processing.py` — re-running the script produces identical synthetic data every time.
