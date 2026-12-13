"""HTTP service around the NER model, for the Django backend to call.

    uvicorn wen_nlp.service:app --host 0.0.0.0 --port 8001

The model is loaded ONCE, when the service starts (see the README: never per request).
The backend (wen_web/services/nlp.py, WEN_NLP_BACKEND=http) sends {"text": "..."} to
POST /predict and gets LandmarkNERPredictor.predict() back unchanged.

This service has no login. Never publish its port: only the backend should reach it.
"""

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel, Field

from .ner_inference import LandmarkNERPredictor

SCRIPT_PATH = Path(__file__).parent
MODEL_DEFAULT_DIR = Path(SCRIPT_PATH, "models/landmark-ner")
MODELS_DIR = os.environ.get("WEN_NER_MODEL_DIR", str(MODEL_DEFAULT_DIR))
MAX_CHARS = 1000  # same limit as the backend's description field


class PredictRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_CHARS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.predictor = LandmarkNERPredictor(MODELS_DIR)
    app.state.lock = (
        threading.Lock()
    )  # one prediction at a time: simple and safe on a small machine
    yield


app = FastAPI(title="Wen NER service", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}  # only answers once the model has loaded


@app.post("/predict")
def predict(request: PredictRequest) -> dict:
    with app.state.lock:
        return app.state.predictor.predict(request.text)
