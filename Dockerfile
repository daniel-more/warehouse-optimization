FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    WAREHOUSE_DATA_DIR=/app/storage WAREHOUSE_REFERENCE_DIR=/app/reference \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
WORKDIR /app
RUN groupadd -g 10001 warehouse && useradd -u 10001 -g warehouse -m warehouse \
    && mkdir -p /app/storage /app/reference /app/guest_data \
    && chown -R warehouse:warehouse /app/storage /app/reference /app/guest_data
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir ".[app]"
USER warehouse
EXPOSE 8000
CMD ["python","-m","uvicorn","warehouse_app.api.main:app","--host","0.0.0.0","--port","8000"]
