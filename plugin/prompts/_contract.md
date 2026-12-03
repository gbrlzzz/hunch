
Return ONLY a JSON object (no prose before or after) with this shape:
{"claims": [{"text": "one specific finding", "source_url": "exact URL as returned by your search tool, or empty", "quote": "verbatim text you actually saw, or empty", "kind": "fact|lead|practice|opinion|objection|hypothesis|base_rate|direction|experiment", "confidence": "low|medium|high", "decisive": false, "date": "date of the source if known"}],
 "gaps": ["what remains unknown or unreachable"],
 "directions": ["new angles or questions worth investigating next"],
 "notes": "one or two sentences about how you worked and what you could not verify"}
Rules: source_url: copy the link exactly as your search tool returned it, even a redirect link; never rebuild or guess a URL; leave empty if you did not see a source. quote: for every fact with a source_url, copy one or two sentences (8–40 words) exactly as they appear on that page, or the search snippet exactly as shown; Hunch checks quotes literally, so do not paraphrase, translate or fix typos; leave empty if you saw no text (the claim then stays unverified). Prefer primary and recent sources; at most 10 claims; quality over quantity. Answer in the language of the question.
