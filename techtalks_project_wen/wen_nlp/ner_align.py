"""
Which sub-word piece carries each word's label (pure Python, used by training AND inference).

mdeberta-v3's tokenizer can split a bare "▁" (the space mark) off the front of a word,
e.g. "Barbar" -> ["▁", "Bar", "bar"]. If the label sits on that "▁", every word's label
sits on the same piece and the model cannot tell a landmark from any other word.
So the label goes on the word's first piece that is not only a space mark.
"""

BARE_PIECES = {"▁", "Ġ", " ", ""}


def label_positions(pieces, word_ids):
    """{word index: index of the piece that carries its label}."""
    positions = {}
    for i, (piece, wid) in enumerate(zip(pieces, word_ids, strict=True)):
        if wid is None:
            continue
        if wid not in positions:
            positions[wid] = i  # first piece of the word, kept if nothing better comes
        elif pieces[positions[wid]] in BARE_PIECES and piece not in BARE_PIECES:
            positions[wid] = i  # a real piece after a bare "▁": use it instead
    return positions


def aligned_labels(pieces, word_ids, word_labels, ignore=-100):
    """One label per piece: the word's label on its label piece, `ignore` everywhere else."""
    labels = [ignore] * len(pieces)
    for wid, i in label_positions(pieces, word_ids).items():
        labels[i] = word_labels[wid]
    return labels
