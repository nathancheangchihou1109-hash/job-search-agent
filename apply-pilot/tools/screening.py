"""Bookkeeping helper for the daily LinkedIn job search.

The search agents call this script instead of editing the CSV files by hand.
That keeps the files consistent (no broken quoting, no duplicate rows) and
moves the cheap, mechanical screening out of the language model entirely.

Commands (run from anywhere):

  python3 tools/screening.py clear-old
      Delete screened_log rows that are not dated today (STEP 1b). Postings
      that were opened and judged are first copied to reviewed_jobs.csv, and
      add-cards skips them on later days instead of queueing them again.

  python3 tools/screening.py add-cards --query "..." --location "..." \
          --filters "..." --results "..." < cards.json
      Log the cards from ONE search-results page. stdin is a JSON list of
      {"job_url", "job_title", "company", "posted_age"} objects. Each card is
      deduplicated and run through the title/company/age screen, then written
      to screened_log.csv. A stats line is appended to run_stats_<date>.jsonl.

  python3 tools/screening.py queue [--batch N]
      Print the next N unopened candidates, most promising first.

  python3 tools/screening.py record < result.json
      Write the result of opening one posting. stdin is a JSON object with
      "job_url" plus any screened_log columns to set, and optionally a
      "job_pool" object holding the job_pool.csv columns for a qualifying job.

  python3 tools/screening.py report
      Counts for today, the remaining queue size, and the presented jobs.

  python3 tools/screening.py apply-queue [--batch N]
      Print job_pool rows still waiting for an application, best score first.

  python3 tools/screening.py correct --job-url URL --score N --why "..." \
          [--feasibility Feasible|Stretch|Blocked]
      Save the user's own score for a posting the local model got wrong. The
      local scorer (tools/local_llm.py) shows these to the model as examples.

  python3 tools/screening.py app-status --job-url URL --status STATUS \
          [--platform ...] [--resume-used ...] [--blocker ...] [--notes ...]
      Record application progress in job_pool.csv and application_log.csv.
"""

import argparse
import csv
import datetime
import json
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import ipaddress

DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard"
SCREENED_LOG = DASHBOARD / "screened_log.csv"
JOB_POOL = DASHBOARD / "job_pool.csv"
# Every posting an agent has already OPENED, kept forever. clear-old wipes the
# screened log each day, so without this file the same rejected postings were
# re-queued and re-opened day after day (the most expensive step in a run).
APPLICATION_LOG = DASHBOARD / "application_log.csv"
# Application progress. The agent fills forms but never submits, so
# "Submitted" is only set after the user says they clicked Submit.
APP_STATUSES = ["Filled - awaiting user's submit", "Needs user", "Submitted", "Skipped"]
REVIEWED = DASHBOARD / "reviewed_jobs.csv"
REVIEWED_HEADER = ["job_id", "date", "outcome", "job_title", "company", "reason"]
# Outcomes that mean "an agent read the posting and decided". hard_gate and
# too_old are left out: re-screening a title is free, and a card too old for
# the daily run should still be eligible for the weekly catch-up.
REVIEWED_OUTCOMES = {"presented", "below_threshold", "blocked", "closed"}

# Outcome for rows that survived list screening but have not been opened yet.
# The name is historical (from when there was a 12-per-session cap); it now
# simply means "waiting in the queue".
QUEUED = "not_opened_capped"

# ---------------------------------------------------------------------------
# List-view screening rules.
# Each rule is (regex, reason). They only look at the TITLE or COMPANY shown on
# the search card, so they must stay conservative: anything not clearly ruled
# out gets opened and judged on its job description (Targeting Principle).
# ---------------------------------------------------------------------------

SENIORITY_RULES = [
    (r"\b(senior|sr\.?)\b", "senior title"),
    (r"\b(principal|director|manager|head of|vice president|vp|chief)\b", "senior/management title"),
    (r"\blead\b", "lead title"),
    (r"\b(iii|iv|level [3-9])\b", "level III+ title"),
    (r"\b(post[- ]?doc\w*|post[- ]doctoral|ph\.?d)\b", "postdoc/PhD title"),
]

# Licensed health jobs are always rejected from the list view.
CLINICAL_RULES = [
    (r"\b(psychologist|psychiatrist)\b", "clinical/therapy role"),
    (r"\b(speech[- ]language|speech therapist|slp|nurse|rn|lpn|physician|medical assistant|scribe|pharmacist)\b", "clinical/medical role"),
]

# Therapy and sales jobs are fine when they are in person or hybrid near the user
# (their rule of 2026-12-15), so these only reject cards from other searches.
THERAPY_RULES = [
    (r"\b(therapist|therapy|bcba|rbt|clinician|counsel+or)\b", "clinical/therapy role"),
    (r"\b(behavior technician|behavior interventionist|behavior analyst|social worker)\b", "clinical/therapy role"),
]

# Search labels that mean "near where the user lives".
NEARBY_SEARCH = re.compile(r"metroville|eastford|northport|westbrook|baytown", re.I)

SALES_RULES = [
    (r"\b(sales (rep|representative|associate|executive|consultant|specialist)|inside sales|account executive|business development|bdr|sdr|loan officer|insurance agent)\b", "sales role"),
]

# Occupations where the work cannot be research or data analysis no matter
# what the description says. Opening these was pure waste in past runs.
OFF_TARGET_RULES = [
    (r"\b(driver|courier|delivery|warehouse|cashier|mechanic|electrician|construction)\b", "off-target occupation"),
    (r"\b(engineer|developer|attorney|lawyer|paralegal|accountant|teacher|tutor)\b", "off-target occupation"),
]

# A start after January 2027 only lowers the score, and a role that expects further
# study is fine (The user, 2026-12-15), so no title is rejected for its year.
# "Scientist" is a hard-gate title in daily_prompt.txt, but an explicit
# intern / entry-level scientist role is still worth opening.
ENTRY_WORDS = r"\b(intern|internship|entry|junior|jr|new grad|graduate|student|associate)\b"

# Staffing firms only raise a warning (The user, 2026-12-15); agent/rules.py adds it.
# Firms that repeatedly showed up as staffing pass-throughs in past screening
# logs, plus large well-known staffing agencies. Jobright.ai is deliberately
# NOT here: it is a real employer (see application_rules.md).
STAFFING_COMPANIES = {
    "remotehunter", "quik hire staffing", "micro1", "talenthop", "actalent",
    "aston carter", "piper companies", "meeboss", "torentify",
    "jiangsu surun talent development group co. ltd.",
    "robert half", "insight global", "teksystems", "randstad", "adecco",
    "kforce", "aerotek", "apex systems", "kelly services", "manpowergroup",
    "collabera", "akkodis", "russell tobin", "beacon hill", "jobot",
    "cybercoders", "motion recruitment", "lensa",
}

# Used only to ORDER the queue (best first). Never used to reject anything.
TARGET_PHRASES = [
    "research assistant", "research associate", "research analyst",
    "research coordinator", "research intern", "ux research", "user research",
    "people analytics", "data analyst", "evaluation", "survey", "behavioral",
    "insights", "psychometric", "assessment", "institutional research",
    "quantitative research",
]
LEVEL_PHRASES = [
    "intern", "entry", "junior", "new grad", "graduate", "student",
    "assistant", "associate", "part-time", "hourly",
]


def today():
    return datetime.date.today().isoformat()


def job_id(url):
    """Numeric LinkedIn ID or ``url:<complete URL>``; invalid inputs fail closed.

    External URLs deliberately retain scheme, path, query order/values and fragment:
    ATS systems can use any of these to distinguish postings. No cross-site or
    tracking-parameter equivalence is inferred.
    """
    if not isinstance(url, str) or not url or re.search(r"[\s\x00-\x20\x7f\\]", url):
        raise ValueError("Job URL must be a nonempty absolute HTTP(S) URL without whitespace")
    if re.search(r"%(?![0-9a-fA-F]{2})", url):
        raise ValueError("Job URL contains an invalid percent escape")
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host or parts.username is not None or parts.password is not None:
        raise ValueError("Job URL must have an HTTP(S) host and no embedded credentials")
    # Accessing port validates numeric range and bracket syntax as well.
    parts.port
    try:
        ipaddress.ip_address(host)
    except ValueError:
        ascii_host = host.encode("idna").decode("ascii")
        if len(ascii_host) > 253 or not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in ascii_host.rstrip(".").split(".")
        ):
            raise ValueError("Job URL has an invalid hostname")
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        match = re.fullmatch(r"/jobs/view/(?:[^/]*?-)?([0-9]+)/?", parts.path)
        query_ids = parse_qs(parts.query).get("currentJobId", [])
        if match:
            return match.group(1)
        if len(query_ids) == 1 and re.fullmatch(r"[0-9]+", query_ids[0]):
            return query_ids[0]
        raise ValueError("LinkedIn job URL is missing a valid numeric job ID")
    return "url:" + url


def canonical_url(url):
    jid = job_id(url)
    return f"https://www.linkedin.com/jobs/view/{jid}/" if jid.isdigit() else jid[4:]


def identified_pool_rows(rows):
    """Index postings, preserving legacy Skipped placeholders without assigning an ID.

    Only existing Skipped rows with an empty URL are exempt; malformed or missing
    URLs on new inputs and actionable records still raise ValueError.
    """
    identified = []
    for row in rows:
        if row.get("job_url") == "" and row.get("status") == "Skipped":
            print("Identity warning: preserved legacy Skipped pool row with no URL; excluded from matching", file=sys.stderr)
            continue
        identified.append((job_id(row["job_url"]), row))
    return identified


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def years_required(title):
    """Return N if the title itself says 'N+ years' / 'N yrs', else None."""
    match = re.search(r"\b(\d+)\s*\+?\s*(years|yrs)\b", title, re.I)
    return int(match.group(1)) if match else None


# Oldest card age add-cards accepts. 1 = daily run; the weekly catch-up passes 7.
max_age_days = 1


def is_too_old(posted_age):
    """True when the card's age is clearly older than max_age_days allows."""
    match = re.search(r"(\d+)\s+(day|week|month)s?", posted_age, re.I)
    if not match:
        return False
    number, unit = int(match.group(1)), match.group(2).lower()
    days = number * {"day": 1, "week": 7, "month": 30}[unit]
    # "1 day ago" passes a daily run, since it can still be under 48 hours.
    return days > max_age_days


def list_view_screen(title, company, posted_age, search_location=""):
    """Return (outcome, reason) for a card, or (QUEUED, '') if it should be opened."""
    lowered = title.lower()

    if posted_age and is_too_old(posted_age):
        return "too_old", f"list view shows {posted_age}"

    years = years_required(title)
    if years is not None and years >= 2:
        return "hard_gate", f"title requires {years}+ years"

    nearby = bool(NEARBY_SEARCH.search(search_location))
    sales = [] if nearby else SALES_RULES
    therapy = [] if nearby else THERAPY_RULES
    for pattern, reason in SENIORITY_RULES + sales + OFF_TARGET_RULES:
        if re.search(pattern, lowered):
            return "hard_gate", f"title: {reason}"

    for pattern, reason in CLINICAL_RULES + therapy:
        if re.search(pattern, lowered):
            return "hard_gate", f"title: {reason}"
    # "Clinical" alone is a hard gate, but clinical RESEARCH and DATA roles
    # (e.g. Clinical Research Coordinator) are common entry jobs for psych majors.
    if not nearby and "clinical" in lowered and not re.search(r"research|data|analyst", lowered):
        return "hard_gate", "title: clinical role"

    if re.search(r"\bscientist\b", lowered) and not re.search(ENTRY_WORDS, lowered):
        return "hard_gate", "title: scientist"

    return QUEUED, ""


def priority(row):
    """Higher = open sooner. Purely a title heuristic for ordering."""
    title = row["job_title"].lower()
    score = sum(3 for phrase in TARGET_PHRASES if phrase in title)
    score += sum(2 for phrase in LEVEL_PHRASES if phrase in title)
    score += 1 if ("research" in title or "analyst" in title) else 0
    return score


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def read_reviewed():
    """Return {job_id: row} for every posting opened on an earlier day."""
    if not REVIEWED.exists():
        return {}
    _, rows = read_csv(REVIEWED)
    return {r["job_id"]: r for r in rows}


def remember_reviewed(rows):
    """Add opened postings from these screened_log rows to reviewed_jobs.csv."""
    reviewed = read_reviewed()
    added = 0
    for r in rows:
        jid = job_id(r["job_url"])
        if not jid or jid in reviewed or r["outcome"] not in REVIEWED_OUTCOMES:
            continue
        # A posting that merely failed to load was never judged; let it come back.
        if re.search(r"fail|load|timeout", r["rejection_reason"], re.I):
            continue
        reviewed[jid] = {"job_id": jid, "date": r["date"], "outcome": r["outcome"],
                         "job_title": r["job_title"], "company": r["company"],
                         "reason": r["rejection_reason"]}
        added += 1
    write_csv(REVIEWED, REVIEWED_HEADER, list(reviewed.values()))
    return added


def cmd_clear_old(args):
    header, rows = read_csv(SCREENED_LOG)
    old = [r for r in rows if r["date"] != today()]
    kept = [r for r in rows if r["date"] == today()]
    added = remember_reviewed(old)
    write_csv(SCREENED_LOG, header, kept)
    print(f"Removed {len(rows) - len(kept)} old rows ({added} added to reviewed_jobs.csv); "
          f"kept {len(kept)} from today.")


def cmd_add_cards(args):
    global max_age_days
    max_age_days = args.max_age_days
    cards = json.load(sys.stdin)
    header, rows = read_csv(SCREENED_LOG)
    _, pool = read_csv(JOB_POOL)

    seen_today = {job_id(r["job_url"]) for r in rows if r["date"] == today()}
    in_pool = {identity for identity, _ in identified_pool_rows(pool)}
    reviewed = read_reviewed()
    counts = Counter()

    for card in cards:
        jid = job_id(card["job_url"])
        if jid in seen_today:
            # A remote search may have rejected a therapy or sales card that a nearby
            # search now shows is local: screen it again with that location.
            for row in rows:
                if (row["date"] == today() and job_id(row["job_url"]) == jid and row["outcome"] == "hard_gate"
                        and re.search(r"clinical|sales", row["rejection_reason"])):
                    row["outcome"], row["rejection_reason"] = list_view_screen(
                        row["job_title"], row["company"], row["posted_age"], args.location)
            # Same posting already logged by an earlier query today: one row per posting.
            counts["duplicates_skipped"] += 1
            continue
        seen_today.add(jid)

        title = card.get("job_title", "").strip()
        company = card.get("company", "").strip()
        age = card.get("posted_age", "").strip()

        if jid in in_pool:
            outcome, reason = "duplicate", "already in job_pool.csv"
            counts["duplicates_skipped"] += 1
        elif jid in reviewed:
            prev = reviewed[jid]
            outcome = "duplicate"
            reason = f"already reviewed {prev['date']} ({prev['outcome']}): {prev['reason']}"[:200]
            counts["duplicates_skipped"] += 1
        elif card.get("outcome"):
            # The agent saw something on the card the rules can't (e.g. "Closed").
            outcome, reason = card["outcome"], card.get("rejection_reason", "")
        else:
            outcome, reason = list_view_screen(title, company, age, args.location)

        row = {col: "" for col in header}
        row.update(date=today(), job_url=canonical_url(card["job_url"]), company=company,
                   job_title=title, posted_age=age, outcome=outcome, rejection_reason=reason)
        rows.append(row)
        counts[outcome] += 1

    write_csv(SCREENED_LOG, header, rows)

    rejected = sum(n for k, n in counts.items() if k not in (QUEUED, "duplicate", "duplicates_skipped"))
    stats = {
        "query": args.query, "location": args.location, "results": args.results,
        "active_filters": args.filters, "results_shown": len(cards),
        "rejected_from_list_view": rejected, "duplicates_skipped": counts["duplicates_skipped"],
        "queued": counts[QUEUED],
    }
    with open(DASHBOARD / f"run_stats_{today()}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(stats) + "\n")
    print(json.dumps(stats))


def cmd_queue(args):
    _, rows = read_csv(SCREENED_LOG)
    queued = [r for r in rows if r["date"] == today() and r["outcome"] == QUEUED]
    queued.sort(key=priority, reverse=True)
    print(f"{len(queued)} unopened candidates remain.")
    for r in queued[: args.batch]:
        print(f"{r['job_url']} | {r['job_title']} | {r['company']} | {r['posted_age']}")


def cmd_record(args):
    result = json.load(sys.stdin)
    jid = job_id(result["job_url"])
    header, rows = read_csv(SCREENED_LOG)

    matches = [r for r in rows if r["date"] == today() and job_id(r["job_url"]) == jid]
    if not matches:
        sys.exit(f"No screened_log row from today for job {jid}. Was it added with add-cards?")
    unknown = set(result) - set(header) - {"job_pool"}
    if unknown:
        sys.exit(f"Unknown screened_log columns: {sorted(unknown)}")

    for col in header:
        if col in result and col not in ("date", "job_url"):
            matches[0][col] = str(result[col])
    write_csv(SCREENED_LOG, header, rows)
    print(f"screened_log: {jid} -> {matches[0]['outcome']} {matches[0]['fit_score']}")

    if result.get("job_pool"):
        # Copy the score fields across so the two files can never disagree.
        fields = dict(result["job_pool"])
        fields.setdefault("fit_score", matches[0]["fit_score"])
        fields.setdefault("feasibility", matches[0]["feasibility"])
        fields.setdefault("posted_date", matches[0]["posted_age"])
        fields.setdefault("company", matches[0]["company"])
        fields.setdefault("job_title", matches[0]["job_title"])
        add_to_job_pool(jid, fields)


def add_to_job_pool(jid, fields):
    header, pool = read_csv(JOB_POOL)
    if any(identity == jid for identity, _ in identified_pool_rows(pool)):
        print(f"job_pool: {jid} already present, not added again.")
        return
    unknown = set(fields) - set(header)
    if unknown:
        sys.exit(f"Unknown job_pool columns: {sorted(unknown)}")

    row = {col: "" for col in header}
    external = jid.startswith("url:")
    row.update(date_found=today(), source="Web" if external else "LinkedIn", status="Pending")
    row.update({k: str(v) for k, v in fields.items()})
    row["job_url"] = canonical_url(jid[4:] if external else f"https://www.linkedin.com/jobs/view/{jid}/")
    # Append rather than rewrite, so existing rows are never touched.
    with open(JOB_POOL, "a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=header).writerow(row)
    print(f"job_pool: added {jid}")


def cmd_apply_queue(args):
    """List job_pool rows waiting for an application, best score first."""
    _, pool = read_csv(JOB_POOL)
    _, log = read_csv(APPLICATION_LOG)
    submitted = {job_id(r["job_url"]) for r in log if r["status"] == "Submitted"}
    waiting = [r for identity, r in identified_pool_rows(pool) if r["status"] == "Pending" and identity not in submitted]
    waiting.sort(key=lambda r: int(r["fit_score"] or 0), reverse=True)
    print(f"{len(waiting)} jobs waiting for an application.")
    for r in waiting[: args.batch]:
        print(f"{r['job_url']} | {r['fit_score']} | {r['feasibility']} | {r['job_title']} | "
              f"{r['company']} | {r['resume_variant']}")


def cmd_app_status(args):
    """Record application progress in both job_pool.csv and application_log.csv."""
    jid = job_id(args.job_url)
    header, pool = read_csv(JOB_POOL)
    matches = [r for identity, r in identified_pool_rows(pool) if identity == jid]
    if not matches:
        sys.exit(f"Job {jid} is not in job_pool.csv.")
    # Validate log identities before mutating either tracking file.
    log_header, log = read_csv(APPLICATION_LOG)
    log_ids = [job_id(r["job_url"]) for r in log]
    entry = next((r for r, identity in zip(log, log_ids) if identity == jid), None)
    job = matches[0]
    job["status"] = args.status
    if args.blocker:
        job["blocker"] = args.blocker
    write_csv(JOB_POOL, header, pool)

    # One application_log row per posting, updated in place as it moves along.
    if entry is None:
        entry = {col: "" for col in log_header}
        entry.update(company=job["company"], job_title=job["job_title"], job_url=job["job_url"])
        log.append(entry)
    entry.update(attempt_date=today(), status=args.status)
    for col in ("platform", "resume_used", "answers_used", "notes", "submission_evidence"):
        value = getattr(args, col)
        if value:
            entry[col] = value
    write_csv(APPLICATION_LOG, log_header, log)
    print(f"{jid}: {args.status}")


CORRECTIONS = DASHBOARD / "score_corrections.csv"
CORRECTIONS_HEADER = ["date", "job_id", "job_url", "job_title", "company", "local_score",
                      "user_score", "feasibility", "why"]


def cmd_correct(args):
    """Save the user's own score for a posting. The local scorer uses these as examples."""
    jid = job_id(args.job_url)
    _, log = read_csv(SCREENED_LOG)
    _, pool = read_csv(JOB_POOL)
    known = [r for r in log if job_id(r["job_url"]) == jid]
    known += [r for identity, r in identified_pool_rows(pool) if identity == jid]
    reviewed = read_reviewed().get(jid, {})
    title = next((r["job_title"] for r in known), reviewed.get("job_title", ""))
    company = next((r["company"] for r in known), reviewed.get("company", ""))
    local_score = next((r["fit_score"] for r in known if r.get("fit_score")), "")

    rows = read_csv(CORRECTIONS)[1] if CORRECTIONS.exists() else []
    # One correction per posting; a newer one replaces the older.
    rows = [r for r in rows if r["job_id"] != jid]
    rows.append({"date": today(), "job_id": jid, "job_url": canonical_url(args.job_url),
                 "job_title": title, "company": company, "local_score": local_score,
                 "user_score": str(args.score), "feasibility": args.feasibility, "why": args.why})
    write_csv(CORRECTIONS, CORRECTIONS_HEADER, rows)
    print(f"Saved: {title or jid} -> {args.score} (was {local_score or 'unscored'}). "
          f"{len(rows)} corrections on file.")


def cmd_report(args):
    _, rows = read_csv(SCREENED_LOG)
    todays = [r for r in rows if r["date"] == today()]
    counts = Counter(r["outcome"] for r in todays)
    print(f"Rows logged today: {len(todays)}")
    for outcome, n in counts.most_common():
        print(f"  {outcome}: {n}")
    print(f"Still unopened: {counts[QUEUED]}")

    presented = sorted((r for r in todays if r["outcome"] == "presented"),
                       key=lambda r: int(r["fit_score"] or 0), reverse=True)
    print("\nPresented:")
    for r in presented:
        subs = "/".join(r[c] for c in ("score_responsibilities", "score_skills", "score_level", "score_domain"))
        print(f"  {r['fit_score']} ({subs}) {r['feasibility']} | {r['job_title']} | {r['company']} | {r['job_url']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("clear-old").set_defaults(func=cmd_clear_old)

    add = sub.add_parser("add-cards")
    add.add_argument("--query", required=True)
    add.add_argument("--location", required=True)
    add.add_argument("--filters", default="")
    add.add_argument("--results", default="")
    add.add_argument("--max-age-days", type=int, default=1)
    add.set_defaults(func=cmd_add_cards)

    queue = sub.add_parser("queue")
    queue.add_argument("--batch", type=int, default=10)
    queue.set_defaults(func=cmd_queue)

    sub.add_parser("record").set_defaults(func=cmd_record)
    sub.add_parser("report").set_defaults(func=cmd_report)

    aq = sub.add_parser("apply-queue")
    aq.add_argument("--batch", type=int, default=10)
    aq.set_defaults(func=cmd_apply_queue)

    st = sub.add_parser("app-status")
    st.add_argument("--job-url", required=True)
    st.add_argument("--status", required=True, choices=APP_STATUSES)
    st.add_argument("--platform", default="")
    st.add_argument("--resume-used", dest="resume_used", default="")
    st.add_argument("--answers-used", dest="answers_used", default="")
    st.add_argument("--blocker", default="")
    st.add_argument("--notes", default="")
    st.add_argument("--evidence", dest="submission_evidence", default="")
    st.set_defaults(func=cmd_app_status)

    co = sub.add_parser("correct")
    co.add_argument("--job-url", required=True)
    co.add_argument("--score", type=int, required=True, choices=range(0, 101), metavar="0-100")
    co.add_argument("--feasibility", default="", choices=["", "Feasible", "Stretch", "Blocked"])
    co.add_argument("--why", required=True)
    co.set_defaults(func=cmd_correct)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
