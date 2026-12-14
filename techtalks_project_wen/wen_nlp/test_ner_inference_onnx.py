"""OnnxLandmarkNERPredictor on a tiny hand-made ONNX model (skipped where onnxruntime is not installed)."""
import importlib.util
import json
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless

HAS_ONNX = all(importlib.util.find_spec(m) for m in ("onnx", "onnxruntime", "tokenizers", "numpy"))
VOCAB = ["[CLS]", "[SEP]", "[UNK]", "ana", "7ad", "Spinneys", "b", "Jounieh", "Barbar"]
LANDMARK_WORDS = {"Spinneys": 1, "Barbar": 1}  # these words get B-LANDMARK


def build_model(folder: Path):
    import numpy as np
    import onnx
    from onnx import TensorProto, helper, numpy_helper
    from tokenizers import Tokenizer, models, pre_tokenizers, processors

    # tokenizer: one piece per known word, [CLS] ... [SEP] around it
    tok = Tokenizer(models.WordLevel({w: i for i, w in enumerate(VOCAB)}, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tok.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 0), ("[SEP]", 1)]
    )
    tok.save(str(folder / "tokenizer.json"))
    (folder / "labels.json").write_text(json.dumps({"0": "O", "1": "B-LANDMARK", "2": "I-LANDMARK"}))

    # model: logits = table[input_ids] (attention_mask is accepted like the real model)
    table = np.zeros((len(VOCAB), 3), dtype=np.float32)
    table[:, 0] = 1.0
    for word, label in LANDMARK_WORDS.items():
        table[VOCAB.index(word)] = 0.0
        table[VOCAB.index(word), label] = 1.0
    graph = helper.make_graph(
        [helper.make_node("Gather", ["table", "input_ids"], ["logits"], axis=0)],
        "tiny",
        [helper.make_tensor_value_info("input_ids", TensorProto.INT64, [1, None]),
         helper.make_tensor_value_info("attention_mask", TensorProto.INT64, [1, None])],
        [helper.make_tensor_value_info("logits", TensorProto.FLOAT, [1, None, 3])],
        initializer=[numpy_helper.from_array(table, "table")],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.save(model, str(folder / "model_int8.onnx"))


@skipUnless(HAS_ONNX, "onnx / onnxruntime / tokenizers not installed")
class OnnxPredictorTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from wen_nlp.ner_inference_onnx import OnnxLandmarkNERPredictor

        cls.tmp = tempfile.TemporaryDirectory()
        build_model(Path(cls.tmp.name))
        cls.predictor = OnnxLandmarkNERPredictor(cls.tmp.name, threads=1)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_same_output_shape_as_the_torch_predictor(self):
        result = self.predictor.predict("ana 7ad Spinneys b Jounieh")
        self.assertEqual(result["tokens"], ["ana", "7ad", "Spinneys", "b", "Jounieh"])
        self.assertEqual(result["tags"], ["O", "O", "B-LANDMARK", "O", "O"])
        self.assertEqual(result["landmarks"], [{"text": "Spinneys", "start_token": 2, "end_token": 3}])

    def test_two_landmarks(self):
        names = [s["text"] for s in self.predictor.predict("Barbar b Spinneys")["landmarks"]]
        self.assertEqual(names, ["Barbar", "Spinneys"])

    def test_empty_text(self):
        self.assertEqual(self.predictor.predict("   ")["landmarks"], [])
