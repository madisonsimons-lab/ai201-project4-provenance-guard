# Provenance Guard — Planning Document

---

## 1. Detection Signals

### Signal 1: Mean Token Log Probability
**What it measures:** How predictable each word is given the preceding context, as scored by a language model. Averaged across all tokens in the text.

**Why it differs between human and AI writing:** LLMs generate text by sampling from high-probability continuations — they optimize for fluency and coherence. This means their outputs cluster in the high-probability region of the token distribution. Human writers reach for less expected words, make stylistic detours, use idiosyncratic phrasing. The result: AI text has high average log probability (near 0); human text has lower, more negative average log probability.

**Output format:** A float in [0.0, 1.0] where **1.0 = maximally AI-like** (all tokens were highly probable), **0.0 = maximally human-like** (all tokens were surprising). Raw log probabilities (typically −0.05 to −5.0 per token) are normalized via min-max scaling calibrated on a reference corpus.

**Implementation:** Send text to Groq API with `logprobs=True`. Collect per-token log probabilities from the response. Compute mean. Normalize.

**Blind spots:**
- Technical documentation, legal text, and boilerplate are highly formulaic — low entropy even when human-written → **false positives for technical writers**
- A skilled human writing in a formal register (grant proposals, policy memos) will look AI-like
- Short texts (< ~100 tokens) produce noisy estimates due to small sample size
- The measurement model was trained on the same distribution it evaluates, so texts in underrepresented styles score unpredictably

---

### Signal 2: Sentence Length Burstiness (Coefficient of Variation)
**What it measures:** Variance in sentence length relative to mean sentence length across the full text. Computed as `std(lengths) / mean(lengths)`.

**Why it differs:** AI models are shaped by RLHF and fluency objectives that produce consistently well-formed sentences. This coherence pressure results in sentences of similar grammatical complexity and length — low burstiness. Humans write with rhythm: short fragments for emphasis, long elaborated sentences for complex ideas. This structural variance is a natural byproduct of organic composition.

**Output format:** A float in [0.0, 1.0] where **1.0 = maximally AI-like** (uniform sentence lengths, low CV), **0.0 = maximally human-like** (highly variable sentence lengths, high CV). Raw CV values are inverted (`1 / (1 + CV)`) and normalized.

**Implementation:** Pure Python. Split text into sentences using period/exclamation/question mark tokenization. Compute word-count per sentence. Calculate CV. Invert and normalize.

**Blind spots:**
- Journalistic writing deliberately uses short uniform sentences for clarity → low burstiness even when human-written
- Poetry and stream-of-consciousness prose have unusual length distributions that map poorly to either category
- Edited/polished human writing loses raw burstiness — final drafts look more AI-like than first drafts
- Texts with fewer than 5 sentences produce unreliable CV estimates

---

### Combining Signals into a Confidence Score

```
confidence_score = 0.60 × signal_1 + 0.40 × signal_2
```

Signal 1 is weighted higher because it captures semantic predictability directly from a language model and is more diagnostic. Signal 2 is structural/heuristic and noisier on short texts. Both signals and the combined score are returned in every API response so users can inspect the basis for the result.

---

## 2. Uncertainty Representation

**What a score of 0.6 means:** There is moderate evidence pointing toward AI origin, but not enough to assert it confidently. Both signals are elevated but neither is near their high end. A 0.6 is a genuine "uncertain" result — not a failed detection.

**Threshold design:**

| Score Range | Interpretation | Rationale |
|---|---|---|
| 0.00 – 0.29 | Strong evidence of human authorship | Both signals in the human-typical range |
| 0.30 – 0.49 | Weak evidence; leaning human, not certain | One signal elevated, one not |
| 0.50 – 0.69 | Weak evidence; leaning AI, not certain | Signals elevated but not diagnostic |
| 0.70 – 1.00 | Strong evidence of AI generation | Both signals in the AI-typical range |

The split at 0.5 is not a binary flip — the labels use four distinct tiers so a score of 0.45 produces a different label than 0.55. The threshold between "uncertain" and "likely AI" is intentionally set at 0.70, not 0.50, to reduce false positives for the formal/technical writing case described above.

**Score calibration notes:**
- A score of exactly 0.50 is treated as maximally uncertain, not "AI-leaning"
- Scores within 0.03 of a threshold boundary are considered boundary cases; the label text for those tiers already uses hedged language ("Possibly", "Uncertain")
- No score is displayed to end users as a raw float — it is shown as a percentage rounded to the nearest 5% to avoid false precision (e.g., 0.62 → "~60%")

---

## 3. Transparency Label Design

Labels are strings returned in the API response under the key `"label"` and displayed to the user. They must be readable by non-technical users and must not overstate certainty.

**High-confidence AI result (score 0.70–1.00):**
```
"Likely AI-Generated — This content shows strong signals of automated authorship (~73% confidence). If this is your original work, you may submit an appeal."
```

**Uncertain result (score 0.30–0.69):**
```
"Origin Uncertain — Detection signals are mixed. This content may be human-written, AI-generated, or AI-assisted (~55% confidence). Results near this range are less reliable."
```

**High-confidence human result (score 0.00–0.29):**
```
"Likely Human-Written — This content shows strong signals of human authorship (~18% confidence of AI origin). No action required."
```

**Design decisions baked into these labels:**
- Every label includes a parenthetical confidence figure rounded to the nearest 5%
- Every AI-flagged label includes the appeal path
- The uncertain label explicitly warns that near-boundary results are less reliable
- "AI-assisted" is named in the uncertain label because it's a realistic middle state
- No label uses the word "detected" — it implies a certainty the system doesn't have

---

## 4. Appeals Workflow

**Who can appeal:** Any submitter who has a `submission_id` from a prior `POST /submit` call. No authentication is required for the MVP — the `submission_id` is the credential.

**What they provide:**
- `submission_id` (required): the ID of the submission they are disputing
- `reason` (required, string): a plain-English explanation of why the label is wrong. Minimum 20 characters enforced to prevent empty appeals.

**What the system does when an appeal is received:**
1. Validates that `submission_id` exists in the audit log
2. Validates that the submission is not already in `"appealed"` status (no duplicate appeals)
3. Generates a new `appeal_id` (UUID)
4. Updates the audit log entry: adds an `appeal` sub-object containing `appeal_id`, `reason`, `status: "pending_review"`, and `appeal_timestamp`
5. Updates the top-level submission `status` from `"complete"` to `"appealed"`
6. Returns `appeal_id`, `submission_id`, `status: "pending_review"`, `timestamp`

No re-analysis occurs automatically. The system does not change the `confidence_score` or `label` on appeal — it flags the entry for human review.

**What a human reviewer sees in `GET /audit`:**
Each entry in the audit log includes:
- `submission_id`, `submitted_at`, `confidence_score`, `label`, `status`
- `signals`: both individual signal scores (so the reviewer can see if the score was near a threshold boundary)
- `appeal`: `appeal_id`, `reason`, `status`, `appeal_timestamp` (present only if appealed)

A reviewer can sort by `status: "appealed"` to find all pending appeals. They can inspect the individual signal scores and reason to judge whether the appeal has merit. The audit log is the complete record — there is no separate appeals queue.

---

## 5. Anticipated Edge Cases

### Edge Case 1: Formal academic or legal writing
**Scenario:** A PhD student submits a literature review written entirely in passive voice with heavy nominalization, discipline-specific hedging phrases ("it has been argued," "findings suggest"), and consistent sentence structure. 

**Why it fails:** Signal 1 will score this high (formal prose occupies a high-probability region of the language model's distribution). Signal 2 will score this high (academic writing uses uniform sentence complexity). Combined score could reach 0.65–0.75 → "Likely AI-Generated" despite being 100% human.

**Mitigation in current design:** The "Likely AI-Generated" threshold is set at 0.70 rather than 0.50, and the label for that tier includes the appeal path explicitly.

---

### Edge Case 2: Non-native English speaker's informal writing
**Scenario:** A second-language English writer submits a personal essay with unconventional collocations, calques from their native language, and non-standard sentence structures ("I am agree with this idea because...").

**Why it fails:** These word choices are unexpected to the language model — they produce low log probabilities. Signal 1 scores this low (human-like) even if the writing is otherwise structurally uniform. The system may undercount AI probability here, potentially producing a false negative if the text was AI-generated and then lightly edited.

**Mitigation in current design:** No direct mitigation. This is a documented limitation. Signal 2 (burstiness) provides some independent signal but may not compensate.

---

### Edge Case 3: Very short texts
**Scenario:** A user submits a 2-sentence bio or a tweet-length blurb (30–50 tokens).

**Why it fails:** Signal 1 has high variance on small token counts — mean log probability over 30 tokens is noisy. Signal 2 requires at least 5 sentences to produce a stable CV estimate; fewer returns `None` or a degenerate value.

**Mitigation in current design:** Enforce a minimum text length of 50 characters (roughly 10–15 tokens) at the API layer. Return a warning in the response if the text is below 200 characters advising that results are less reliable.

---

### Edge Case 4: Mixed-authorship text
**Scenario:** A writer uses an AI tool to generate an outline, then writes original prose over it. Or pastes an AI-generated paragraph into a longer human-written document.

**Why it fails:** Both signals operate on the full text as a whole. A 1000-word document where 200 words are AI-generated will produce a diluted score — likely landing in the "Uncertain" range — rather than flagging the AI-generated segment specifically.

**Mitigation in current design:** None in the MVP. The label design for the "Uncertain" tier acknowledges "AI-assisted" as a named possibility, which is the honest response to this case.

---

## Architecture

### Submission Flow

```
POST /submit
  │
  │  { "text": "..." }
  ▼
[Flask Route: /submit]
  │  generate submission_id (UUID)
  │  write audit log entry (status: "pending")
  │
  ├──────────────────────────────────────────────┐
  │                                              │
  ▼                                              ▼
[Signal 1: Log Probability]          [Signal 2: Burstiness]
  text → Groq API (logprobs=True)      text → sentence tokenizer
  avg log prob → normalize → s1        CV of lengths → invert → s2
  (float 0.0–1.0)                      (float 0.0–1.0)
  │                                              │
  └──────────────────┬───────────────────────────┘
                     │  (s1, s2)
                     ▼
          [Confidence Scorer]
            confidence = 0.6×s1 + 0.4×s2
                     │
                     ▼
           [Label Mapper]
             threshold lookup → label string
                     │
                     ▼
         [Audit Log Update]
           status: "complete", score, label, signals
                     │
                     ▼
         [API Response]
           submission_id, confidence_score, label, signals, timestamp
```

### Appeal Flow

```
POST /appeal
  │
  │  { "submission_id": "...", "reason": "..." }
  ▼
[Flask Route: /appeal]
  │  validate submission_id exists
  │  validate not already appealed
  │  generate appeal_id (UUID)
  │
  ▼
[Audit Log Update]
  submission.status → "appealed"
  submission.appeal → { appeal_id, reason, status: "pending_review", timestamp }
  │
  ▼
[API Response]
  appeal_id, submission_id, status: "pending_review", timestamp
```

**Narrative:** A submission enters the system as raw text, immediately receives an ID and a pending audit entry, then passes through two independent signal functions in parallel. The resulting scores are weighted and combined into a single confidence score, mapped to a label, and written back to the audit log before the response is returned. An appeal does not re-run detection — it flags the existing audit entry for human review and updates the submission status, leaving the original score and label unchanged.

---

## AI Tool Plan

### M3: Submission Endpoint + First Signal

**Spec sections to provide:** Section 1 (Signal 1 only), Section 4 (Appeals Workflow — for audit log schema), Architecture diagram (Submission Flow).

**What to ask the AI tool to generate:**
1. Flask app skeleton: app factory, `/submit` route stub, `/health` route, in-memory audit log dict structure
2. `compute_log_probability(text: str) -> float` function: calls Groq with `logprobs=True`, extracts per-token log probs, computes mean, normalizes to [0, 1]

**How to verify before wiring into the endpoint:**
- Call `compute_log_probability()` directly on 3 test inputs: (a) a Lorem Ipsum paragraph, (b) a ChatGPT-generated paragraph, (c) a passage from a published novel
- Check that (b) scores higher than (c); (a) is a wildcard — accept any result
- Check that the function returns a float in [0.0, 1.0], not a raw log prob
- Check that it handles empty string and very short text without crashing

---

### M4: Second Signal + Confidence Scoring

**Spec sections to provide:** Section 1 (Signal 2 + combining formula), Section 2 (Uncertainty Representation / thresholds), Architecture diagram (Submission Flow).

**What to ask the AI tool to generate:**
1. `compute_burstiness(text: str) -> float` function: tokenizes sentences, computes CV, inverts and normalizes to [0, 1], returns `None` for texts with fewer than 5 sentences
2. `compute_confidence(s1: float, s2: float) -> float` function: weighted combination with `None` handling for missing Signal 2

**What to check:**
- Run both signals on the same 3 test inputs from M3; verify Signal 2 scores are in [0, 1]
- Feed combined scores into the label mapper threshold table and confirm all four label tiers are reachable (construct synthetic scores at 0.15, 0.40, 0.60, 0.80)
- Verify that `compute_burstiness` returns `None` for a 2-sentence input and that `compute_confidence` handles this gracefully (falls back to Signal 1 only, or returns a score with a warning flag)

---

### M5: Production Layer — Labels, Appeals, Audit

**Spec sections to provide:** Section 3 (Transparency Label Design — exact label strings), Section 4 (Appeals Workflow), Architecture diagrams (both flows).

**What to ask the AI tool to generate:**
1. `build_label(confidence_score: float) -> str` function: maps score to one of the three exact label strings from Section 3, with confidence percentage rounded to nearest 5%
2. `POST /appeal` route: validates submission_id, checks for duplicate appeal, writes appeal sub-object, returns correct response shape
3. `GET /status/<submission_id>` route: returns full audit entry including appeal if present
4. `GET /audit` route: returns all entries

**How to verify:**
- Manually POST to `/submit` with clearly AI-like text → confirm "Likely AI-Generated" label is returned
- Manually POST to `/submit` with clearly human text → confirm "Likely Human-Written" label
- Synthesize a score of 0.50 → confirm "Origin Uncertain" label
- POST to `/appeal` with the submission_id from step 1 → confirm status updates to "appealed" in `GET /status/<id>`
- POST to `/appeal` again on the same submission_id → confirm 400/409 error (duplicate appeal blocked)
- `GET /audit` → confirm the appealed entry appears with `appeal` sub-object populated
