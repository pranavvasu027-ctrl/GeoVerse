FROM python:3.11-slim

# Install g++ for Model 3 C++17 routing engine and libgomp1 for OpenMP (XGBoost / scikit-learn)
RUN apt-get update && apt-get install -y --no-install-recommends g++ libgomp1 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Model 2 + Model 1 Python dependencies
COPY models/model-2-property-valuation/requirements.txt /app/models/model-2-property-valuation/requirements.txt
RUN pip install --no-cache-dir -r /app/models/model-2-property-valuation/requirements.txt requests>=2.31.0

# Copy Model 3 and compile its C++17 routing engine natively for Linux
COPY models/model-3-smart-root-optimizer /app/models/model-3-smart-root-optimizer
RUN cd /app/models/model-3-smart-root-optimizer && \
    g++ -O3 -std=c++17 src/main.cpp src/Graph.cpp -I src -o RouteOptimizer_Web && \
    chmod +x RouteOptimizer_Web

# Copy Model 1 (pilot LULC surface, ml bridge, labeling_app) and Model 2
COPY models/model-1-lulc-urban-growth /app/models/model-1-lulc-urban-growth
COPY models/model-2-property-valuation /app/models/model-2-property-valuation
COPY geoverse_app.py /app/geoverse_app.py

# Pre-build Model 2 checkpoint and Model 1 LULC surface cache for instant startup
WORKDIR /app
ENV PYTHONPATH=/app/models/model-2-property-valuation/src:/app/models/model-1-lulc-urban-growth:/app/models/model-3-smart-root-optimizer
ENV PYTHONUNBUFFERED=1
RUN python -c "import sys; sys.path.insert(0, 'models/model-2-property-valuation/src'); from valuation_model import PropertyValuationModel; m = PropertyValuationModel(); print('Built M2:', m.active_model_name, m.metrics)"
RUN python -c "import sys; sys.path.insert(0, 'models/model-1-lulc-urban-growth'); from ml.lulc_bridge import build_or_load_lulc_surface; df = build_or_load_lulc_surface(); print('Built M1 surface:', df.shape)"

EXPOSE 8000

# Single Gunicorn worker with 4 threads preserves in-memory retrain/cache state across requests
CMD ["sh", "-c", "gunicorn --chdir /app --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 4 --timeout 120 geoverse_app:app"]
