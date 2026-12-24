"""Compare mode: Claude rates the jobs the desktop already found, next to the old judge and v3.

The desktop's daily run (tools/local_daily.py) finds jobs, saves each page's text in
dashboard/jd_cache/<id>.json, and logs the old judge's and v3's answers in
dashboard/shadow_v3_<date>.csv. Compare mode adds Claude's answer, read from that same saved
text, without touching screened_log.csv or job_pool.csv.

  python3 tools/compare_ratings.py jobs --batch 10     # next jobs Claude hasn't rated yet
  python3 tools/compare_ratings.py record <<'EOF'      # save one Claude rating (JSON)
  {"job_url": "...", "outcome": "presented", "fit_score": 78, ...}
  EOF
  python3 tools/compare_ratings.py report              # all three side by side
  python3 tools/compare_ratings.py shortlist --top 20  # Claude's top 20 + v3's top 20 to apply to

--date picks the day (default: the newest shadow_v3_<date>.csv).
"""
import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screening  # noqa: E402

DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard"

CLAUDE_COLS = ["date", "job_url", "job_title", "company", "outcome", "fit_score", "score_responsibilities",
               "score_skills", "score_level", "score_domain", "feasibility", "reason"]
COMPARE_COLS = ["job_url", "job_title", "company", "location", "elsewhere", "old", "v3", "claude", "all_agree", "old_score",
                "v3_skills", "claude_score", "v3_reason", "claude_reason", "YOUR_fit", "YOUR_reason"]

# Claude's reviewer outcomes in yes/maybe/no terms. It has no "maybe": a job either passes the gate
# in application_rules.md (presented) or it doesn't. Closed or unopened jobs aren't a judgment.
NOT_JUDGED = {"closed", "too_old", screening.QUEUED}


def claude_decision(outcome):
    if outcome in NOT_JUDGED:
        return f"not judged ({outcome})"
    return "yes" if outcome == "presented" else "no"


def read_rows(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def latest_date(dashboard=DASHBOARD):
    """Date of the newest shadow_v3 file, i.e. the desktop's last run."""
    files = sorted(dashboard.glob("shadow_v3_*.csv"))
    if not files:
        sys.exit("No dashboard/shadow_v3_<date>.csv yet. Run the desktop's daily search first, "
                 "and wait for Syncthing to show Up to Date.")
    return files[-1].stem.replace("shadow_v3_", "")


def paths(date, dashboard=DASHBOARD):
    return (dashboard / f"shadow_v3_{date}.csv", dashboard / f"claude_compare_{date}.csv",
            dashboard / f"compare_{date}.csv")


def cache_path(job_url, dashboard=DASHBOARD):
    return dashboard / "jd_cache" / f"{screening.job_id(job_url)}.json"


def next_jobs(date, batch, dashboard=DASHBOARD):
    """Jobs from the desktop's run that have saved text and no Claude rating yet."""
    shadow, claude, _ = paths(date, dashboard)
    rated = {r["job_url"] for r in read_rows(claude)}
    todo, missing = [], 0
    for row in read_rows(shadow):
        if row["job_url"] in rated:
            continue
        if not cache_path(row["job_url"], dashboard).exists():
            missing += 1
            continue
        todo.append(row)
    return todo[:batch], len(todo), missing


def record(date, entry, dashboard=DASHBOARD):
    """Append one Claude rating. Re-recording a job replaces its earlier rating."""
    if not entry.get("job_url") or not entry.get("outcome"):
        raise ValueError("need at least job_url and outcome")
    shadow, claude, _ = paths(date, dashboard)
    known = {r["job_url"]: r for r in read_rows(shadow)}.get(entry["job_url"], {})
    row = {col: entry.get(col, "") for col in CLAUDE_COLS}
    row.update({"date": date, "job_title": entry.get("job_title") or known.get("job_title", ""),
                "company": entry.get("company") or known.get("company", ""),
                "reason": entry.get("reason") or entry.get("rejection_reason", "")})
    rows = [r for r in read_rows(claude) if r["job_url"] != entry["job_url"]] + [row]
    with open(claude, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CLAUDE_COLS)
        writer.writeheader()
        writer.writerows(rows)
    return row


def build_report(date, dashboard=DASHBOARD):
    """Write compare_<date>.csv (keeping any YOUR_fit/YOUR_reason already filled in) and return its rows."""
    shadow, claude, out = paths(date, dashboard)
    by_claude = {r["job_url"]: r for r in read_rows(claude)}
    yours = {r["job_url"]: r for r in read_rows(out)}
    rows = []
    for s in read_rows(shadow):
        c = by_claude.get(s["job_url"])
        claude = claude_decision(c["outcome"]) if c else "not rated yet"
        # Elsewhere jobs (on-site/hybrid outside the user's areas) are listed, not rejected, since
        # 2026-11-30. Use v3's answer with only the location rule ignored, as Claude rates them that way.
        v3 = s.get("elsewhere_decision") or s["v3_decision"]
        # Since 2026-12-02 the desktop runs v3 alone, so old_decision is empty: compare v3 and Claude only.
        answers = ({s["old_decision"]} if s["old_decision"] else set()) | {v3} | \
            ({claude} if c and claude in ("yes", "no") else set())
        rows.append({"job_url": s["job_url"], "job_title": s["job_title"], "company": s["company"],
                     "location": s.get("location", ""), "elsewhere": "yes" if s.get("elsewhere_decision") else "",
                     "old": s["old_decision"] or "-", "v3": v3, "claude": claude,
                     "all_agree": "yes" if len(answers) == 1 and c else "",
                     "old_score": s["old_score"], "v3_skills": s["v3_skills"],
                     "claude_score": c["fit_score"] if c else "",
                     "v3_reason": s["v3_violations"] or s["v3_reason"],
                     "claude_reason": c["reason"] if c else "",
                     "YOUR_fit": yours.get(s["job_url"], {}).get("YOUR_fit", ""),
                     "YOUR_reason": yours.get(s["job_url"], {}).get("YOUR_reason", "")})
    rows.sort(key=lambda r: (r["all_agree"] == "yes", r["claude"] == "not rated yet"))   # disagreements first
    with open(out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COMPARE_COLS)
        writer.writeheader()
        writer.writerows(rows)
    return rows, out


# ---------- shortlist: the jobs the local agent should apply to ----------

SHORTLIST_COLS = ["job_url", "job_title", "company", "location", "picked_by", "claude_rank", "v3_rank",
                  "claude_score", "v3_skills", "v3_interest", "elsewhere"]

# Extra wording the hard-rule regex misses: "no current or future (including STEM-OPT) restrictions".
NO_FUTURE_SPONSOR = re.compile(r"(current or future|now or in the future)[^.\n]{0,60}(sponsor|restriction)", re.I)
UNPAID = re.compile(r"\bunpaid\b|without (pay|compensation)|no compensation|volunteer (position|role|opportunity)"
                    r"|\bWOC\b|without compensation", re.I)
# "3+ years of experience", "2-5 years experience", "minimum of 4 years" (anywhere in the text).
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*\d{0,2}\s*\+?\s*years?\b[^.\n]{0,40}experience"
                   r"|minimum of (\d{1,2}) years|at least (\d{1,2}) years", re.I)
def years_asked(text):
    """Biggest 'N years of experience' minimum in the text, or 0."""
    # Over 10 is company history ("35 years of experience serving clients"), not a requirement.
    # "may substitute" lines offer experience in place of a degree; they are not a minimum.
    found = [int(g) for m in YEARS.finditer(text) for g in m.groups()
             if g and int(g) <= 10 and "substitut" not in text[m.start():m.end() + 30].lower()]
    return max(found, default=0)


def removal_reason(row, text):
    """Why a job must not be applied to, or '' if it can go on the shortlist."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
    import rules   # lazy: pulls in local_review only when a shortlist is built
    match = rules.NO_SPONSOR.search(text) or NO_FUTURE_SPONSOR.search(text)
    if match:
        return f"won't sponsor ('{match.group(0)[:50]}')"
    wording = rules.citizenship_gate(text)
    if wording:
        return f"needs citizenship or a clearance ('{wording[:50]}')"
    match = UNPAID.search(text)
    if match:
        return f"unpaid ('{match.group(0)}')"
    years = years_asked(text)
    if years >= 2:
        return f"asks for {years}+ years of experience"
    return ""


def build_shortlist(date, top=20, dashboard=DASHBOARD, pool_path=None):
    """Claude's top N plus v3's top N from compare_<date>.csv, after removing jobs the user can't take.

    Returns (shortlist rows best first, removed [(row, reason)])."""
    shadow, _, compare = paths(date, dashboard)
    if not compare.exists():
        build_report(date, dashboard)
    rows = read_rows(compare)
    interest = {r["job_url"]: r.get("v3_interest", "") for r in read_rows(shadow)}
    pool_path = pool_path or screening.JOB_POOL
    done = set()
    if Path(pool_path).exists():
        _, pool = screening.read_csv(pool_path)
        done = {screening.job_id(r["job_url"]) for r in pool
                if r.get("job_url") and r["status"] in ("Submitted", "Skipped")}

    def num(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    removed, ok = [], []
    for r in rows:
        if r["claude"] != "yes" and r["v3"] not in ("yes", "maybe"):
            continue
        if screening.job_id(r["job_url"]) in done:
            continue
        cache = cache_path(r["job_url"], dashboard)
        text = json.loads(cache.read_text(encoding="utf-8")).get("text", "") if cache.exists() else ""
        why = removal_reason(r, text)
        if why:
            removed.append((r, why))
        else:
            ok.append(r)

    claude_top = sorted((r for r in ok if r["claude"] == "yes"), key=lambda r: -num(r["claude_score"]))[:top]
    v3_top = sorted((r for r in ok if r["v3"] in ("yes", "maybe")),
                    key=lambda r: (-(num(r["v3_skills"]) + num(interest.get(r["job_url"]))),
                                   -num(r["v3_skills"])))[:top]
    out = {}
    for rank, r in enumerate(claude_top, 1):
        out[r["job_url"]] = {**{c: r.get(c, "") for c in SHORTLIST_COLS}, "claude_rank": rank, "v3_rank": "",
                             "picked_by": "claude", "v3_interest": interest.get(r["job_url"], "")}
    for rank, r in enumerate(v3_top, 1):
        entry = out.setdefault(r["job_url"], {**{c: r.get(c, "") for c in SHORTLIST_COLS}, "claude_rank": "",
                                              "picked_by": "v3", "v3_interest": interest.get(r["job_url"], "")})
        entry["v3_rank"] = rank
        if entry["picked_by"] == "claude":
            entry["picked_by"] = "both"
    # Jobs both judges liked first, then by the better of the two ranks.
    order = {"both": 0, "claude": 1, "v3": 1}
    shortlist = sorted(out.values(), key=lambda e: (order[e["picked_by"]],
                                                    min(int(e["claude_rank"] or 99), int(e["v3_rank"] or 99))))
    return shortlist, removed


def save_shortlist(date, shortlist, dashboard=DASHBOARD, pool_path=None):
    """Write apply_shortlist_<date>.csv and add new jobs to job_pool.csv as Pending."""
    out = dashboard / f"apply_shortlist_{date}.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SHORTLIST_COLS)
        writer.writeheader()
        writer.writerows(shortlist)
    pool_path = pool_path or screening.JOB_POOL
    header, pool = screening.read_csv(pool_path)
    known = {screening.job_id(r["job_url"]) for r in pool if r.get("job_url")}
    added = 0
    for e in shortlist:
        if screening.job_id(e["job_url"]) in known:
            continue
        ranks = ", ".join(x for x in (f"Claude #{e['claude_rank']}" if e["claude_rank"] else "",
                                      f"v3 #{e['v3_rank']}" if e["v3_rank"] else "") if x)
        row = {c: "" for c in header}
        row.update({"date_found": date, "company": e["company"], "job_title": e["job_title"],
                    "location": e["location"], "source": "LinkedIn", "job_url": e["job_url"],
                    "priority": "High", "status": "Pending", "resume_variant": "Tailored",
                    "next_action": "Local agent fills (tools/local_apply.py)",
                    "notes": f"Shortlist {date}: {ranks}." + (" ELSEWHERE: on-site outside your areas." if e["elsewhere"] else ""),
                    "fit_score": e["claude_score"] or e["v3_skills"],
                    "feasibility": "Stretch" if e["elsewhere"] else "Feasible"})
        pool.append(row)
        added += 1
    screening.write_csv(pool_path, header, pool)
    return out, added


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["jobs", "record", "report", "shortlist"])
    parser.add_argument("--date", help="YYYY-MM-DD (default: the desktop's newest run)")
    parser.add_argument("--batch", type=int, default=10)
    parser.add_argument("--top", type=int, default=20, help="shortlist: how many from each judge")
    args = parser.parse_args()
    date = args.date or latest_date()

    if args.step == "jobs":
        batch, left, missing = next_jobs(date, args.batch)
        print(f"Run {date}: {left} jobs left for Claude" + (f" ({missing} have no saved text, skipped)" if missing else ""))
        if not batch:
            print("NONE")
        for r in batch:
            print(f"{r['job_url']} | {r['job_title']} | {r['company']} | {cache_path(r['job_url'])}")
    elif args.step == "shortlist":
        shortlist, removed = build_shortlist(date, args.top)
        out, added = save_shortlist(date, shortlist)
        print(f"Removed {len(removed)} jobs you can't take:")
        for r, why in removed:
            print(f"  - {r['job_title'][:45]} | {r['company'][:25]} | {why}")
        print(f"\nShortlist ({len(shortlist)} jobs, {added} new in job_pool.csv): {out}")
        for e in shortlist:
            print(f"  {e['picked_by']:<6} C#{e['claude_rank'] or '-':<3} v3#{e['v3_rank'] or '-':<3} | "
                  f"{e['job_title'][:45]} | {e['company'][:25]}")
    elif args.step == "record":
        row = record(date, json.load(sys.stdin))
        print(f"recorded {row['outcome']} | {row['fit_score'] or '-'} | {row['job_title']} | {row['company']}")
    else:
        rows, out = build_report(date)
        rated = [r for r in rows if r["claude"] != "not rated yet"]
        print(f"Compare file: {out}")
        print(f"Claude rated {len(rated)} of {len(rows)} jobs. All three agree on "
              f"{sum(1 for r in rows if r['all_agree'])}.")
        print("Claude:", dict(Counter(r["claude"] for r in rows)), "| v3:", dict(Counter(r["v3"] for r in rows)),
              "| old:", dict(Counter(r["old"] for r in rows)))
        print("\nDisagreements (old / v3 / Claude; old is - on days the desktop ran v3 alone):")
        for r in rows:
            if r["all_agree"] or r["claude"] == "not rated yet":
                continue
            print(f"- {r['old']:<5} / {r['v3']:<5} / {r['claude']:<5} | {r['job_title'][:45]} | {r['company'][:25]} | {r['job_url']}")
        print("\nFill YOUR_fit (yes/maybe/no) for the disagreements in the compare file; it keeps them on re-runs.")


if __name__ == "__main__":
    main()
