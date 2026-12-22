FROM python:3.11-slim
WORKDIR /srv
# libgl1/libglib are needed by the OCR dependency (opencv)
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini .
RUN useradd -m app && mkdir /data && chown app /data
USER app
# keep downloaded retrieval models in the data volume so a recreated container does not fetch them again
ENV DATA_DIR=/data FASTEMBED_CACHE_PATH=/data/models
EXPOSE 8000
# the app writes its own request log (path only); uvicorn's would also record query strings, which carry single sign-on codes
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
