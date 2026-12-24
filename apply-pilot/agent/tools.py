"""The agent's tools: plain Python functions that take simple inputs and return JSON-able dicts.

Claude does the judging (how well do the skills match? is the work interesting?).
These functions do everything that must be exact: hard rules, the final yes/maybe/no
decision, which projects go on the resume, and writing the log.
"""
import datetime
import json
from pathlib import Path

from rules import check_hard_rules as _check_hard_rules

HERE = Path(__file__).resolve().parent
RUNS = HERE.parent / "eval" / "agent_runs"

# Thresholds are first guesses. Tune them against the 50 labeled jobs, one change at a time.
YES_MIN = 65     # both skills and interest must be at least this for "yes"
MAYBE_MIN = 50   # one at least this, the other close: "maybe"


def get_profile():
    """Tool 1: the safe profile (skills, projects, interests, hard rules). No ID numbers."""
    return json.loads((HERE / "profile_public.json").read_text(encoding="utf-8"))


def check_hard_rules(job):
    """Tool 2: location, sponsorship, level and start-date rules. Exact, no AI."""
    return _check_hard_rules(job)


def score_fit(skills_score, interest_score, hard_rules_passed, confidence="medium", soft_flags=None):
    """Tool 3: turn Claude's two 0-100 scores into yes / maybe / no.

    the user's rule: skills first, then interest in the work. The thresholds live here in Python,
    not in the prompt, so the decision is the same every time for the same scores.
    """
    if not hard_rules_passed:
        return {"decision": "no", "why": "a hard rule failed"}
    if skills_score >= YES_MIN and interest_score >= YES_MIN:
        decision, why = "yes", "skills and interest both strong"
    elif skills_score >= MAYBE_MIN and interest_score >= MAYBE_MIN - 10:
        decision, why = "maybe", "decent skills match, interest or fit is borderline"
    else:
        decision, why = "no", "skills or interest too low"
    # When Claude says it is unsure, never drop the job: a wrong keep costs seconds, a wrong drop costs a job.
    if decision == "no" and confidence == "low" and skills_score >= MAYBE_MIN:
        decision, why = "maybe", "kept as maybe because the model was unsure"
    # Soft flags can lower a yes to a maybe, never a maybe to a no.
    if decision == "yes" and any(f.startswith("enrollment:") for f in (soft_flags or [])):
        decision, why = "maybe", "strong match, but a current-student requirement may not fit"
    return {"decision": decision, "why": why}


def pick_resume(role_family, mentions_participants=False):
    """Tool 4: which projects (and Experience section) go on the resume.

    From the labeled jobs: the user keeps the same four projects almost every time and swaps
    in a fifth for some roles. The Experience section is left off in that set.
    """
    projects = ["Project A", "Project B", "Project C", "Project D"]
    if "ux" in role_family.lower() or "product research" in role_family.lower():
        projects[projects.index("Project D")] = "UX research"
    return {"projects": projects, "include_experience": bool(mentions_participants),
            "note": "No existing resume .docx has exactly this project set; it must be built."}


def log_decision(job_id, decision, skills_score, interest_score, reason):
    """Tool 5: append one decision to eval/agent_runs/<date>.jsonl.

    This is NOT application_log.csv: that file records real applications, and a test run must
    never write there.
    """
    RUNS.mkdir(parents=True, exist_ok=True)
    entry = {"job_id": job_id, "decision": decision, "skills_score": skills_score,
             "interest_score": interest_score, "reason": reason}
    path = RUNS / f"{datetime.date.today()}.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return {"ok": True, "file": str(path)}


# What Claude sees: name, plain-English description, and the inputs each tool takes.
TOOL_SCHEMAS = [
    {"name": "get_profile",
     "description": "Get the user's skills, projects, interests and hard rules. Call this first.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "check_hard_rules",
     "description": "Check a posting against the user's hard rules (location, visa sponsorship refusal, level, start date). Always call this before scoring.",
     "input_schema": {"type": "object", "properties": {"job": {"type": "object", "properties": {
         "title": {"type": "string"}, "location": {"type": "string"},
         "remote_policy": {"type": "string"}, "text": {"type": "string"}}, "required": ["title", "text"]}},
         "required": ["job"]}},
    {"name": "score_fit",
     "description": "Turn your skills_score and interest_score (0-100 each) into a yes/maybe/no decision.",
     "input_schema": {"type": "object", "properties": {
         "skills_score": {"type": "integer"}, "interest_score": {"type": "integer"},
         "hard_rules_passed": {"type": "boolean"},
         "confidence": {"type": "string", "enum": ["low", "medium", "high"]}},
         "required": ["skills_score", "interest_score", "hard_rules_passed"]}},
    {"name": "pick_resume",
     "description": "Choose which projects and sections go on the resume for this role.",
     "input_schema": {"type": "object", "properties": {
         "role_family": {"type": "string"}, "mentions_participants": {"type": "boolean"}},
         "required": ["role_family"]}},
    {"name": "log_decision",
     "description": "Record your final decision for this job. Call once, last.",
     "input_schema": {"type": "object", "properties": {
         "job_id": {"type": "string"}, "decision": {"type": "string", "enum": ["yes", "maybe", "no"]},
         "skills_score": {"type": "integer"}, "interest_score": {"type": "integer"},
         "reason": {"type": "string"}}, "required": ["job_id", "decision", "skills_score", "interest_score", "reason"]}},
]

DISPATCH = {"get_profile": get_profile, "check_hard_rules": check_hard_rules, "score_fit": score_fit,
            "pick_resume": pick_resume, "log_decision": log_decision}


def run_tool(name, args):
    """Run the tool Claude asked for and return its result as a JSON string."""
    return json.dumps(DISPATCH[name](**args))
