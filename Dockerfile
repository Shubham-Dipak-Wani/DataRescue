# One image, four services: DR_ROLE selects investigator | repairer | validator | console.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src \
    DR_LOG_STDOUT=1 DR_DATA_DIR=/tmp/dr DR_WORKSPACES=/tmp/dr/workspaces DR_CONTRACTS=/app/knowledge/contracts.yaml
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY knowledge ./knowledge
COPY repo_template ./repo_template
# /workspaces and /data exist in the image owned by app, so the named volumes mounted there start out writable by app
RUN useradd -m app && mkdir -p /tmp/dr /workspaces /data && chown -R app /app /tmp/dr /workspaces /data
USER app
CMD exec python -m datarescue.launch serve --role "${DR_ROLE:-console}" --port "${PORT:-8080}"
