FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1
COPY requirements.txt .
RUN pip install --no-cache-dir torch==2.7.1 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 fleet
COPY *.py ./
COPY dashboard.html ./
USER fleet
CMD ["uvicorn", "service:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
