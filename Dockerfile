# Busbar protection console — image builds the dependency-free C++ solver
# library and runs the stdlib-only Python web console.
FROM python:3.11-slim AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ make \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY Makefile ./
COPY include ./include
COPY cpp ./cpp
RUN make lib cli

FROM python:3.11-slim AS runtime

# The runtime only needs the Python standard library; no pip packages.
# libstdc++6 lets the ctypes-loaded C++ solver library / CLI run.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV BUSBAR_HOST=0.0.0.0 \
    BUSBAR_PORT=8080 \
    BUSBAR_DATA_DIR=/data \
    BUSBAR_LIB=/app/build/libbusbar_solver.so \
    PYTHONUNBUFFERED=1

COPY --from=build /src/build/libbusbar_solver.so /app/build/libbusbar_solver.so
COPY --from=build /src/build/busbar-solve       /app/build/busbar-solve
COPY web ./web
COPY scripts ./scripts
COPY samples ./samples

RUN mkdir -p /data && chmod 0777 /data
VOLUME ["/data"]

EXPOSE 8080

HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=5 \
    CMD python3 -c "import json,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/health',timeout=4)); raise SystemExit(0 if d.get('ok') else 1)"

CMD ["python3", "web/server.py"]
