"""
Make the trained NER model small for the server: ONNX + int8, then check it is as good.

    python onnx_export.py --model C:\\wen-ner\\v3\\best_model --output C:\\wen-ner\\onnx

1. exports the PyTorch model to ONNX (fp32)
2. quantizes the weights to 8 bits (about 3x smaller, faster on CPU)
3. saves tokenizer.json and labels.json next to it (all OnnxLandmarkNERPredictor needs)
4. scores the PyTorch model and the int8 model on ner_dev.csv / ner_test.csv and prints
   size, entity F1, exact match and speed, so we only ship int8 if it is as good

Needs: torch, transformers, onnx, onnxruntime (pip install onnx onnxruntime onnxscript).
"""

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from ner_align import label_positions
from ner_inference_onnx import OnnxLandmarkNERPredictor
from ner_metrics import entity_scores
from onnxruntime.quantization import QuantType, quantize_dynamic
from transformers import AutoModelForTokenClassification, AutoTokenizer

HERE = Path(__file__).parent


def quantize(out: Path):
    """8-bit weights for the embedding table (Gather) and the weight MatMuls: 1.1 GB -> 338 MB.

    What we measured on the v3 model (dev F1, fp32 = 0.8406):
    - signed int8 weights: F1 0 on a CPU without VNNI (the int8 x uint8 math overflows), even per channel
    - unsigned int8 weights (used here): F1 0.834, works on every CPU
    - also quantizing the attention-score MatMuls (activation x activation) breaks DeBERTa, so only
      MatMuls with a weight matrix are quantized (MatMulConstBOnly)
    """
    quantize_dynamic(
        str(out / "model.onnx"),
        str(out / "model_int8.onnx"),
        weight_type=QuantType.QUInt8,
        op_types_to_quantize=["MatMul", "Gather"],
        extra_options={"MatMulConstBOnly": True},
    )


def export(model_dir: Path, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    tokenizer = AutoTokenizer.from_pretrained(model_dir)
    model = AutoModelForTokenClassification.from_pretrained(model_dir, dtype=torch.float32).eval()

    sample = tokenizer(["ana", "7ad", "Spinneys"], is_split_into_words=True, return_tensors="pt")
    torch.onnx.export(
        model,
        (sample["input_ids"], sample["attention_mask"]),
        str(out / "model.onnx"),
        input_names=["input_ids", "attention_mask"],
        output_names=["logits"],
        dynamic_axes={
            "input_ids": {0: "batch", 1: "sequence"},
            "attention_mask": {0: "batch", 1: "sequence"},
            "logits": {0: "batch", 1: "sequence"},
        },
        opset_version=17,
        dynamo=False,  # the classic exporter handles DeBERTa's attention reliably
    )
    quantize(out)
    tokenizer.backend_tokenizer.save(str(out / "tokenizer.json"))
    (out / "labels.json").write_text(json.dumps(model.config.id2label, indent=2), encoding="utf-8")
    return tokenizer, model


def load_split(name):
    df = pd.read_csv(HERE / name, keep_default_na=False, skipinitialspace=True)
    df.columns = df.columns.str.strip()
    return [(json.loads(t), json.loads(g)) for t, g in zip(df["tokens"], df["ner_tags"], strict=True)]


def torch_tags(tokenizer, model, words):
    enc = tokenizer(words, is_split_into_words=True, return_tensors="pt", truncation=True, max_length=256)
    with torch.inference_mode():
        pred = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"]).logits[0].argmax(-1).tolist()
    tags = ["O"] * len(words)
    for w, p in label_positions(enc.tokens(batch_index=0), enc.word_ids(batch_index=0)).items():
        tags[w] = model.config.id2label[pred[p]]
    return tags


def score(name, data, tag_fn):
    """Entity scores and speed of one model on one split; returns its predicted tags too."""
    gold, pred, seconds = [], [], 0.0
    for words, tags in data:
        start = time.perf_counter()
        pred.append(tag_fn(words))
        seconds += time.perf_counter() - start
        gold.append(tags)
    s = entity_scores(gold, pred)
    print(f"  {name:6} F1 {s['f1']:.4f}  exact {s['exact_match']:.4f}  "
          f"{1000 * seconds / max(1, len(data)):.1f} ms/sentence")
    return pred


def check_same_output(tokenizer, model, out, data):
    """The fp32 ONNX file must give the same numbers as PyTorch (catches a bad export)."""
    fp32 = OnnxLandmarkNERPredictor(str(out), model_file="model.onnx")
    worst = 0.0
    for words, _ in data[:50]:
        enc = tokenizer(words, is_split_into_words=True, return_tensors="pt", truncation=True, max_length=256)
        with torch.inference_mode():
            expected = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"]).logits[0].numpy()
        _, got = fp32.logits(words)
        worst = max(worst, float(np.abs(expected - got).max()))
    print(f"\nONNX fp32 vs PyTorch, largest difference in logits: {worst:.2e} (should be < 1e-3)")
    if worst > 1e-3:
        raise SystemExit("The ONNX export does not match PyTorch: do not ship it")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True, help="folder of the trained model (best_model)")
    parser.add_argument("--output", required=True, help="folder for the ONNX model")
    args = parser.parse_args()

    model_dir, out = Path(args.model), Path(args.output)
    tokenizer, model = export(model_dir, out)

    def mb(path):
        path = Path(path)
        files = [f for f in path.glob("*") if f.is_file()] if path.is_dir() else [path]
        return sum(f.stat().st_size for f in files) / 1e6

    print("\nSize on disk:")
    print(f"  PyTorch fp32 {mb(model_dir):7.0f} MB")
    print(f"  ONNX fp32    {mb(out / 'model.onnx'):7.0f} MB")
    print(f"  ONNX int8    {mb(out / 'model_int8.onnx'):7.0f} MB")

    check_same_output(tokenizer, model, out, load_split("ner_dev.csv"))

    torch.set_num_threads(2)  # compare on a small-server budget
    predictor = OnnxLandmarkNERPredictor(str(out), threads=2)
    for split in ["ner_dev.csv", "ner_test.csv"]:
        data = load_split(split)
        print(f"\n{split}:")
        torch_pred = score("torch", data, lambda w: torch_tags(tokenizer, model, w))
        int8_pred = score("int8", data, predictor.tag_words)
        same = sum(a == b for x, y in zip(torch_pred, int8_pred, strict=True) for a, b in zip(x, y, strict=True))
        total = sum(len(x) for x in torch_pred)
        print(f"  int8 gives the same tag as PyTorch for {same / total:.1%} of words")

    print(f"\nShip this folder to the server: {out} (model_int8.onnx, tokenizer.json, labels.json)")


if __name__ == "__main__":
    main()
