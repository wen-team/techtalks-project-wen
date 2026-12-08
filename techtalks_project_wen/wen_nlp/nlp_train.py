"""
Fine-tune mdeberta-v3-base to find landmarks in delivery directions (BIO tags).

    python nlp_train.py                      # defaults below
    python nlp_train.py --lr 5e-5 --epochs 12 --output ./run-lr5e-5

Needs ner_train_expanded.csv (made by nlp_train_data.py), ner_dev.csv and ner_test.csv
next to this file. Scores are entity-level (the whole landmark must be right),
see ner_metrics.py. The best epoch on dev is kept, and the mistakes on dev and test
are written to errors_dev.csv / errors_test.csv to show what data to add next.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from datasets import Dataset, DatasetDict
from ner_metrics import entity_scores, span_text
from transformers import (
    AutoModelForTokenClassification,
    AutoTokenizer,
    DataCollatorForTokenClassification,
    EarlyStoppingCallback,
    Trainer,
    TrainingArguments,
    set_seed,
)

SCRIPT_PATH = Path(__file__).parent
# Or path to Stage 1 MLM-adapted checkpoint
MODEL_NAME = "microsoft/mdeberta-v3-base"
LABEL_LIST = ["O", "B-LANDMARK", "I-LANDMARK"]
LABEL2ID = {label: idx for idx, label in enumerate(LABEL_LIST)}
ID2LABEL = {idx: label for idx, label in enumerate(LABEL_LIST)}
# Our sentences are at most ~15 words (~40 sub-word pieces): 64 is plenty, and faster than 128
MAX_LENGTH = 64


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default=MODEL_NAME)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--epochs", type=int, default=10, help="maximum; early stopping usually ends sooner")
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--patience", type=int, default=3, help="epochs without dev F1 gain before stopping")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", default="./mdeberta-landmark-ner")
    return parser.parse_args()


def load_ner_csv(path: str) -> Dataset:
    df = pd.read_csv(Path(SCRIPT_PATH, path), keep_default_na=False, skipinitialspace=True)
    df.columns = df.columns.str.strip()  # older generated files had "id, tokens, ner_tags"
    df["tokens"] = df["tokens"].apply(json.loads)
    df["ner_tags"] = df["ner_tags"].apply(
        lambda tags: [
            LABEL2ID[t] if isinstance(t, str) else int(t) for t in json.loads(tags)
        ]
    )
    return Dataset.from_pandas(df[["tokens", "ner_tags"]], preserve_index=False)


def align_labels_with_tokens(tokenizer, examples, max_length=MAX_LENGTH):
    tokenized = tokenizer(
        examples["tokens"],
        truncation=True,
        max_length=max_length,
        is_split_into_words=True,
    )

    aligned_labels = []
    for batch_idx, word_labels in enumerate(examples["ner_tags"]):
        word_ids = tokenized.word_ids(batch_index=batch_idx)
        previous_word_idx = None
        label_ids = []

        for word_idx in word_ids:
            if word_idx is None:
                # Special tokens ([CLS], [SEP], pads) are ignored in loss
                label_ids.append(-100)
            elif word_idx != previous_word_idx:
                # First subword of a word keeps its original BIO label
                label_ids.append(word_labels[word_idx])
            else:
                # Continuation subwords are masked so loss is computed once per word
                label_ids.append(-100)
            previous_word_idx = word_idx

        aligned_labels.append(label_ids)

    tokenized["labels"] = aligned_labels
    return tokenized


def to_tag_sequences(logits, labels):
    """Predicted and gold BIO tags per sentence, one tag per word (first sub-word)."""
    preds = np.argmax(logits, axis=-1)
    gold_sequences, pred_sequences = [], []
    for pred_seq, label_seq in zip(preds, labels, strict=True):
        keep = label_seq != -100
        gold_sequences.append([ID2LABEL[int(i)] for i in label_seq[keep]])
        pred_sequences.append([ID2LABEL[int(i)] for i in pred_seq[keep]])
    return gold_sequences, pred_sequences


def compute_metrics(eval_pred):
    logits, labels = eval_pred
    return entity_scores(*to_tag_sequences(logits, labels))


def write_errors(trainer, tokenized, raw, path):
    """Save every sentence where the landmarks found differ from the expected ones."""
    output = trainer.predict(tokenized)
    gold_sequences, pred_sequences = to_tag_sequences(output.predictions, output.label_ids)
    rows = []
    for tokens, gold, pred in zip(raw["tokens"], gold_sequences, pred_sequences, strict=True):
        tokens = tokens[: len(gold)]  # a very long sentence may have been truncated
        expected, found = span_text(tokens, gold), span_text(tokens, pred)
        if expected != found:
            rows.append({"sentence": " ".join(tokens), "expected": expected, "found": found})
    pd.DataFrame(rows, columns=["sentence", "expected", "found"]).to_csv(path, index=False)
    print(f"{len(rows)} mistakes written to {path}")
    return output.metrics


def main():
    args = parse_args()
    set_seed(args.seed)  # same data + same seed = same result, so runs can be compared

    raw_datasets = DatasetDict(
        {
            "train": load_ner_csv("ner_train_expanded.csv"),
            "validation": load_ner_csv("ner_dev.csv"),
            "test": load_ner_csv("ner_test.csv"),
        }
    )

    tokenizer = AutoTokenizer.from_pretrained(args.model)
    tokenized_datasets = raw_datasets.map(
        lambda batch: align_labels_with_tokens(tokenizer, batch),
        batched=True,
        remove_columns=["tokens", "ner_tags"],
    )

    model = AutoModelForTokenClassification.from_pretrained(
        args.model,
        num_labels=len(LABEL_LIST),
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )

    training_args = TrainingArguments(
        output_dir=args.output,
        eval_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="f1",  # entity-level F1 on dev
        greater_is_better=True,
        learning_rate=args.lr,
        warmup_steps=0.1,  # first 10% of steps ramp the learning rate up: steadier start for DeBERTa
        lr_scheduler_type="linear",
        per_device_train_batch_size=args.batch,  # 16 fits easily on a Colab T4, no accumulation needed
        per_device_eval_batch_size=64,
        num_train_epochs=args.epochs,
        weight_decay=0.01,
        fp16=torch.cuda.is_available(),  # half precision only on a GPU
        logging_steps=25,
        save_total_limit=2,
        seed=args.seed,
        report_to="none",
    )

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=tokenized_datasets["train"],
        eval_dataset=tokenized_datasets["validation"],
        processing_class=tokenizer,
        data_collator=DataCollatorForTokenClassification(tokenizer=tokenizer),
        compute_metrics=compute_metrics,
        callbacks=[EarlyStoppingCallback(early_stopping_patience=args.patience)],
    )

    trainer.train()

    output_dir = Path(args.output)
    write_errors(trainer, tokenized_datasets["validation"], raw_datasets["validation"],
                 output_dir / "errors_dev.csv")
    # Evaluate once on the held-out test set after choosing the best epoch on dev
    test_metrics = write_errors(trainer, tokenized_datasets["test"], raw_datasets["test"],
                                output_dir / "errors_test.csv")
    print("Test metrics:", {k: round(v, 4) for k, v in test_metrics.items() if isinstance(v, float)})

    trainer.save_model(output_dir / "best_model")
    (output_dir / "best_model" / "test_metrics.json").write_text(json.dumps(test_metrics, indent=2))


if __name__ == "__main__":
    main()
