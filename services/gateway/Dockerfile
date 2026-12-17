FROM --platform=linux/amd64 python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Every module and the UI are copied EXPLICITLY (the starter copied only
# main.py; a new module that is not listed here would fail at import time).
COPY main.py admission.py breaker.py ratelimit.py safety.py shared.py telemetry.py tokens.py ./
COPY static/ ./static/
EXPOSE 8000
# ONE uvicorn worker on purpose. The gateway is async and I/O bound, and any
# per-process state you add would be duplicated per worker (the Week 3
# per-worker cache problem again). Scale with more tasks.
# Our admission SlotPool and token buckets ARE that per-process state, so
# this line is now load-bearing: two workers would each admit N requests.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "75"]
