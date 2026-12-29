FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends curl tini && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY services/mcp/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml README.md /package/
COPY agentibrain/ /package/agentibrain/
RUN pip install --no-cache-dir --no-deps /package

COPY services/mcp/app/ /app/services/mcp/app/
COPY services/mcp/__main__.py /app/services/mcp/__main__.py

EXPOSE 8080
# /ping answers "pong" with no key.
HEALTHCHECK --interval=30s --timeout=5s CMD curl -sf http://127.0.0.1:8080/ping || exit 1
ENTRYPOINT ["/usr/bin/tini", "--", "python", "-m", "services.mcp", "--transport", "http", "--port", "8080"]
