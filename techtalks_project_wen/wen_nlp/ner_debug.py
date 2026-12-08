"""
Why does the NER model find no landmarks (recall 0)? Checks the tokenization, no training needed.

    python ner_debug.py

For each word, training puts the BIO label on the word's FIRST sub-word piece.
If the tokenizer splits a bare "▁" (the space mark) off every word, all labels sit
on the same "▁" piece and the model cannot tell a landmark from any other word.
This prints how the pieces line up with the labels and how often that happens.
"""

import json
from collections import Counter
from pathlib import Path

import pandas as pd
from ner_align import label_positions
from transformers import AutoTokenizer

MODEL_NAME = "microsoft/mdeberta-v3-base"
HERE = Path(__file__).parent
BARE = {"▁", "Ġ", " "}  # pieces that are only a space mark


def load(path):
    df = pd.read_csv(HERE / path, keep_default_na=False, skipinitialspace=True)
    df.columns = df.columns.str.strip()
    return [(json.loads(t), json.loads(g)) for t, g in zip(df["tokens"], df["ner_tags"], strict=True)]


def label_pieces(tokenizer, words):
    enc = tokenizer(words, is_split_into_words=True, truncation=True, max_length=64)
    pieces, word_ids = enc.tokens(), enc.word_ids()
    first = []  # (word index, piece that carries its label)
    previous = None
    for piece, wid in zip(pieces, word_ids, strict=True):
        if wid is not None and wid != previous:
            first.append((wid, piece))
        previous = wid
    return pieces, word_ids, first


def main():
    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    print(f"tokenizer: {type(tokenizer).__name__}, fast={tokenizer.is_fast}")

    train = load("ner_train_expanded.csv")
    examples = [s for s in train if any(t != "O" for t in s[1])][:2]
    for words, tags in examples:
        pieces, word_ids, _ = label_pieces(tokenizer, words)
        print("\nwords :", words)
        print("pieces:", pieces)
        print("label goes on:")
        previous = None
        for piece, wid in zip(pieces, word_ids, strict=True):
            if wid is not None and wid != previous:
                print(f"   {words[wid]!r:22} -> piece {piece!r:12} label {tags[wid]}")
            previous = wid

    for name, data in [("train", train), ("dev", load("ner_dev.csv"))]:
        carried = Counter()
        landmark_on_bare = landmark_total = lost = 0
        for words, tags in data:
            _, _, first = label_pieces(tokenizer, words)
            lost += len(words) - len(first)  # words cut off by truncation
            for wid, piece in first:
                carried[piece in BARE] += 1
                if tags[wid] != "O":
                    landmark_total += 1
                    landmark_on_bare += piece in BARE
        share = carried[True] / max(1, sum(carried.values()))
        print(f"\n[{name}] labels on a bare space piece: {share:.0%} of all words, "
              f"{landmark_on_bare}/{landmark_total} landmark words; words lost to truncation: {lost}")

    # With the fix (ner_align.py): how many words still have their label on a bare piece
    fixed = total = 0
    for words, _ in train:
        enc = tokenizer(words, is_split_into_words=True, truncation=True, max_length=64)
        pieces = enc.tokens()
        for i in label_positions(pieces, enc.word_ids()).values():
            total += 1
            fixed += pieces[i] in BARE
    print(f"\n[train, with the ner_align fix] labels on a bare space piece: {fixed / max(1, total):.0%}")
    print("\nIf the first share above is high (say > 30%) and the fixed one is ~0%, that was the bug.")


if __name__ == "__main__":
    main()
