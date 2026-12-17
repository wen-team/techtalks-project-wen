# NER service image. Build context is techtalks_project_wen/ (see docker-compose.yml, service "nlp").
FROM python:3.12-slim-trixie

WORKDIR /usr/src/app
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Only the ONNX runtime: the model is exported with wen_nlp/onnx_export.py (no torch in this image)
COPY wen_nlp/service_requirements.txt .
RUN pip install --upgrade pip && pip install -r service_requirements.txt

COPY wen_nlp ./wen_nlp

# the model is mounted at /models/landmark-ner, not baked in (see docker-compose.yml)
RUN useradd --create-home --uid 1000 wen && chown -R wen:wen /usr/src/app
USER wen

EXPOSE 8001
CMD ["uvicorn", "wen_nlp.service:app", "--host", "0.0.0.0", "--port", "8001"]