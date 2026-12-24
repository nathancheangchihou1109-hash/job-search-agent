"""Reviewer for the free local agent: open each queued posting, gate it, score it, record it.

  python tools/local_review.py                    # review today's queue
  python tools/local_review.py --rescore --models qwen3:14b,gemma3:12b --n 40
                                                  # bake-off: compare models with Claude's past scores

How a posting is judged, cheapest check first:
  1. Plain rules in Python: closed, too old,
     "minimum N years of experience" with N >= 2.
  2. The v3 judge (agent/run_agent.py, since 2026-12-02): hard rules in Python,
     the local model gives a skills and an interest score, Python decides
     yes / maybe / no. Maybes go to job_pool.csv marked MAYBE: a wrong keep
     costs the user a few seconds, a wrong drop can cost them a good job.
     (judge = "old" in config.toml brings back tools/local_llm.py's four-part
     rubric instead, with v3 beside it as a shadow.)

Everything is written through `screening.py record`. Full model answers go to
dashboard/local_scores_<date>.jsonl so any decision can be checked later.
"""
import argparse
import csv
import datetime
import json
import random
import re
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_llm  # noqa: E402
import screening  # noqa: E402
from local_browser import Browser, Stopped  # noqa: E402
from local_config import ROOT, load_config, screening_cmd  # noqa: E402
from local_search import search_window  # noqa: E402

DASHBOARD = ROOT / "dashboard"
JD_CACHE = DASHBOARD / "jd_cache"
MONTHS_AFTER_JAN = r"feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sept?(ember)?|oct(ober)?|nov(ember)?|dec(ember)?"
PREFERRED_WORDS = re.compile(r"prefer|ideal|plus|nice to have|bonus|desired|equivalent|or a (bachelor|master)", re.I)
REQUIRED_WORDS = re.compile(r"minimum|at least|required|requires|must have", re.I)
YEARS_RE = re.compile(r"(\d+)\s*\+?\s*(?:(?:-|–|to)\s*\d+\s*)?\+?\s*years?", re.I)


# ---------------------------------------------------------------------------
# Plain-rule hard gates (no model needed)
# ---------------------------------------------------------------------------

def starts_too_late(text):
    """True if this text states a start (or season) after January 2027."""
    lowered = text.lower()
    if re.search(r"\b20(2[89]|[3-9]\d)\b", lowered):
        return True
    if "2027" not in lowered:
        return False
    if re.search(r"\b(summer|fall|autumn)\b", lowered):
        return True
    return bool(re.search(rf"\b({MONTHS_AFTER_JAN})\b", lowered))


def start_gate(jd_text, start_stated=""):
    """Reason string if the posting starts after January 2027, else ''."""
    # Season + 2027 anywhere in the posting is clear on its own.
    match = re.search(r"\b(summer|fall|autumn)\s+(of\s+)?2027\b|\b2027\s+(summer|fall)\b", jd_text, re.I)
    if match:
        return f"start date after January 2027 ('{match.group(0)}')"
    # A month + 2027 only counts near words about starting; otherwise it may be a deadline.
    for sentence in re.split(r"(?<=[.!?\n])", jd_text):
        if re.search(r"\b(start|begin|commence|program (runs|dates)|internship (runs|dates)|run from)", sentence, re.I) \
                and starts_too_late(sentence):
            return f"start date after January 2027 ('{sentence.strip()[:120]}')"
    if start_stated and starts_too_late(start_stated):
        return f"start date after January 2027 ('{start_stated[:120]}')"
    return ""


def experience_gate(jd_text):
    """Reason string if the posting clearly REQUIRES 2+ years of experience, else ''."""
    for sentence in re.split(r"(?<=[.!?\n])", jd_text):
        if "experience" not in sentence.lower() or not REQUIRED_WORDS.search(sentence):
            continue
        if PREFERRED_WORDS.search(sentence):
            continue
        for match in YEARS_RE.finditer(sentence):
            if int(match.group(1)) >= 2:
                return f"requires {match.group(0).strip()} of experience ('{sentence.strip()[:120]}')"
    return ""


# ---------------------------------------------------------------------------
# Turning a model answer into an outcome (the gate table lives here, not in the model)
# ---------------------------------------------------------------------------

def gate_outcome(score, feasibility):
    """application_rules.md Step 4."""
    if feasibility == "Blocked":
        return "blocked"
    floor = 50 if feasibility == "Feasible" else 55
    return "presented" if score >= floor else "below_threshold"


def decide(result, rule_gate=""):
    """Return (outcome, maybe, reason, extra_flags) for one scored posting."""
    flags = []
    if rule_gate:
        return "hard_gate", False, rule_gate, flags
    score, feasibility, confidence = result["fit_score"], result["feasibility"], result["confidence"]

    if result["hard_gate"].strip():
        # Trust the model's gate only when it is sure; otherwise score it and flag it.
        if confidence == "high":
            return "hard_gate", False, result["hard_gate"][:200], flags
        flags.append(f"model suspected a hard gate: {result['hard_gate'][:120]}")
    if feasibility == "Blocked" and confidence == "low":
        feasibility = "Stretch"
        flags.append(f"model unsure it is blocked: {result['feasibility_why'][:120]}")
    result["feasibility"] = feasibility

    outcome = gate_outcome(score, feasibility)
    if outcome == "presented":
        return outcome, False, "", flags
    if outcome == "blocked":
        return outcome, False, f"{score}/Blocked: {result['feasibility_why'][:180]}", flags
    floor = 50 if feasibility == "Feasible" else 55
    # Lean toward keeping: close calls and unsure answers go to the user as MAYBE.
    if score >= floor - 5 or (confidence == "low" and score >= 40):
        return "presented", True, "", flags
    return outcome, False, f"{score}/{feasibility} under the gate: {result['responsibilities_why'][:160]}", flags


def priority_label(score, maybe):
    if maybe:
        return "Low"
    return "High" if score >= 80 else "Medium" if score >= 65 else "Low"


def elsewhere_location(location, remote_policy):
    """The location if it's on-site/hybrid outside the user's areas (v3's location rule), else ''."""
    try:
        sys.path.insert(0, str(ROOT / "agent"))
        from rules import location_check
    except Exception:
        return ""
    status, _ = location_check(location or "", remote_policy or "")
    return (location or "location unknown") if status == "violation" else ""


def record_payload(url, facts, result, outcome, maybe, reason, flags, model):
    payload = {"job_url": url, "posted_age": facts["posted_age"], "still_open": facts["still_open"],
               "outcome": outcome, "rejection_reason": reason}
    if result:
        payload.update({k: result[k] for k in ("fit_score", *local_llm.SUBSCORES, "feasibility")})
    if outcome == "presented":
        all_flags = result["flags"] + flags
        notes = ("MAYBE (local model unsure, worth a look): " if maybe else "") + result["why_matched"]
        # On-site/hybrid outside Metroville, Northport, Westbrook and Baytown: say where, first (rule of 2026-11-30).
        where = elsewhere_location(result["location"], result["remote_policy"])
        if where:
            notes = f"ELSEWHERE: {where}. " + notes
        if all_flags:
            notes += " Flags: " + "; ".join(all_flags) + "."
        notes += f" [Scored locally by {model}, confidence {result['confidence']}.]"
        payload["job_pool"] = {
            "role_family": result["role_family"], "level": result["level"],
            "location": result["location"], "remote_policy": result["remote_policy"],
            "priority": priority_label(result["fit_score"], maybe),
            "resume_variant": result["resume_variant"],
            "next_action": "The user to review" + (" (MAYBE)" if maybe else ""),
            "notes": notes,
        }
    return payload


def resume_variant_for(role_family):
    """The closest existing resume file for v3's role family (resume_routing.md names)."""
    family = (role_family or "").lower()
    if "ux" in family or "product research" in family:
        return "UXResearch"
    if "people" in family or "hr" in family.split():
        return "PeopleAnalytics"
    if "research" in family:
        return "ResearchAssistant"
    return "General"


def decide_v3(v3, elsewhere):
    """Return (outcome, maybe, reason) for a v3 answer, in screened_log's outcome names."""
    if elsewhere:
        # On-site/hybrid outside the user's areas: judged with the location rule ignored.
        decision = elsewhere
    elif v3["hard_rule_violations"]:
        return "hard_gate", False, "; ".join(v3["hard_rule_violations"])[:200]
    else:
        decision = v3["decision"]
    if decision in ("yes", "maybe"):
        return "presented", decision == "maybe", ""
    return "below_threshold", False, (f"skills {v3['skills_score']}, interest {v3['interest_score']}: "
                                      f"{v3['reason']}")[:200]


def v3_payload(url, facts, v3, location, workplace, elsewhere, outcome, maybe, reason, model):
    """screened_log / job_pool fields for a posting judged by v3.

    fit_score holds v3's skills score (0-100). The four rubric sub-scores stay empty: v3 doesn't
    use them. Feasibility is Stretch when the job is elsewhere or v3 raised a flag, else Feasible."""
    feasibility = "Stretch" if elsewhere or v3["flags"] else "Feasible"
    payload = {"job_url": url, "posted_age": facts["posted_age"], "still_open": facts["still_open"],
               "outcome": outcome, "rejection_reason": reason}
    if outcome != "hard_gate":
        payload.update({"fit_score": v3["skills_score"], "feasibility": feasibility})
    if outcome == "presented":
        notes = ("MAYBE (worth a look): " if maybe else "") + v3["reason"]
        if elsewhere:
            notes = f"ELSEWHERE: {location or 'location unknown'}. " + notes
        if v3["flags"]:
            notes += " Flags: " + "; ".join(v3["flags"]) + "."
        if v3.get("projects"):
            notes += " Projects: " + ", ".join(v3["projects"]) + "."
        notes += (f" [Rated locally by v3 ({model}): skills {v3['skills_score']}, interest "
                  f"{v3['interest_score']}, confidence {v3['confidence']}.]")
        payload["job_pool"] = {
            "role_family": v3.get("role_family", ""), "level": "", "location": location,
            "remote_policy": workplace, "priority": priority_label(v3["skills_score"], maybe),
            "resume_variant": resume_variant_for(v3.get("role_family", "")),
            "next_action": "The user to review" + (" (MAYBE)" if maybe else ""),
            "notes": notes,
        }
    return payload


def record(payload):
    proc = subprocess.run(screening_cmd("record"), input=json.dumps(payload), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"record failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def append_jsonl(path, entry):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


# ---------------------------------------------------------------------------
# Reading postings (with a cache, so the bake-off never re-opens a page)
# ---------------------------------------------------------------------------

def cached_posting(browser, url):
    jid = screening.job_id(url)
    JD_CACHE.mkdir(exist_ok=True)
    path = JD_CACHE / f"{jid}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")), False
    facts = browser.read_posting(url)
    path.write_text(json.dumps(facts), encoding="utf-8")
    return facts, True


# ---------------------------------------------------------------------------
# Shadow run: the v3 judge (agent/) decides each posting too, but only logs its answer
# ---------------------------------------------------------------------------

SHADOW_COLS = ["date", "job_url", "job_title", "company", "old_decision", "old_score",
               "v3_decision", "v3_skills", "v3_interest", "v3_violations", "v3_flags", "v3_reason",
               "YOUR_fit", "YOUR_reason", "location", "elsewhere_decision"]


def old_decision(outcome, maybe):
    """The old judge's outcome in v3's yes / maybe / no terms."""
    if outcome == "presented":
        return "maybe" if maybe else "yes"
    return "no"


def ask_v3(cfg, row, facts, judge=None):
    """Run the v3 judge (agent/run_agent.py) on one saved posting.

    Returns (v3, location, workplace, elsewhere). `elsewhere` is v3's answer with ONLY the location
    rule ignored, for on-site/hybrid jobs outside the user's areas (listed, not rejected, since
    2026-11-30); it is '' for every other job. Ollama errors are raised to the caller."""
    sys.path.insert(0, str(ROOT / "agent"))
    import functools
    import run_agent
    location, workplace = run_agent.page_location(facts["text"])
    job = {"job_id": screening.job_id(row["job_url"]), "title": row["job_title"], "company": row["company"],
           "location": location, "remote_policy": workplace, "text": facts["text"],
           "model_text": run_agent.clean_posting(facts["text"])}
    judge = judge or functools.partial(run_agent.judge_ollama, model=cfg["model"], url=cfg["ollama_url"])
    v3 = run_agent.run_job_structured(job, judge=judge)
    elsewhere = ""
    violations = v3["hard_rule_violations"]
    if violations and all(v.startswith("location:") for v in violations):
        elsewhere = run_agent.tools.score_fit(v3["skills_score"], v3["interest_score"], True,
                                              v3.get("confidence", "medium"), v3["flags"])["decision"]
    return v3, location, workplace, elsewhere


def shadow_v3(cfg, row, facts, outcome, maybe, result, path=None, judge=None):
    """Ask the v3 judge about the same posting and append both answers to the shadow file.
    Any failure is printed and ignored: the shadow must never break the daily run."""
    try:
        v3, location, workplace, elsewhere = ask_v3(cfg, row, facts, judge)
    except Exception as error:
        print(f"  (v3 shadow skipped: {error})")
        return None
    return log_v3(row, v3, location, workplace, elsewhere, old_decision(outcome, maybe),
                  result["fit_score"] if result else "", path)


def log_v3(row, v3, location, workplace, elsewhere, old="", old_score="", path=None):
    """Append one v3 answer to dashboard/shadow_v3_<date>.csv (compare mode reads this file).
    `old` is the old judge's answer, or '' when v3 is the only judge."""
    entry = {"location": f"{location} ({workplace})" if workplace else location, "elsewhere_decision": elsewhere,
             "date": screening.today(), "job_url": row["job_url"], "job_title": row["job_title"],
             "company": row["company"], "old_decision": old,
             "old_score": old_score, "v3_decision": v3["decision"],
             "v3_skills": v3["skills_score"], "v3_interest": v3["interest_score"],
             "v3_violations": " | ".join(v3["hard_rule_violations"]), "v3_flags": " | ".join(v3["flags"]),
             "v3_reason": v3["reason"], "YOUR_fit": "", "YOUR_reason": ""}
    path = path or DASHBOARD / f"shadow_v3_{screening.today()}.csv"
    if path.exists():
        # A file started before new columns were added: rewrite it with the current header.
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            old_rows, header = list(reader), reader.fieldnames
        if header != SHADOW_COLS:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=SHADOW_COLS, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(old_rows)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SHADOW_COLS)
        if new:
            writer.writeheader()
        writer.writerow(entry)
    return entry


# ---------------------------------------------------------------------------
# Daily review
# ---------------------------------------------------------------------------

def queued_rows(skip):
    _, rows = screening.read_csv(screening.SCREENED_LOG)
    queued = [r for r in rows if r["date"] == screening.today() and r["outcome"] == screening.QUEUED
              and screening.job_id(r["job_url"]) not in skip]
    queued.sort(key=screening.priority, reverse=True)
    return queued


def review_queue(cfg, weekly=False):
    """Open, gate, score and record every posting in today's queue. Returns an exit code."""
    screening.max_age_days = search_window(weekly, cfg["weekly_day"])
    use_v3 = cfg.get("judge", "v3") == "v3"
    examples = [] if use_v3 else local_llm.load_examples()
    today = screening.today()
    audit = DASHBOARD / f"local_scores_{today}.jsonl"
    tried, opened = set(), 0
    timeouts_in_a_row = 0   # see the TimeoutError handler below

    try:
        with Browser(cfg) as browser:
            while opened < cfg["daily_cap"]:
                rows = queued_rows(tried)
                if not rows:
                    print("Queue is empty.")
                    break
                row = rows[0]
                url, jid = row["job_url"], screening.job_id(row["job_url"])
                tried.add(jid)
                try:
                    facts, fresh = cached_posting(browser, url)
                except Stopped:
                    raise
                except Exception as error:
                    print(f"  could not load {url}: {error}")
                    continue
                opened += 1

                # 1. Plain-rule gates.
                text = facts["text"]
                rule_gate = ""
                if facts["still_open"] == "no":
                    outcome, reason = "closed", "posting says no longer accepting applications"
                elif facts["posted_age"] and screening.is_too_old(facts["posted_age"]):
                    outcome, reason = "too_old", f"page shows {facts['posted_age']}"
                else:
                    outcome, reason = "", ""
                    # v3 runs its own experience rules, so this check is only for the old judge.
                    if not use_v3:
                        rule_gate = experience_gate(text)

                result, maybe, flags = None, False, []
                v3 = None
                if not outcome and not rule_gate:
                    # 2. The local model scores it.
                    started = time.time()
                    try:
                        if use_v3:
                            v3, location, workplace, elsewhere = ask_v3(cfg, row, facts)
                        else:
                            posting = {"job_title": row["job_title"], "company": row["company"],
                                       "posted_age": facts["posted_age"] or row["posted_age"], "text": text,
                                       "k": cfg["examples_per_posting"]}
                            result = local_llm.score_posting(cfg, posting, examples, today)
                    except urllib.error.URLError as error:
                        print(f"STOPPED: cannot reach Ollama at {cfg['ollama_url']} ({error}). "
                              "Is the Ollama app running?")
                        return 3
                    except (TimeoutError, ConnectionError) as error:
                        # One stuck answer: skip this job (it stays queued) and go on. Two in a row
                        # usually means the computer slept or Ollama hung, so stop cleanly.
                        timeouts_in_a_row += 1
                        if timeouts_in_a_row >= 2:
                            print(f"STOPPED: Ollama did not answer twice in a row ({error!r}). Restart the "
                                  "Ollama app, then run `python tools/local_review.py` again today.")
                            return 3
                        print(f"  skipped (Ollama took too long): {row['job_title']} | {row['company']}")
                        continue
                    except (ValueError, KeyError, TypeError) as error:
                        print(f"  model failed on {url}: {error}")
                        continue
                    timeouts_in_a_row = 0
                    seconds = round(time.time() - started, 1)
                    if use_v3:
                        outcome, maybe, reason = decide_v3(v3, elsewhere)
                        log_v3(row, v3, location, workplace, elsewhere)
                        append_jsonl(audit, {"job_url": url, "model": cfg["model"], "judge": "v3",
                                             "seconds": seconds, "outcome": outcome, "maybe": maybe, "result": v3})
                    else:
                        outcome, maybe, reason, flags = decide(result, rule_gate)
                        append_jsonl(audit, {"job_url": url, "model": cfg["model"], "seconds": seconds,
                                             "outcome": outcome, "maybe": maybe, "result": result})
                elif rule_gate:
                    outcome, reason = "hard_gate", rule_gate

                # Old-judge mode only: v3 looks at the same posting but only logs (closed/too-old pages skipped).
                if not use_v3 and cfg.get("shadow_v3") and outcome not in ("closed", "too_old"):
                    shadow = shadow_v3(cfg, row, facts, outcome, maybe, result)
                    # For elsewhere jobs (on-site/hybrid outside the user's areas), compare v3's answer with
                    # the location rule ignored: those are listed, not rejected, since 2026-11-30.
                    v3_says = (shadow["elsewhere_decision"] or shadow["v3_decision"]) if shadow else ""
                    if shadow and v3_says != shadow["old_decision"]:
                        where = f" [elsewhere: {shadow['location']}]" if shadow["elsewhere_decision"] else ""
                        print(f"  v3 says {v3_says} (old says {shadow['old_decision']}){where}")

                if v3:
                    payload = v3_payload(url, facts, v3, location, workplace, elsewhere, outcome, maybe, reason,
                                         cfg["model"])
                    shown = f"{v3['skills_score']}/{v3['interest_score']}" + (f" [elsewhere: {location}]" if elsewhere else "")
                else:
                    payload = record_payload(url, facts, result, outcome, maybe, reason, flags, cfg["model"])
                    shown = result["fit_score"] if result else "-"
                print(f"  {outcome}{' (MAYBE)' if maybe else ''} | {shown} | {row['job_title']} | {row['company']}")
                record(payload)
                if fresh:
                    browser.pause()
    except Stopped as stop:
        print(f"STOPPED: {stop}. Reviewed {opened} postings before stopping.")
        return 2
    if opened >= cfg["daily_cap"]:
        print(f"Daily cap of {cfg['daily_cap']} reached; the rest stay queued for tomorrow.")
    return 0


# ---------------------------------------------------------------------------
# Bake-off: compare local models against Claude's past scores
# ---------------------------------------------------------------------------

def calibration_set(n, seed=7):
    """Postings Claude already judged: about 60% presented, 40% rejected."""
    kept, rejected = [], []
    for r in local_llm.read_rows(DASHBOARD / "job_pool.csv"):
        if r.get("fit_score", "").isdigit() and "linkedin.com/jobs/view/" in r.get("job_url", ""):
            kept.append({"url": r["job_url"], "title": r["job_title"], "company": r["company"],
                         "claude_score": int(r["fit_score"]), "claude_presented": True})
    for r in local_llm.read_rows(DASHBOARD / "reviewed_jobs.csv"):
        if r.get("outcome") in ("below_threshold", "blocked") and r["job_id"].isdigit():
            score = re.match(r"\s*(\d{1,3})\s*/", r.get("reason", ""))
            rejected.append({"url": f"https://www.linkedin.com/jobs/view/{r['job_id']}/",
                             "title": r["job_title"], "company": r["company"],
                             "claude_score": int(score.group(1)) if score else None,
                             "claude_presented": False})
    rng = random.Random(seed)
    n_kept = round(n * 0.6)
    return rng.sample(kept, min(n_kept, len(kept))) + rng.sample(rejected, min(n - n_kept, len(rejected)))


def rescore(cfg, models, n):
    """Score Claude's past postings with each model and print how well they agree."""
    sample = calibration_set(n)
    examples = local_llm.load_examples()
    today = screening.today()
    postings = []
    try:
        with Browser(cfg) as browser:
            for item in sample:
                try:
                    facts, fresh = cached_posting(browser, item["url"])
                except Stopped:
                    raise
                except Exception as error:
                    print(f"  skipped {item['url']}: {error}")
                    continue
                if len(facts["text"]) > 400:
                    postings.append((item, facts))
                if fresh:
                    browser.pause()
    except Stopped as stop:
        print(f"STOPPED: {stop}. Using the {len(postings)} postings already read.")

    out_rows, summary = [], []
    for model in models:
        gaps, agree, false_drops, seconds = [], 0, 0, []
        for item, facts in postings:
            posting = {"job_title": item["title"], "company": item["company"],
                       "posted_age": facts["posted_age"], "text": facts["text"], "k": cfg["examples_per_posting"]}
            started = time.time()
            try:
                result = local_llm.score_posting(cfg, posting, examples, today, model=model,
                                                 exclude_id=screening.job_id(item["url"]))
            except ValueError as error:
                print(f"  {model} failed on {item['title']}: {error}")
                continue
            seconds.append(time.time() - started)
            gate = start_gate(facts["text"], result["start_date_stated"]) or experience_gate(facts["text"])
            outcome, maybe, _, _ = decide(result, gate)
            presented = outcome == "presented"
            agree += presented == item["claude_presented"]
            false_drops += item["claude_presented"] and not presented
            if item["claude_score"] is not None:
                gaps.append(abs(result["fit_score"] - item["claude_score"]))
            out_rows.append({"model": model, "job_url": item["url"], "title": item["title"],
                             "claude_score": item["claude_score"], "claude_presented": item["claude_presented"],
                             "local_score": result["fit_score"], "local_outcome": outcome, "maybe": maybe,
                             "confidence": result["confidence"]})
        done = len(seconds)
        summary.append((model, done, sum(gaps) / len(gaps) if gaps else float("nan"),
                        100 * agree / done if done else 0, false_drops,
                        sum(seconds) / done if done else 0))

    path = DASHBOARD / f"calibration_{today}.csv"
    if out_rows:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(out_rows[0]))
            writer.writeheader()
            writer.writerows(out_rows)
    print(f"\n{'model':<22}{'postings':>9}{'avg gap':>9}{'agree %':>9}{'wrong drops':>13}{'sec each':>10}")
    for model, done, gap, agree_pct, drops, sec in summary:
        print(f"{model:<22}{done:>9}{gap:>9.1f}{agree_pct:>9.0f}{drops:>13}{sec:>10.1f}")
    print("\nTarget: avg gap about 10 or less, agree 95%+, wrong drops near 0. "
          f"Per-posting detail: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weekly", action="store_true", help="accept postings up to a week old")
    parser.add_argument("--rescore", action="store_true", help="bake-off against Claude's past scores")
    parser.add_argument("--models", help="comma-separated models for --rescore (default: config model)")
    parser.add_argument("--n", type=int, default=40, help="postings in the bake-off")
    args = parser.parse_args()
    cfg = load_config()
    if args.rescore:
        rescore(cfg, (args.models or cfg["model"]).split(","), args.n)
        return 0
    return review_queue(cfg, args.weekly)


if __name__ == "__main__":
    sys.exit(main())
