ARG OCR_ENGINE=mock

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY server.py engine.py openapi.json ./
RUN useradd --system --uid 10001 ocrmock
EXPOSE 8080
CMD ["python", "server.py"]

FROM base AS engine-mock
ENV OCR_ENGINE=mock
USER 10001:10001

FROM base AS engine-tesseract
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
         tesseract-ocr tesseract-ocr-eng tesseract-ocr-por ocrmypdf poppler-utils \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pillow==11.1.0
ENV OCR_ENGINE=tesseract
USER 10001:10001

FROM engine-${OCR_ENGINE} AS final
