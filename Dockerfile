FROM python:3.11-slim

# Install g++ for Model 3 C++17 routing engine and libgomp1 for OpenMP (XGBoost / scikit-learn)
RUN apt-get update && apt-get install -y --no-install-recommends g++ libgomp1 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Model 2 Python dependencies first for layer caching
COPY models/model-2-property-valuation/requirements.txt /app/models/model-2-property-valuation/requirements.txt
RUN pip install --no-cache-dir -r /app/models/model-2-property-valuation/requirements.txt

# Copy Model 3 and compile its C++17 routing engine natively for Linux
COPY models/model-3-smart-root-optimizer /app/models/model-3-smart-root-optimizer
RUN cd /app/models/model-3-smart-root-optimizer && \
    g++ -O3 -std=c++17 src/main.cpp src/Graph.cpp -I src -o RouteOptimizer_Web && \
    chmod +x RouteOptimizer_Web

# Copy Model 2 application, templates, static assets, and datasets
COPY models/model-2-property-valuation /app/models/model-2-property-valuation

# Pre-build and serialize Model 2 checkpoint during image build for instant startup
WORKDIR /app/models/model-2-property-valuation
ENV PYTHONPATH=/app/models/model-2-property-valuation/src
ENV PYTHONUNBUFFERED=1
RUN python -c "import sys; sys.path.insert(0, 'src'); from valuation_model import PropertyValuationModel; m = PropertyValuationModel(); print('Built model:', m.active_model_name, m.metrics)"

EXPOSE 5001

# Single Gunicorn worker with 4 threads preserves in-memory retrain/cache state across requests
CMD ["sh", "-c", "gunicorn --chdir /app/models/model-2-property-valuation/src --bind 0.0.0.0:${PORT:-5001} --workers 1 --threads 4 --timeout 120 api:app"]
