import re
from pathlib import Path

import torch
from transformers import AutoModelForTokenClassification, AutoTokenizer

try:  # imported as wen_nlp.ner_inference (Django) or run next to ner_align.py (Colab)
    from .ner_align import label_positions
except ImportError:
    from ner_align import label_positions


def tokenize(text: str) -> list[str]:
    # Keeps Arabizi digits/letters together while separating punctuation like ? ! , .
    return re.findall(r"\w+|[^\w\s]", text)


class LandmarkNERPredictor:
    def __init__(self, base_dir: str, device: str | None = None):
        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = torch.device(device)

        model_dir = Path(base_dir, "best_model")
        tokenizer_dir = Path(base_dir, "tokenizer")
        self.tokenizer = AutoTokenizer.from_pretrained(
            tokenizer_dir, local_files_only=True
        )
        self.model = AutoModelForTokenClassification.from_pretrained(
            model_dir, local_files_only=True
        )
        self.model.to(self.device)
        self.model.eval()

    def predict(self, text: str) -> dict:
        words = tokenize(text)
        if not words:
            return {"text": text, "tokens": [], "tags": [], "landmarks": []}

        encoding = self.tokenizer(
            words,
            is_split_into_words=True,
            return_tensors="pt",
            truncation=True,
            max_length=256,
        )
        word_ids = encoding.word_ids(batch_index=0)
        inputs = {k: v.to(self.device) for k, v in encoding.items()}

        with torch.inference_mode():
            logits = self.model(**inputs).logits  # (1, seq_len, num_labels)
            pred_ids = torch.argmax(logits, dim=-1)[0].cpu().tolist()

        # One tag per original word, read from the piece training put the label on
        # (the first real piece, never a bare "▁"; see ner_align.py)
        word_tags: list[str] = ["O"] * len(words)
        positions = label_positions(encoding.tokens(batch_index=0), word_ids)
        for word_idx, piece_idx in positions.items():
            word_tags[word_idx] = self.model.config.id2label[pred_ids[piece_idx]]

        landmarks = self._extract_spans(words, word_tags)
        return {
            "text": text,
            "tokens": words,
            "tags": word_tags,
            "landmarks": landmarks,
        }

    @staticmethod
    def _extract_spans(words: list[str], tags: list[str]) -> list[dict]:
        spans: list[dict] = []
        current: dict | None = None

        for idx, (word, tag) in enumerate(zip(words, tags, strict=False)):
            if tag == "B-LANDMARK":
                if current is not None:
                    spans.append(current)
                current = {
                    "text": word,
                    "start_token": idx,
                    "end_token": idx + 1,
                }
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
