# Torque-tracker verification service: FastAPI + Icarus Verilog + Yosys.
# Debian bookworm ships both `iverilog` and `yosys` packages.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# EDA toolchain + minimal runtime tools.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        iverilog \
        yosys \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python dependencies first for better layer caching.
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Project sources.
COPY rtl /app/rtl
COPY sim /app/sim
COPY app /app/app
COPY synth /app/synth
COPY scripts /app/scripts

# Build outputs are generated at runtime; ensure the mount points exist.
RUN mkdir -p /app/sim/build/scenarios /app/sim/build/traces /app/synth/build

EXPOSE 8000

# `python -m uvicorn` puts WORKDIR (/app) on sys.path so `app.main:app`
# resolves; the API invokes iverilog/vvp/yosys from PATH.
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
