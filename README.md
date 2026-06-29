# Provenance Guard

A Flask API that analyzes submitted text for AI-generation signals, returns a transparency label with a calibrated confidence score, and supports creator appeals. Built for AI 201, Project 4.

**Walkthrough:** [Loom demo](https://www.loom.com/share/5c9d939ca8ff4738a0cdb322bf8efa13)

---

## Architecture

A submission flows through two independent detection signals, a weighted confidence scorer, a label mapper, and an audit log before returning a response to the caller. An appeal does not re-run detection — it flags the existing audit entry for human review.

### Submission Flow

```
POST /submit
  │
  │  { text, creator_id }
  ▼
[Flask Route]
  │  generate submission_id, write audit log (status: "classified")
  │
  ├──────────────────────────────────────────────────────────────┐
  │                                                              │
  ▼                                                              ▼
[Signal 1: LLM Assessment]                        [Signal 2: Burstiness]
  text → Groq chat completion (JSON mode)           text → sentence tokenizer
  prompt: analyze AI probability                    CV of sentence lengths
  returns: ai_probability float → s1 ∈ [0,1]       inverted → s2 ∈ [0,1] or None
  │                                                              │
  └──────────────────────┬───────────────────────────────────────┘
                         │  (s1, s2)
                         ▼
              [Confidence Scorer]
                weighted average: 0.6×s1 + 0.4×s2
                (falls back to s1 if s2 is None)
                         │
                         ▼
               [Label Mapper]
                 threshold → label string
                         │
                         ▼
              [Audit Log Update]
                submission_id, score, signals, label, status
                         │
                         ▼
              [API Response]
                submission_id, confidence_score, label, signals, timestamp
```

### Appeal Flow

```
POST /appeal
  │
  │  { submission_id (or content_id), creator_reasoning }
  ▼
[Flask Route]
  │  validate submission_id exists
  │  validate not already appealed (409 if duplicate)
  │  validate reasoning ≥ 20 chars
  ▼
[Audit Log Update]
  submission.status → "under_review"
  submission.appeal → { appeal_id, reasoning, status: "pending_review", timestamp }
  │
  ▼
[API Response]
  appeal_id, submission_id, status: "pending_review", message, timestamp
```

---

## Detection Signals

### Signal 1 — LLM Assessment Score

The text is sent to Groq's LLaMA 3.1 8B model with a structured prompt asking it to assess the probability the text was AI-generated (`ai_probability`, float 0–1). The model returns a JSON object via JSON mode; the score is clamped to [0, 1].

**Why this signal:** Large language models have internalized the distributional properties of both human and AI writing across their training data. The same properties that make AI-generated text predictable — optimal token choices, consistent hedging language, parallel structure — are exactly what the model can identify analytically. This is semantically richer than surface heuristics.

**What it captures:** Vocabulary predictability, hedging language patterns ("it is important to note"), parallel structural repetition, over-qualified statements, register consistency.

**Blind spot:** Formal human writing — grant proposals, policy memos, academic abstracts — occupies the same high-probability region of the language model's distribution as AI-generated text. A PhD student writing in disciplinary register will trigger this signal.

**Weight:** 60% of the combined score.

---

### Signal 2 — Sentence Length Burstiness

The text is split into sentences on `.`, `!`, `?`. Sentence word counts are computed; the coefficient of variation (`std / mean`) is calculated. High CV (bursty, varied lengths) is human-like; low CV (uniform lengths) is AI-like. The raw CV is inverted via `1 / (1 + CV)` to produce a score in [0, 1] where 1.0 = AI-like. Returns `None` for texts with fewer than 5 sentences.

**Why this signal:** AI models trained under fluency objectives produce sentences of similar grammatical complexity. Human writers naturally alternate between short fragments and long elaborated sentences — they write with rhythm, not consistency. This structural variance is independent of vocabulary and provides a complementary signal to the LLM assessment.

**What it captures:** Structural uniformity, sentence length distribution, variance in grammatical complexity.

**Blind spot:** Polished or edited human writing loses natural burstiness. Journalistic writing that deliberately uses short sentences for clarity will score AI-like on this signal even when clearly human. Texts under 5 sentences fall back to Signal 1 only.

**Weight:** 40% of the combined score.

---

## Confidence Scoring

```
confidence_score = 0.60 × llm_score + 0.40 × burstiness_score
```

If `burstiness_score` is `None` (text has fewer than 5 sentences), the confidence score equals `llm_score` directly.

Signal 1 is weighted higher because it captures semantic and lexical properties that are more directly diagnostic of AI generation. Signal 2 is fast (no API call) and structurally independent, but noisier on short texts.

### Example Submissions

**High-confidence AI — formal policy-style text:**
```
"Artificial intelligence represents a transformative paradigm shift in modern
society. It is important to note that while the benefits of AI are numerous, it
is equally essential to consider the ethical implications. Furthermore,
stakeholders across various sectors must collaborate to ensure responsible
deployment."
```

| Signal | Score |
|---|---|
| LLM Assessment (s1) | 0.85 |
| Burstiness (s2) | 0.73 |
| **Combined confidence** | **0.80** |
| **Label** | **Likely AI-Generated** |

**Low-confidence human — casual conversational text:**
```
"ok so i finally tried that new ramen place downtown and honestly?
underwhelming. the broth was fine but they put WAY too much sodium in it and
i was thirsty for like three hours after. my friend got the spicy version and
said it was better. probably won't go back unless someone drags me there."
```

| Signal | Score |
|---|---|
| LLM Assessment (s1) | 0.06 |
| Burstiness (s2) | 0.61 |
| **Combined confidence** | **0.28** |
| **Label** | **Likely Human-Written** |

The high vs. low Signal 1 contrast drives the score separation. Signal 2 pulls the casual text upward from a near-zero s1 because its sentence lengths are moderately uniform — this is the documented blind spot for that signal. The 60/40 weighting means Signal 1 dominates, producing the correct final label.

---

## Transparency Labels

All three label variants are returned as the `label` field in every `POST /submit` response. The confidence percentage is rounded to the nearest 5% to avoid false precision.

**High-confidence AI result (score ≥ 0.70):**
> Likely AI-Generated — This content shows strong signals of automated authorship (~80% confidence). If this is your original work, you may submit an appeal.

**Uncertain result (score 0.30–0.69):**
> Origin Uncertain — Detection signals are mixed. This content may be human-written, AI-generated, or AI-assisted (~55% confidence). Results near this range are less reliable.

**High-confidence human result (score < 0.30):**
> Likely Human-Written — This content shows strong signals of human authorship (~28% confidence of AI origin). No action required.

Design decisions embedded in the label text:
- Every AI-flagged label names the appeal path directly, since false positives harm real writers
- The uncertain label explicitly names "AI-assisted" as a valid middle state
- The uncertain label warns that near-boundary results are less reliable, rather than overstating certainty
- No label uses the word "detected" — it implies certainty the system does not have

---

## Appeals Workflow

Any submitter with a `submission_id` from a prior `/submit` call can file an appeal.

**`POST /appeal`** accepts `submission_id` (or `content_id`) and `creator_reasoning` (minimum 20 characters). The system:
1. Validates the submission exists
2. Rejects duplicate appeals with `409 Conflict`
3. Updates the submission status to `"under_review"`
4. Writes an `appeal` sub-object into the audit entry with `appeal_id`, `creator_reasoning`, `status: "pending_review"`, and timestamp
5. Returns `appeal_id`, `submission_id`, `status: "pending_review"`, and a confirmation message

The confidence score and label are **not changed** on appeal. The audit entry is flagged for human review; the original signal scores and the creator's reasoning are visible together so a reviewer can judge whether the result was near a threshold boundary.

**Test:**
```bash
curl -s -X POST http://localhost:5000/appeal \
  -H "Content-Type: application/json" \
  -d '{"content_id": "YOUR-SUBMISSION-ID", "creator_reasoning": "I wrote this myself from personal experience. I am a non-native English speaker and my writing style may appear more formal than typical."}' \
  | python -m json.tool
```

---

## Rate Limiting

`POST /submit` is limited to **10 requests per minute** and **100 requests per day** per IP address, enforced by Flask-Limiter with in-memory storage. Exceeding the limit returns HTTP `429 Too Many Requests`.

**Rationale:** 10/minute covers a writer who splits a long document into paragraphs and submits them in sequence. It blocks a scripted flood without affecting any legitimate single-user workflow. 100/day is generous for individual use while preventing bulk automated scraping.

**Verification** — run while the server is running (sends 12 requests against the 10/minute limit):
```bash
for i in $(seq 1 12); do
  curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost:5000/submit \
    -H "Content-Type: application/json" \
    -d '{"text": "This is a test submission for rate limit testing purposes only and must be long enough to pass validation.", "creator_id": "ratelimit-test"}'
done
```

Expected output (first 10 succeed, last 2 are rate-limited):
```
200
200
200
200
200
200
200
200
200
200
429
429
```

---

## Audit Log

Every call to `POST /submit` writes a structured entry. `POST /appeal` updates that entry in place with an `appeal` sub-object.

**`GET /log`** returns the 50 most recent entries. Sample output with 3 entries (2 classified, 1 appealed):

```json
{
  "entries": [
    {
      "submission_id": "3f7a2b1e-9c4d-4a8b-b2e1-7f3c9d5e6a01",
      "creator_id": "test-user-1",
      "timestamp": "2026-06-24T20:14:33.412Z",
      "attribution": "likely_ai",
      "confidence": 0.8012,
      "llm_score": 0.85,
      "burstiness_score": 0.73,
      "label": "Likely AI-Generated — This content shows strong signals of automated authorship (~80% confidence). If this is your original work, you may submit an appeal.",
      "status": "classified"
    },
    {
      "submission_id": "7d2a9c5e-1b3f-4e7a-c5d2-8e4f0b6a3c92",
      "creator_id": "test-user-2",
      "timestamp": "2026-06-24T20:16:01.887Z",
      "attribution": "likely_human",
      "confidence": 0.2804,
      "llm_score": 0.06,
      "burstiness_score": 0.61,
      "label": "Likely Human-Written — This content shows strong signals of human authorship (~30% confidence of AI origin). No action required.",
      "status": "classified"
    },
    {
      "submission_id": "3f7a2b1e-9c4d-4a8b-b2e1-7f3c9d5e6a01",
      "creator_id": "test-user-1",
      "timestamp": "2026-06-24T20:14:33.412Z",
      "attribution": "likely_ai",
      "confidence": 0.8012,
      "llm_score": 0.85,
      "burstiness_score": 0.73,
      "label": "Likely AI-Generated...",
      "status": "under_review",
      "appeal": {
        "appeal_id": "b9e3d1a7-2c4f-4b8e-d1a3-9f5c0e7b2d14",
        "creator_reasoning": "I wrote this myself from personal experience. I am a non-native English speaker.",
        "status": "pending_review",
        "appeal_timestamp": "2026-06-24T20:18:45.203Z"
      }
    }
  ],
  "total": 3
}
```

---

## Known Limitations

**Formal and technical writing produces false positives.** Both signals are miscalibrated for this register. Signal 1 scores formal writing high because disciplinary vocabulary and hedging phrases ("it has been argued," "evidence suggests") occupy the same high-probability token distribution as AI output. Signal 2 scores it high because academic writing uses consistent sentence complexity. A literature review, a legal brief, or a grant proposal written by a human may confidently score as AI-generated. The appeal path is the only mitigation in the current system.

**Non-native English speakers may evade detection.** Unconventional collocations, calques from the writer's native language, and non-standard constructions produce low log probabilities — the LLM assessment reads them as surprising, pulling Signal 1 downward. AI-generated text lightly edited by a non-native speaker may score as human-written despite being mostly generated.

**Mixed-authorship documents are undetectable.** Both signals operate on the full text as a unit. A document where 20% is AI-generated — one AI-drafted paragraph embedded in human prose — will produce a diluted score that lands in the "Uncertain" range rather than flagging the AI segment.

---

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/submit` | Analyze text; returns submission_id, confidence_score, label, signals |
| `POST` | `/appeal` | File an appeal on a prior submission |
| `GET` | `/status/<submission_id>` | Get full record for a submission including any appeal |
| `GET` | `/log` | Return 50 most recent audit log entries |
| `GET` | `/health` | Liveness check |

**`POST /submit` request:**
```json
{ "text": "string (50–10,000 chars, required)", "creator_id": "string (optional)" }
```

**`POST /appeal` request:**
```json
{ "submission_id": "uuid", "creator_reasoning": "string (≥ 20 chars, required)" }
```
`content_id` is accepted as an alias for `submission_id`.

---

## Setup

```bash
git clone <repo>
cd ai201-project4-provenance-guard
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file in the repo root (never commit this):
```
GROQ_API_KEY=your_key_here
```

Run the server:
```bash
flask run
```

---

## Spec Reflection

**Where the spec helped most:** Writing out the three label variants in full before touching implementation code turned out to be essential. When it came time to implement `build_label()`, there was nothing to decide — the function was encoding already-written strings into threshold ranges. The spec also defined every API response shape before any route was written, which meant each route was implementing a known contract rather than discovering its shape during coding.

**Where the implementation diverged:** Signal 1 in `planning.md` was named "Mean Token Log Probability" and described computing it from raw `logprobs` returned by the Groq API. In practice, Groq's chat completions API returns logprobs for tokens the model *generates* — not for the input text. Getting the model's probability distribution over input tokens would require either an echo-mode completion (not available in chat APIs) or a multi-call sliding-window approach that would be expensive for a web endpoint. The implementation pivoted to an LLM-as-judge approach: a structured prompt asks the model to return `{"ai_probability": float}` via JSON mode. This is conceptually equivalent — the model applies its knowledge of token distributions to make the same assessment — but the mechanism is different from what the spec described.

---

## AI Usage

**Instance 1 — Flask skeleton and Signal 1 (Milestone 3):**
I provided my `planning.md` detection signals section and architecture diagram and asked Claude Code to generate a Flask app skeleton with a working `compute_llm_score` function. The initial output used `logprobs=True` on the Groq API to extract raw per-token log probabilities. I overrode this: after reviewing the Groq API, I identified that `logprobs=True` on a chat completion returns probabilities for *generated* tokens, not input tokens — the function would have silently measured the wrong thing. I redirected to the LLM-as-judge approach with `response_format={"type": "json_object"}`, which produces reliable structured output and measures what the spec intended.

**Instance 2 — Signal 2 implementation (Milestone 4):**
I asked Claude Code to implement `compute_burstiness` following the spec: split sentences, compute coefficient of variation, invert to [0,1], return `None` for short texts. The initial version used `statistics.stdev()`, which raises `StatisticsError` on inputs with fewer than 2 data points. I revised it to use manual variance computation with an explicit guard at `len(sentences) < 5`, returning `None` rather than crashing. I also added a `mean_len == 0` guard for degenerate all-empty-sentence inputs. The structure matched the spec; the implementation needed hardening for edge inputs the model had not anticipated.
