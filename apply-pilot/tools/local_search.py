"""Collector for the free local agent: run the daily LinkedIn searches, log every card.

Same searches as the daily-job-search skill, but done by a plain script:
it loads each search URL, reads the cards from the page, and pipes them into
`screening.py add-cards`, which dedupes and screens them. No AI is used.

  python tools/local_search.py              # normal day (or Past week on Fridays)
  python tools/local_search.py --weekly     # force the weekly catch-up
  python tools/local_search.py --dry-run --only "research assistant"
                                            # print cards, write nothing
  python tools/local_search.py --login      # open the agent's Chrome to sign in once

Exit code 2 means LinkedIn showed a login wall or security check and the run
stopped; the user has to look at it.
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent))
from local_browser import Browser, Stopped  # noqa: E402
from local_config import ROOT, load_config, screening_cmd  # noqa: E402
from search_workflow import LOCAL_ROLES, REMOTE_ROLES  # noqa: E402

DASHBOARD = ROOT / "dashboard"
BASE = "https://www.linkedin.com/jobs/search/?keywords={q}&{place}&f_TPR=r{seconds}"

# (label, URL location part, roles). Location rule (The user, 2026-11-02): hybrid
# or onsite only in Metroville, Northport or Westbrook County; remote anywhere in the US.
SEARCHES = [
    ("Remote, United States", "geoId=103644278&f_WT=2", REMOTE_ROLES),
    ("Metroville, CA (50 mi)", "geoId=000000001&distance=50", LOCAL_ROLES),
    ("Eastford, CA (50 mi)", "geoId=000000002&distance=50", LOCAL_ROLES),
    ("Westbrook, CA (25 mi)", "geoId=000000003&distance=25", LOCAL_ROLES),
    # Baytown added 2026-11-30 as an allowed area (geoId checked on LinkedIn: "Jobs in Baytown").
    ("Baytown, CA (50 mi)", "geoId=000000004&distance=50", LOCAL_ROLES),
    # On-site (1) and hybrid (3) jobs anywhere in the US. Runs last, so jobs in the areas above are
    # claimed by their own search first. The rest are rated ignoring location and listed in their
    # own report section, with the city, so the user can decide.
    ("United States, on-site or hybrid (other areas)", "geoId=103644278&f_WT=1%2C3", LOCAL_ROLES),
]


def days_since_last_run(today=None):
    """Days since the last run_stats file before today (1 if there is none)."""
    today = today or datetime.date.today()
    dates = []
    for path in DASHBOARD.glob("run_stats_*.jsonl"):
        try:
            day = datetime.date.fromisoformat(path.stem.removeprefix("run_stats_"))
        except ValueError:
            continue
        if day < today:
            dates.append(day)
    return (today - max(dates)).days if dates else 1


def search_window(weekly, weekly_day, today=None):
    """How many days back to search: 7 for the weekly catch-up, else 1 or 2."""
    today = today or datetime.date.today()
    if weekly or today.strftime("%A").lower() == weekly_day.lower():
        return 7
    # Past 2 days if the last run was over 24 hours ago (daily-job-search skill).
    return 2 if days_since_last_run(today) >= 2 else 1


def build_queries(days):
    """Every (query, location label, URL) for one run."""
    queries = []
    for label, place, roles in SEARCHES:
        for role in roles:
            url = BASE.format(q=quote_plus(role), place=place, seconds=86400 * days)
            queries.append((role, label, url))
    return queries


def results_count(text):
    match = re.search(r"([\d,]+\+?)\s+results?", text[:5000])
    return f"{match.group(1)} results" if match else ""


def log_cards(query, label, days, results, cards):
    """Hand one results page to screening.py add-cards and return its stats line."""
    window = "Past week" if days == 7 else f"Past {24 * days} hours"
    proc = subprocess.run(
        screening_cmd("add-cards", "--query", query, "--location", label,
                      "--filters", f"{window}; set in URL (local agent)",
                      "--results", results, "--max-age-days", str(days)),
        input=json.dumps(cards), capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"add-cards failed for {query!r}: {proc.stderr.strip()}")
    return proc.stdout.strip().splitlines()[-1]


def login(cfg):
    """Open the agent's Chrome on LinkedIn so the user can sign in by hand."""
    with Browser(cfg) as browser:
        browser.page.goto("https://www.linkedin.com/login")
        input("Sign in to LinkedIn in the window that opened, then press Enter here... ")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weekly", action="store_true", help="search the past week")
    parser.add_argument("--dry-run", action="store_true", help="print the cards, write nothing")
    parser.add_argument("--only", help="run just this one query (all locations)")
    parser.add_argument("--login", action="store_true", help="open Chrome to sign in to LinkedIn once")
    args = parser.parse_args()
    cfg = load_config()

    if args.login:
        login(cfg)
        return 0

    days = search_window(args.weekly, cfg["weekly_day"])
    queries = [q for q in build_queries(days) if not args.only or q[0] == args.only]
    print(f"Searching the past {days} day(s): {len(queries)} queries.")

    done = 0
    try:
        with Browser(cfg) as browser:
            for query, label, url in queries:
                browser.open(url)
                cards = browser.read_cards()
                if args.dry_run:
                    print(f"\n{query} | {label} | {len(cards)} cards")
                    for card in cards:
                        print("  " + json.dumps(card))
                else:
                    print(log_cards(query, label, days, results_count(browser.text()), cards))
                done += 1
                browser.pause()
    except Stopped as stop:
        print(f"STOPPED: {stop}. Finished {done} of {len(queries)} queries.")
        return 2
    print(f"All {done} queries finished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
