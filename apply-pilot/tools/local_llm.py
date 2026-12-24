"""Score one job description with a free local model (Ollama), following the user's rubric.

The rubric comes straight from the project's own files, so editing
application_rules.md changes the scoring too:
  - application_rules.md: hard gates, the 45/30/15/10 score, feasibility, flags
  - resume_routing.md: which resume variant fits
  - agent_handoff_brief.md section 5: what to apply to

To make a small model judge like Claude did, every prompt also carries a few
worked examples of SIMILAR postings that Claude already scored (job_pool.csv,
reviewed_jobs.csv), plus any corrections the user saved with
`screening.py correct`. Their corrections always win.

The model only fills in the breakdown. Python adds up the score and applies
the gate, so the arithmetic and thresholds can never drift.
"""
import csv
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "dashboard"
CORRECTIONS = DASHBOARD / "score_corrections.csv"

RESUME_VARIANTS = [
    "General", "General_WithExperience", "ResearchAssistant", "ResearchAssistant_WithExperience",
    "UXResearch", "UXResearch_WithExperience", "PeopleAnalytics",
]
FEASIBILITY = ["Feasible", "Stretch", "Blocked"]
CONFIDENCE = ["high", "medium", "low"]
SUBSCORES = {"score_responsibilities": 45, "score_skills": 30, "score_level": 15, "score_domain": 10}

# What the model must return. Ollama enforces this shape ("structured outputs").
SCHEMA = {
    "type": "object",
    "properties": {
        "hard_gate": {"type": "string"},
        "start_date_stated": {"type": "string"},
        "responsibilities_why": {"type": "string"},
        "score_responsibilities": {"type": "integer"},
        "skills_why": {"type": "string"},
        "score_skills": {"type": "integer"},
        "level_why": {"type": "string"},
        "score_level": {"type": "integer"},
        "domain_why": {"type": "string"},
        "score_domain": {"type": "integer"},
        "feasibility": {"type": "string", "enum": FEASIBILITY},
        "feasibility_why": {"type": "string"},
        "role_family": {"type": "string"},
        "level": {"type": "string"},
        "location": {"type": "string"},
        "remote_policy": {"type": "string"},
        "resume_variant": {"type": "string", "enum": RESUME_VARIANTS},
        "why_matched": {"type": "string"},
        "flags": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": CONFIDENCE},
    },
    "required": [
        "hard_gate", "start_date_stated", "responsibilities_why", "score_responsibilities",
        "skills_why", "score_skills", "level_why", "score_level", "domain_why", "score_domain",
        "feasibility", "feasibility_why", "role_family", "level", "location", "remote_policy",
        "resume_variant", "why_matched", "flags", "confidence",
    ],
}

STOPWORDS = {"and", "or", "of", "the", "a", "an", "to", "for", "in", "at", "&", "-", "/", "i", "ii", "with"}


# ---------------------------------------------------------------------------
# Rubric, built from the project's own documents
# ---------------------------------------------------------------------------

def section(text, start, end=None):
    """The part of a markdown file from the heading `start` up to heading `end`."""
    i = text.find(start)
    if i < 0:
        return ""
    j = text.find(end, i + len(start)) if end else -1
    return text[i: j if j > 0 else len(text)].strip()


def build_rubric(today):
    rules = (ROOT / "application_rules.md").read_text(encoding="utf-8")
    routing = (ROOT / "resume_routing.md").read_text(encoding="utf-8")
    brief = (ROOT / "agent_handoff_brief.md").read_text(encoding="utf-8")
    parts = [
        f"Today is {today}. The candidate is a student looking for entry-level jobs and internships. "
        "<one sentence about work authorization, if it matters for scoring>. They work 10-12 hours/week during term.",
        "Location rule (The user, updated 2026-11-30): hybrid or onsite jobs in Metroville, "
        "Northport or Westbrook County, or within 50 miles of Baytown (including Bridgetown "
        "and Harborview), are fine. Fully remote "
        "anywhere in the US is fine. Hybrid or onsite jobs anywhere else in the US are NOT Blocked "
        "for location: score them as usual, mark them Stretch and take 10 points off.",
        section(brief, "## 5. What to apply to", "## 6."),
        section(rules, "### Step 1: Hard gates", "### Decision Logging"),
        section(rules, "What the user actually brings", "The Skip list below"),
        section(routing, "## Variant Selection Is JD-Driven", "## Resume Variants"),
        "Resume variants: use the _WithExperience file only when the job involves "
        "participants, sessions, recruitment, working directly with people or explaining "
        "material to non-experts. PeopleAnalytics is always the plain file.",
    ]
    return "\n\n".join(p for p in parts if p)


INSTRUCTIONS = """You score ONE job posting for the user using the rules above.

Return JSON only, with these fields:
- hard_gate: "" if no Step 1 hard gate applies; otherwise which one, quoting the posting.
  Only gate on clear evidence written in the posting. Unsure = "".
  Ignore the "closed", "posted more than 24 hours ago" and "duplicate" gates;
  the script checks those itself.
- start_date_stated: the start date or season exactly as the posting states it, or "".
- For each dimension, first a one-line reason (…_why), then the points:
  score_responsibilities 0-45, score_skills 0-30, score_level 0-15, score_domain 0-10.
  Score the described WORK, not the title.
- feasibility: Feasible, Stretch or Blocked (Step 3), with feasibility_why.
- role_family, level, location, remote_policy: short labels taken from the posting.
- resume_variant: the best fit from the allowed list.
- why_matched: 1-3 sentences naming the specific responsibilities that match.
- flags: every flag from the Flags list that applies (sponsorship, start date vs
  graduation date, hours, travel, skills to learn, academic credit, unpaid).
- confidence: high, medium or low. Say low whenever the posting is vague, the work
  is borderline, or you are guessing about a gate or location.

Never invent facts that are not in the posting."""


# ---------------------------------------------------------------------------
# Worked examples from Claude's past scoring and the user's corrections
# ---------------------------------------------------------------------------

def words(title):
    return {w for w in re.findall(r"[a-z]+", title.lower()) if w not in STOPWORDS}


def similarity(a, b):
    a, b = words(a), words(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def read_rows(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def linkedin_id(url):
    match = re.search(r"/jobs/view/(?:[^/]*?-)?(\d+)", url or "")
    return match.group(1) if match else url


def load_examples():
    """Every past judgement that can serve as a worked example."""
    examples = {"kept": [], "rejected": [], "corrections": []}
    for r in read_rows(DASHBOARD / "job_pool.csv"):
        if r.get("fit_score", "").isdigit() and len(r.get("notes", "")) > 40:
            examples["kept"].append({
                "id": linkedin_id(r["job_url"]), "title": r["job_title"],
                "text": f"{r['job_title']} @ {r['company']} -> Claude scored {r['fit_score']}, "
                        f"{r['feasibility']}, presented. Why: {r['notes'][:350]}",
            })
    for r in read_rows(DASHBOARD / "reviewed_jobs.csv"):
        if r.get("outcome") in ("below_threshold", "blocked") and r.get("reason"):
            examples["rejected"].append({
                "id": r["job_id"], "title": r["job_title"],
                "text": f"{r['job_title']} @ {r['company']} -> Claude: {r['outcome']}. "
                        f"Why: {r['reason'][:300]}",
            })
    for r in read_rows(CORRECTIONS):
        examples["corrections"].append({
            "id": r["job_id"], "title": r["job_title"],
            "text": f"{r['job_title']} @ {r['company']} -> USER corrected the score to "
                    f"{r['user_score']} (model had said {r['local_score'] or '?'}"
                    f"{', ' + r['feasibility'] if r.get('feasibility') else ''}). Why: {r['why']}",
        })
    return examples


def pick_examples(examples, title, exclude_id="", k=6):
    """The most similar past postings: half kept, half rejected, plus the user's corrections."""
    def top(pool, n):
        ranked = sorted((e for e in pool if e["id"] != exclude_id),
                        key=lambda e: similarity(title, e["title"]), reverse=True)
        return ranked[:n]

    chosen = top(examples["corrections"], 3)
    chosen += top(examples["kept"], (k + 1) // 2) + top(examples["rejected"], k // 2)
    return [e["text"] for e in chosen]


def build_messages(posting, examples, today, exclude_id=""):
    """Chat messages for one posting: rubric + worked examples + the posting itself."""
    shots = pick_examples(examples, posting["job_title"], exclude_id, posting.get("k", 6))
    system = build_rubric(today) + "\n\n" + INSTRUCTIONS
    if shots:
        system += ("\n\nPast decisions on similar postings. Match this judgement; "
                   "The user's corrections override Claude's:\n- " + "\n- ".join(shots))
    user = (f"Title: {posting['job_title']}\nCompany: {posting['company']}\n"
            f"Posted: {posting.get('posted_age', '')}\n\nPosting text:\n{posting['text'][:12000]}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------
# Calling Ollama and checking the answer
# ---------------------------------------------------------------------------

MAX_ANSWER_TOKENS = 2500   # a normal answer is well under 1,000 tokens
ANSWER_TIMEOUT = 300       # seconds; a normal answer takes about 25


def call_ollama(cfg, messages, model=None):
    body = {
        "model": model or cfg["model"],
        "messages": messages,
        "stream": False,
        "format": SCHEMA,
        # num_predict caps the answer's length. Without it qwen3 sometimes rambles on for 10+ minutes
        # (2026-12-01: one answer took 327 s and came back as nonsense; the next never finished).
        "options": {"temperature": 0, "num_ctx": 16384, "num_predict": MAX_ANSWER_TOKENS},
    }
    # Only sent when set in config.toml, since some models reject it.
    if "think" in cfg:
        body["think"] = bool(cfg["think"])
    request = urllib.request.Request(
        cfg["ollama_url"].rstrip("/") + "/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=ANSWER_TIMEOUT) as response:
        return json.loads(response.read())["message"]["content"]


def clean(raw):
    """Parse and sanity-check the model's JSON; raise ValueError if it's unusable."""
    data = json.loads(raw)
    missing = [k for k in SCHEMA["required"] if k not in data]
    if missing:
        raise ValueError(f"model answer is missing {missing}")
    for key, top in SUBSCORES.items():
        data[key] = max(0, min(top, int(data[key])))
    if data["feasibility"] not in FEASIBILITY:
        data["feasibility"] = "Stretch"
    if data["confidence"] not in CONFIDENCE:
        data["confidence"] = "low"
    if data["resume_variant"] not in RESUME_VARIANTS:
        data["resume_variant"] = "General"
    if not isinstance(data["flags"], list):
        data["flags"] = [str(data["flags"])]
    # Python adds the score up; the model never states a total.
    data["fit_score"] = sum(data[key] for key in SUBSCORES)
    return data


def score_posting(cfg, posting, examples, today, model=None, exclude_id=""):
    """Score one posting. Retries once if the model returns broken JSON."""
    messages = build_messages(posting, examples, today, exclude_id)
    last_error = None
    for _ in range(2):
        try:
            return clean(call_ollama(cfg, messages, model))
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            last_error = error
    raise ValueError(f"model gave an unusable answer twice: {last_error}")
