"""
Entity-level scores for the landmark NER (pure Python, no torch needed).

Token-level scores count every word on its own: predicting "Habtoor Grand" for
"Habtoor Grand Hotel" scores 2 of 3. What the resolver needs is the whole
landmark, so here a landmark only counts when its exact span is right
(same as seqeval's default span F1).
"""


def bio_spans(tags):
    """(start, end) of each landmark in a list of BIO tags; end is exclusive."""
    spans = []
    start = None
    for i, tag in enumerate(tags):
        if tag.startswith("B-") or (tag.startswith("I-") and start is None):
            if start is not None:
                spans.append((start, i))
            start = i  # a stray I- starts a landmark too, like seqeval
        elif tag == "O" and start is not None:
            spans.append((start, i))
            start = None
    if start is not None:
        spans.append((start, len(tags)))
    return spans


def entity_scores(gold_sequences, predicted_sequences):
    """
    precision / recall / f1 over exact landmark spans, plus exact_match:
    the share of sentences where every landmark (and nothing else) was found.
    """
    true_pos = pred_count = gold_count = exact = 0
    for gold, pred in zip(gold_sequences, predicted_sequences, strict=True):
        gold_spans, pred_spans = set(bio_spans(gold)), set(bio_spans(pred))
        true_pos += len(gold_spans & pred_spans)
        pred_count += len(pred_spans)
        gold_count += len(gold_spans)
        exact += gold_spans == pred_spans

    precision = true_pos / pred_count if pred_count else 0.0
    recall = true_pos / gold_count if gold_count else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    exact_match = exact / len(gold_sequences) if gold_sequences else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "exact_match": exact_match}


def span_text(tokens, tags):
    """The landmarks as text, e.g. ["Habtoor Grand Hotel"]."""
    return [" ".join(tokens[s:e]) for s, e in bio_spans(tags)]
