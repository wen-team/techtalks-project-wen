"""
Light predictor for the server: the int8 ONNX model, without torch or transformers.

    predictor = OnnxLandmarkNERPredictor("/models/landmark-ner-onnx")
    predictor.predict("ana 7ad Spinneys b Jounieh")

Same output as LandmarkNERPredictor.predict() (ner_inference.py), but it only needs
onnxruntime, tokenizers and numpy: about 300 MB of model in RAM instead of ~1.1 GB,
and a Docker image without torch. Make the model folder with onnx_export.py.
"""

import json
import re
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

try:  # imported as wen_nlp.ner_inference_onnx (Django) or run next to ner_align.py
    from .ner_align import label_positions
except ImportError:
    from ner_align import label_positions

MAX_LENGTH = 256


def tokenize(text: str) -> list[str]:
    # Same word split as ner_inference.tokenize (Arabizi digits/letters together, punctuation apart)
    return re.findall(r"\w+|[^\w\s]", text)


class OnnxLandmarkNERPredictor:
    def __init__(self, model_dir: str, model_file: str = "model_int8.onnx", threads: int | None = None):
        model_dir = Path(model_dir)
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(MAX_LENGTH)
        self.tokenizer.no_padding()
        labels = json.loads((model_dir / "labels.json").read_text(encoding="utf-8"))
        self.id2label = {int(k): v for k, v in labels.items()}

        options = ort.SessionOptions()
        if threads:  # keep it small on a shared server, e.g. 2
            options.intra_op_num_threads = threads
        self.session = ort.InferenceSession(
            str(model_dir / model_file), options, providers=["CPUExecutionProvider"]
        )

    def logits(self, words: list[str]):
        """Raw model output for already-split words: (pieces, logits of shape (seq_len, labels))."""
        encoding = self.tokenizer.encode(words, is_pretokenized=True)
        feeds = {
            "input_ids": np.array([encoding.ids], dtype=np.int64),
            "attention_mask": np.array([encoding.attention_mask], dtype=np.int64),
        }
        return encoding, self.session.run(["logits"], feeds)[0][0]

    def tag_words(self, words: list[str]) -> list[str]:
        """One BIO tag per word, read from the piece training put the label on (see ner_align.py)."""
        encoding, logits = self.logits(words)
        pred_ids = logits.argmax(axis=-1).tolist()
        word_tags = ["O"] * len(words)
        for word_idx, piece_idx in label_positions(encoding.tokens, encoding.word_ids).items():
            word_tags[word_idx] = self.id2label[pred_ids[piece_idx]]
        return word_tags

    def predict(self, text: str) -> dict:
        words = tokenize(text)
        if not words:
            return {"text": text, "tokens": [], "tags": [], "landmarks": []}
        word_tags = self.tag_words(words)
        return {
            "text": text,
            "tokens": words,
            "tags": word_tags,
            "landmarks": extract_spans(words, word_tags),
        }


def extract_spans(words: list[str], tags: list[str]) -> list[dict]:
    """BIO tags -> landmarks. Same rules as LandmarkNERPredictor._extract_spans."""
    spans: list[dict] = []
    current: dict | None = None
    for idx, (word, tag) in enumerate(zip(words, tags, strict=False)):
        if tag == "B-LANDMARK":
            if current is not None:
                spans.append(current)
            current = {"text": word, "start_token": idx, "end_token": idx + 1}
        elif tag == "I-LANDMARK" and current is not None:
            current["text"] = f"{current['text']} {word}"
            current["end_token"] = idx + 1
        else:
            if current is not None:
                spans.append(current)
                current = None
    if current is not None:
        spans.append(current)
    return spans
