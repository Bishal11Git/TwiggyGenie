FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY twiggy twiggy
COPY data data
COPY static static
ENV PORT=8000 TWIGGY_DB=/data/twiggy.sqlite3
RUN mkdir -p /data && useradd --create-home appuser && chown -R appuser:appuser /data /app
USER appuser
EXPOSE 8000
CMD ["sh","-c","uvicorn twiggy.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
