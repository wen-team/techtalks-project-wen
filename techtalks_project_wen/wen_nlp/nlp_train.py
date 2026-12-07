import json
from pathlib import Path

import numpy as np
import pandas as pd
from datasets import Dataset, DatasetDict
from transformers import (
    AutoModelForTokenClassification,
    AutoTokenizer,
    DataCollatorForTokenClassification,
    Trainer,
    TrainingArguments,
)

SCRIPT_PATH = Path(__file__).parent
# Or path to Stage 1 MLM-adapted checkpoint
MODEL_NAME = "microsoft/mdeberta-v3-base"
LABEL_LIST = ["O", "B-LANDMARK", "I-LANDMARK"]
LABEL2ID = {label: idx for idx, label in enumerate(LABEL_LIST)}
ID2LABEL = {idx: label for idx, label in enumerate(LABEL_LIST)}


def load_ner_csv(path: str) -> Dataset:
    df = pd.read_csv(Path(SCRIPT_PATH, path), keep_default_na=False)
    df["tokens"] = df["tokens"].apply(json.loads)
    df["ner_tags"] = df["ner_tags"].apply(
        lambda tags: [
            LABEL2ID[t] if isinstance(t, str) else int(t) for t in json.loads(tags)
        ]
    )
    return Dataset.from_pandas(df[["tokens", "ner_tags"]], preserve_index=False)


def align_labels_with_tokens(tokenizer, examples, max_length=128):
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


def compute_metrics(eval_pred):
    logits, labels = eval_pred
    preds = np.argmax(logits, axis=-1)

    # Token-level precision/recall/F1 on non-O entity tokens (swap in `seqeval` for strict span F1)
    true_pos = 0
    pred_pos = 0
    actual_pos = 0

    for pred_seq, label_seq in zip(preds, labels, strict=True):
        for pred, label in zip(pred_seq, label_seq, strict=True):
            if label == -100:
                continue
            pred_is_ent = pred != LABEL2ID["O"]
            true_is_ent = label != LABEL2ID["O"]
            if pred_is_ent:
                pred_pos += 1
            if true_is_ent:
                actual_pos += 1
            if pred_is_ent and true_is_ent and pred == label:
                true_pos += 1

    precision = true_pos / pred_pos if pred_pos > 0 else 0.0
    recall = true_pos / actual_pos if actual_pos > 0 else 0.0
    f1 = (
        (2 * precision * recall / (precision + recall))
        if (precision + recall) > 0
        else 0.0
    )
    return {"precision": precision, "recall": recall, "f1": f1}


def main():
    train_split = "ner_train_expanded.csv"
    dev_split = "ner_dev.csv"
    test_split = "ner_test.csv"
    raw_datasets = DatasetDict(
        {
            "train": load_ner_csv(train_split),
            "validation": load_ner_csv(dev_split),
            "test": load_ner_csv(test_split),
        }
    )

    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    tokenized_datasets = raw_datasets.map(
        lambda batch: align_labels_with_tokens(tokenizer, batch, max_length=128),
        batched=True,
        remove_columns=["tokens", "ner_tags"],
    )

    model = AutoModelForTokenClassification.from_pretrained(
        MODEL_NAME,
        num_labels=len(LABEL_LIST),
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )

    data_collator = DataCollatorForTokenClassification(tokenizer=tokenizer)

    training_args = TrainingArguments(
        output_dir="./mdeberta-landmark-ner",
        eval_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="f1",
        greater_is_better=True,
        learning_rate=2e-5,
        per_device_train_batch_size=8,
        per_device_eval_batch_size=16,
        gradient_accumulation_steps=2,  # Effective batch size = 16 within 8 GB VRAM
        num_train_epochs=4,
        weight_decay=0.01,
        fp16=True,  # Set bf16=True if preferred on supported GPU
        logging_steps=25,
        save_total_limit=2,
    )

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=tokenized_datasets["train"],
        eval_dataset=tokenized_datasets["validation"],
        processing_class=tokenizer,
        data_collator=data_collator,
        compute_metrics=compute_metrics,
    )

    trainer.train()

    # Evaluate once on the held-out test set after tuning on validation
    test_metrics = trainer.evaluate(eval_dataset=tokenized_datasets["test"])
    print("Test metrics:", test_metrics)

    trainer.save_model("./mdeberta-landmark-ner/best_model")


if __name__ == "__main__":
    main()
