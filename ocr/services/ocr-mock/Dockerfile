ARG OCR_ENGINE=mock

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --chmod=0444 server.py engine.py processes.py storage.py observability.py openapi.json ./
RUN useradd --system --uid 10001 ocrmock \
    && mkdir /var/lib/ocr \
    && chown 10001:10001 /var/lib/ocr \
    && chmod 0700 /var/lib/ocr
ENV OCR_MOCK_DATA_DIR=/var/lib/ocr
EXPOSE 8080
CMD ["python", "server.py"]

FROM base AS engine-mock
ENV OCR_ENGINE=mock
USER 10001:10001

FROM base AS engine-tesseract
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
         tesseract-ocr tesseract-ocr-eng tesseract-ocr-por poppler-utils ghostscript \
    && rm -rf /var/lib/apt/lists/*
# O pacote Debian retorna 16.7.0+dfsg1, rejeitado pela checagem de versão.
# Use a mesma versão upstream para manter a prontidão sem alterar a aplicação.
# OCRmyPDF 16.7 usa Pdf.check(), removido no pikepdf 10.
RUN pip install --no-cache-dir ocrmypdf==16.7.0 'pikepdf<10' pillow==11.1.0
ENV OCR_ENGINE=tesseract
USER 10001:10001

# Dependência dos testes de normalização de imagens, inclusive no motor mock.
# O estágio final de execução permanece sem essa dependência no mock.
FROM engine-${OCR_ENGINE} AS tests
USER root
RUN pip install --no-cache-dir pillow==11.1.0
USER 10001:10001

FROM engine-${OCR_ENGINE} AS final
