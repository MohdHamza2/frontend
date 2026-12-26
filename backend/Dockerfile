FROM python:3.11-slim
WORKDIR /srv
# libgl1/libglib are needed by the OCR dependency (opencv). The fonts are for PDFs that do not embed theirs (Helvetica, Times,
# Courier): without any, pages render in a fallback face, which changes previews and what the layout model makes of a page.
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 fonts-liberation && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-docling.txt requirements-audio.txt ./
# WITH_DOCLING=1 adds the layout and table models for PDF tables without ruling lines (PDF_TABLES=docling); about 2.2 GB more
ARG WITH_DOCLING=0
# WITH_AUDIO=1 adds transcription of audio and video files (faster-whisper); about 0.3 GB more, and the model downloads to /data on first use
ARG WITH_AUDIO=0
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$WITH_DOCLING" = "1" ]; then pip install --no-cache-dir -r requirements-docling.txt; fi \
    && if [ "$WITH_AUDIO" = "1" ]; then pip install --no-cache-dir -r requirements-audio.txt; fi
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini .
RUN useradd -m app && mkdir /data && chown app /data
USER app
# keep downloaded retrieval models in the data volume so a recreated container does not fetch them again
ENV DATA_DIR=/data FASTEMBED_CACHE_PATH=/data/models HF_HOME=/data/models/hf
EXPOSE 8000
# the app writes its own request log (path only); uvicorn's would also record query strings, which carry single sign-on codes
# idle connections are kept longer than the proxy keeps them (deploy/Caddyfile: 30 s), so the proxy never sends a request down one this side has just closed
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-keep-alive", "75"]
