// Helpers for the NER output in a resolve result (see wen_web/services/nlp.py and nlp_jobs.py).
import { escapeHtml } from "./format.js";

/** Character range of every NER landmark span: the model only gives token indices. */
export function landmarkRanges(resolution) {
  const nlp = resolution && resolution.nlp;
  if (!nlp || !nlp.tokens) return [];
  const text = nlp.text;
  const starts = [];
  let cursor = 0;
  nlp.tokens.forEach((token) => {
    let at = text.indexOf(token, cursor);
    if (at < 0) at = cursor;
    starts.push([at, at + token.length]);
    cursor = at + token.length;
  });
  return (nlp.landmarks || []).map((span) => ({
    start: starts[span.start_token][0],
    end: starts[span.end_token - 1][1],
    text: text.slice(starts[span.start_token][0], starts[span.end_token - 1][1]),
  }));
}

/** Landmarks the model found besides the primary one, in the user's own spelling. */
export function otherLandmarks(resolution) {
  const primary = resolution && resolution.primary_landmark;
  return landmarkRanges(resolution)
    .filter((r) => !primary || r.start !== primary.start)
    .map((r) => r.text);
}

/**
 * The description as HTML, with the primary landmark and the other landmarks marked.
 * Falls back to marking ``fallbackMatch`` (the resolver's matched text) when there is no NER output.
 */
export function highlightLandmarks(resolution, fallbackMatch) {
  const text = resolution.text || "";
  const primary = resolution.primary_landmark;
  let ranges = landmarkRanges(resolution).map((r) => ({
    ...r,
    cls: primary && r.start === primary.start ? "is-primary" : "is-other",
  }));
  if (!ranges.length && fallbackMatch && text.includes(fallbackMatch)) {
    const at = text.indexOf(fallbackMatch);
    ranges = [{ start: at, end: at + fallbackMatch.length, cls: "is-primary" }];
  }
  ranges.sort((a, b) => a.start - b.start);
  let html = "";
  let cursor = 0;
  ranges.forEach((r) => {
    if (r.start < cursor) return;
    html += escapeHtml(text.slice(cursor, r.start)) + `<mark class="${r.cls}">` + escapeHtml(text.slice(r.start, r.end)) + "</mark>";
    cursor = r.end;
  });
  return html + escapeHtml(text.slice(cursor));
}
