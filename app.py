import os
import json
import uuid
import re
from datetime import datetime, timezone
from flask import Flask, request, jsonify
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from groq import Groq
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["100 per hour"],
    storage_uri="memory://"
)

groq_client = Groq(api_key=os.getenv("GROQ_API_KEY"))

_audit_log = []


# ---------------------------------------------------------------------------
# Signal 1: LLM-based AI probability assessment
# Asks the model to analyze writing style, vocabulary, and structure.
# Returns float in [0.0, 1.0] where 1.0 = AI-generated, 0.0 = human-written.
# ---------------------------------------------------------------------------
def compute_llm_score(text):
    response = groq_client.chat.completions.create(
        model="llama-3.1-8b-instant",
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an expert at detecting AI-generated text. "
                    "Analyze the text's vocabulary choices, sentence structure, "
                    "hedging language, and stylistic patterns. "
                    'Respond ONLY with a JSON object: {"ai_probability": <float 0.0-1.0>} '
                    "where 1.0 = certainly AI-generated, 0.0 = certainly human-written."
                )
            },
            {
                "role": "user",
                "content": f"Analyze this text for AI-generation probability:\n\n{text}"
            }
        ],
        response_format={"type": "json_object"},
        temperature=0.1,
        max_tokens=50
    )
    data = json.loads(response.choices[0].message.content)
    score = float(data.get("ai_probability", 0.5))
    return max(0.0, min(1.0, score))


# ---------------------------------------------------------------------------
# Signal 2: Sentence length burstiness (coefficient of variation, inverted)
# High CV (varied lengths = human-like) → low score.
# Low CV (uniform lengths = AI-like) → high score.
# Returns None for texts with fewer than 5 sentences (unreliable sample).
# ---------------------------------------------------------------------------
def compute_burstiness(text):
    sentences = re.split(r'[.!?]+', text)
    sentences = [s.strip() for s in sentences if s.strip()]

    if len(sentences) < 5:
        return None

    lengths = [len(s.split()) for s in sentences]
    mean_len = sum(lengths) / len(lengths)

    if mean_len == 0:
        return None

    variance = sum((l - mean_len) ** 2 for l in lengths) / len(lengths)
    std_len = variance ** 0.5
    cv = std_len / mean_len

    # 1/(1+CV): CV=0 (uniform/AI) → 1.0, high CV (bursty/human) → approaches 0.0
    return max(0.0, min(1.0, 1.0 / (1.0 + cv)))


# ---------------------------------------------------------------------------
# Scoring and labeling
# ---------------------------------------------------------------------------
def compute_confidence(s1, s2):
    if s2 is None:
        return s1
    return 0.6 * s1 + 0.4 * s2


def build_label(score):
    pct = round(score * 20) * 5  # round to nearest 5%
    if score >= 0.70:
        return (
            f"Likely AI-Generated — This content shows strong signals of automated "
            f"authorship (~{pct}% confidence). If this is your original work, you may submit an appeal."
        )
    elif score >= 0.30:
        return (
            f"Origin Uncertain — Detection signals are mixed. This content may be "
            f"human-written, AI-generated, or AI-assisted (~{pct}% confidence). "
            "Results near this range are less reliable."
        )
    else:
        return (
            f"Likely Human-Written — This content shows strong signals of human "
            f"authorship (~{pct}% confidence of AI origin). No action required."
        )


def attribution_from_score(score):
    if score >= 0.70:
        return "likely_ai"
    elif score >= 0.30:
        return "uncertain"
    return "likely_human"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    data = request.get_json(silent=True)
    if not data or "text" not in data:
        return jsonify({"error": "Missing required field: text"}), 400

    text = data["text"].strip()
    creator_id = data.get("creator_id", "anonymous")

    if len(text) < 50:
        return jsonify({"error": "Text must be at least 50 characters"}), 400
    if len(text) > 10000:
        return jsonify({"error": "Text must be at most 10,000 characters"}), 400

    submission_id = str(uuid.uuid4())
    timestamp = datetime.now(timezone.utc).isoformat()

    llm_score = compute_llm_score(text)
    burstiness_score = compute_burstiness(text)
    confidence = compute_confidence(llm_score, burstiness_score)
    label = build_label(confidence)
    attribution = attribution_from_score(confidence)

    entry = {
        "submission_id": submission_id,
        "creator_id": creator_id,
        "timestamp": timestamp,
        "attribution": attribution,
        "confidence": round(confidence, 4),
        "llm_score": round(llm_score, 4),
        "burstiness_score": round(burstiness_score, 4) if burstiness_score is not None else None,
        "label": label,
        "status": "classified"
    }
    _audit_log.append(entry)

    return jsonify({
        "submission_id": submission_id,
        "confidence_score": round(confidence, 4),
        "label": label,
        "signals": {
            "llm_score": round(llm_score, 4),
            "burstiness_score": round(burstiness_score, 4) if burstiness_score is not None else None
        },
        "attribution": attribution,
        "timestamp": timestamp
    })


@app.route("/appeal", methods=["POST"])
def appeal():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Missing request body"}), 400

    # Accept submission_id or content_id (milestone uses content_id)
    submission_id = data.get("submission_id") or data.get("content_id")
    if not submission_id:
        return jsonify({"error": "Missing required field: submission_id (or content_id)"}), 400

    reasoning = data.get("creator_reasoning", "").strip()
    if len(reasoning) < 20:
        return jsonify({"error": "creator_reasoning must be at least 20 characters"}), 400

    entry = next((e for e in _audit_log if e["submission_id"] == submission_id), None)
    if entry is None:
        return jsonify({"error": "submission_id not found"}), 404

    if entry["status"] == "under_review":
        return jsonify({"error": "An appeal has already been filed for this submission"}), 409

    appeal_id = str(uuid.uuid4())
    appeal_timestamp = datetime.now(timezone.utc).isoformat()

    entry["status"] = "under_review"
    entry["appeal"] = {
        "appeal_id": appeal_id,
        "creator_reasoning": reasoning,
        "status": "pending_review",
        "appeal_timestamp": appeal_timestamp
    }

    return jsonify({
        "appeal_id": appeal_id,
        "submission_id": submission_id,
        "status": "pending_review",
        "message": "Your appeal has been received and is pending review.",
        "timestamp": appeal_timestamp
    })


@app.route("/status/<submission_id>")
def get_status(submission_id):
    entry = next((e for e in _audit_log if e["submission_id"] == submission_id), None)
    if entry is None:
        return jsonify({"error": "submission_id not found"}), 404
    return jsonify(entry)


@app.route("/log")
def get_log():
    return jsonify({
        "entries": _audit_log[-50:],
        "total": len(_audit_log)
    })


if __name__ == "__main__":
    app.run(debug=True)
