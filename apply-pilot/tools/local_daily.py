"""One full day of the free local job search: clear, collect, review, report.

This is what the scheduled task runs every morning:

  python tools/local_daily.py            # normal day (Past week on Fridays)
  python tools/local_daily.py --weekly   # force the weekly catch-up
  python tools/local_daily.py --report   # just rebuild today's report

The report lands in dashboard/daily_report_<date>.md and the full console
output in local_agent/logs/run_<date>.log.
"""
import argparse
import datetime
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screening  # noqa: E402
from local_config import ROOT, screening_cmd  # noqa: E402

TOOLS = ROOT / "tools"
LOGS = ROOT / "local_agent" / "logs"


def run_step(name, cmd, log):
    """Run one step, echo and log its output, and return (exit code, output)."""
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    output = (proc.stdout + proc.stderr).strip()
    block = f"\n=== {name} (exit {proc.returncode}) ===\n{output}\n"
    print(block)
    log.write(block)
    log.flush()
    return proc.returncode, output


def stopped_lines(outputs):
    return [line for out in outputs for line in out.splitlines() if line.startswith("STOPPED")]


def shadow_section(today):
    """v3's log for today: disagreements with the old judge (if it ran) and the elsewhere jobs."""
    import csv
    path = ROOT / "dashboard" / f"shadow_v3_{today}.csv"
    if not path.exists():
        return []
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
    lines = []
    # Only days when the old judge ran too (before 2026-12-02, or judge = "old") have a comparison.
    both = [r for r in rows if r["old_decision"]]
    if both:
        differ = [r for r in both if r["v3_decision"] != r["old_decision"]]
        lines += [f"## Old judge vs v3 ({len(differ)} of {len(both)} disagree)",
                  f"To build up labels, fill YOUR_fit (yes/maybe/no) and YOUR_reason in `dashboard/{path.name}`.", ""]
        lines += [f"- old **{r['old_decision']}**, v3 **{r['v3_decision']}** | {r['job_title']} | {r['company']} | "
                  f"{(r['v3_violations'] or r['v3_reason'])[:120]} | {r['job_url']}" for r in differ] or ["- none today"]
        lines += [""]

    # On-site or hybrid jobs outside Metroville, Northport, Westbrook and Baytown, rated without the
    # location rule. Listed separately, with the city first, so the user sees where each one is.
    away = [r for r in rows if r.get("elsewhere_decision") in ("yes", "maybe")]
    lines += [f"## Elsewhere in the US: on-site or hybrid, outside your areas ({len(away)})",
              "Rated by v3 with only the location rule ignored. Each would mean moving or commuting there.", ""]
    lines += [f"- **{r['location'] or 'location unknown'}** | v3 {r['elsewhere_decision']} | {r['job_title']} | "
              f"{r['company']} | {r['job_url']}"
              for r in sorted(away, key=lambda r: r["elsewhere_decision"] != "yes")] or ["- none today"]
    return lines + [""]


def write_report(outputs=()):
    """Markdown summary of today's run for the user."""
    today = screening.today()
    _, rows = screening.read_csv(screening.SCREENED_LOG)
    todays = [r for r in rows if r["date"] == today]
    _, pool = screening.read_csv(screening.JOB_POOL)
    pool_today = {screening.job_id(r["job_url"]): r for r in pool if r["date_found"] == today}

    def score(r):
        return int(r["fit_score"] or 0)

    lines = [f"# Job search report, {today}", ""]
    stops = stopped_lines(outputs)
    if stops:
        lines += ["## STOPPED, needs you", ""] + [f"- {s}" for s in stops] + [
            "", "Open the agent's Chrome (`python tools/local_search.py --login`), deal with "
            "the page, then run `python tools/local_daily.py` again.", ""]

    presented = sorted((r for r in todays if r["outcome"] == "presented"), key=score, reverse=True)
    def is_maybe(r):
        # Notes may start with "ELSEWHERE: <city>. MAYBE ...", so look anywhere, and at next_action.
        p = pool_today.get(screening.job_id(r["job_url"]), {})
        return "MAYBE (" in p.get("notes", "") or "(MAYBE)" in p.get("next_action", "")

    sure = [r for r in presented if not is_maybe(r)]
    maybe = [r for r in presented if r not in sure]

    def job_line(r):
        p = pool_today.get(screening.job_id(r["job_url"]), {})
        resume = f" | resume: {p['resume_variant']}" if p.get("resume_variant") else ""
        return f"- **{r['fit_score']}** {r['feasibility']} | {r['job_title']} | {r['company']}{resume} | {r['job_url']}"

    lines += [f"## Worth applying ({len(sure)})", ""] + ([job_line(r) for r in sure] or ["- none today"]) + [""]
    lines += [f"## Maybe, worth a look ({len(maybe)})",
              "The local model was unsure, or the match was decent but not strong.", ""]
    lines += ([job_line(r) for r in maybe] or ["- none today"]) + [""]

    near = sorted((r for r in todays if r["outcome"] == "below_threshold" and r["fit_score"]),
                  key=score, reverse=True)[:5]
    lines += ["## Near-misses (top 5 rejected)",
              "If one of these should have been kept, save your own score with "
              "`python tools/screening.py correct --job-url URL --score N --why \"...\"`.", ""]
    lines += ([f"- {r['fit_score']} {r['feasibility']} | {r['job_title']} | {r['company']} | "
               f"{r['rejection_reason'][:140]} | {r['job_url']}" for r in near] or ["- none today"]) + [""]

    disagreements = [r for r in presented
                     if "model suspected" in pool_today.get(screening.job_id(r["job_url"]), {}).get("notes", "")
                     or "model unsure it is blocked" in pool_today.get(screening.job_id(r["job_url"]), {}).get("notes", "")]
    if disagreements:
        lines += ["## Model and rules disagreed (check these)", ""]
        lines += [job_line(r) for r in disagreements] + [""]

    lines += shadow_section(today)

    counts = {}
    for r in todays:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    lines += ["## Counts", ""] + [f"- {k}: {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
    if counts.get(screening.QUEUED):
        lines += ["", f"{counts[screening.QUEUED]} postings were not reviewed yet. "
                      "Run `python tools/local_review.py` to finish them."]

    path = ROOT / "dashboard" / f"daily_report_{today}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weekly", action="store_true")
    parser.add_argument("--report", action="store_true", help="only rebuild today's report")
    args = parser.parse_args()
    if args.report:
        print(f"Report: {write_report()}")
        return 0

    LOGS.mkdir(parents=True, exist_ok=True)
    weekly = ["--weekly"] if args.weekly else []
    outputs = []
    with open(LOGS / f"run_{datetime.date.today().isoformat()}.log", "a", encoding="utf-8") as log:
        code, out = run_step("clear old rows", screening_cmd("clear-old"), log)
        outputs.append(out)
        code, out = run_step("collect", [sys.executable, str(TOOLS / "local_search.py"), *weekly], log)
        outputs.append(out)
        # Exit 2 = LinkedIn wants a human. Don't keep poking it.
        if code != 2:
            code, out = run_step("review", [sys.executable, str(TOOLS / "local_review.py"), *weekly], log)
            outputs.append(out)
        path = write_report(outputs)
        log.write(f"\nReport: {path}\n")
    print(f"Report: {path}")
    return 2 if stopped_lines(outputs) else 0


if __name__ == "__main__":
    sys.exit(main())
