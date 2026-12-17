"""The NER service loads the ONNX model when the folder has one (skipped without fastapi/onnxruntime)."""
import importlib.util
import tempfile
from pathlib import Path
from unittest import TestCase, mock, skipUnless

HAS_DEPS = all(importlib.util.find_spec(m) for m in ("fastapi", "httpx", "onnx", "onnxruntime", "tokenizers"))


@skipUnless(HAS_DEPS, "fastapi / httpx / onnx / onnxruntime / tokenizers not installed")
class OnnxServiceTests(TestCase):
    def test_predict_with_the_onnx_model(self):
        from fastapi.testclient import TestClient

        from wen_nlp import service
        from wen_nlp.ner_inference_onnx import OnnxLandmarkNERPredictor
        from wen_nlp.test_ner_inference_onnx import build_model

        with tempfile.TemporaryDirectory() as folder:
            build_model(Path(folder))
            with mock.patch.object(service, "MODELS_DIR", folder), TestClient(service.app) as client:
                self.assertIsInstance(service.app.state.predictor, OnnxLandmarkNERPredictor)
                self.assertEqual(client.get("/health").json(), {"status": "ok"})
                body = client.post("/predict", json={"text": "ana 7ad Spinneys"}).json()
        self.assertEqual(body["landmarks"], [{"text": "Spinneys", "start_token": 2, "end_token": 3}])
        self.assertEqual(body["tags"], ["O", "O", "B-LANDMARK"])

    def test_empty_text_is_refused(self):
        from fastapi.testclient import TestClient

        from wen_nlp import service
        from wen_nlp.test_ner_inference_onnx import build_model

        with tempfile.TemporaryDirectory() as folder:
            build_model(Path(folder))
            with mock.patch.object(service, "MODELS_DIR", folder), TestClient(service.app) as client:
                self.assertEqual(client.post("/predict", json={"text": ""}).status_code, 422)
