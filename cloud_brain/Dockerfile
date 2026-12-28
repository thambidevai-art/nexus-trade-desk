FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY cloud_swarm.py .
ENV PORT=8080
CMD ["sh", "-c", "uvicorn cloud_swarm:app --host 0.0.0.0 --port ${PORT:-8080}"]
