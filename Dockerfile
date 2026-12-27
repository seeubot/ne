FROM python:3.11-slim

WORKDIR /app

# curl + ca-certificates: used by healthcheck and TLS on outbound fetches
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

ENV PORT=8000
EXPOSE 8000

# Koyeb injects PORT; default 8000 for local runs
CMD ["sh", "-c", "python app.py --serve --host 0.0.0.0 --port ${PORT}"]
