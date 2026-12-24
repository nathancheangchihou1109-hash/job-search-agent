---
name: daily-job-search
description: Run the user's daily LinkedIn job search end to end (search, screen, open and score every surviving posting in fresh-context batches, then report). Use when the user asks for the daily job search, the weekly catch-up, to continue today's queue, or for compare mode (Claude rates the jobs the desktop already found). Lead finding only, never applies.
---

# Daily job search (batched)

Lead finding only. Do NOT apply to anything.

You are the coordinator. You never open LinkedIn pages yourself. Page text is
what filled the context window and forced the old 12-per-session cap, so all
browsing happens in subagents that each start with an empty context.
Your own context only ever holds short one-line summaries, so there is no
cap: keep going until the queue is empty.

All commands run from `<project root>/apply-pilot`.

## Mode

- **Normal** (default): Past 24 hours (Past 2 days if the last run was over
  24 hours ago), PASS 1 + LOCAL.
- **Weekly catch-up** (Fridays, or when the user asks): Past week, PASS 1 +
  LOCAL. The local searches run every day of the week, never skipped.

LOCAL means the area searches, every day. Since 2026-11-30 every area runs
ALL 16 PASS 1 queries (see `daily_prompt.txt`), not a shorter list:
- PASS 2: Metroville, CA (50 mi).
- Eastford, CA (50 mi), URL `geoId=000000002&distance=50`.
- Westbrook, CA (25 mi), URL `geoId=000000003&distance=25` (a plain
  location= URL reverts to United States; covers Goleta and Westbrook
  County).
- Baytown, CA (50 mi), URL `geoId=000000004&distance=50`.
- Rest of the US, on-site or hybrid, URL `geoId=103644278&f_WT=1%2C3`. Run
  this last, so jobs in the areas above are found by their own search first.

That is 96 searches a day (16 queries x 6).

Location rule (The user, updated 2026-11-30): hybrid or on-site jobs in Metroville,
Northport, Westbrook County or the Baytown area (50 mi, including San
Francisco and Harborview) are fine, and
fully remote anywhere in the US is fine. Hybrid or on-site jobs ANYWHERE
ELSE in the US are not rejected for location: score them as usual, mark
them Stretch, take 10 points off (application_rules.md Step 2b), and start
the job_pool notes with `ELSEWHERE: <city, state>`
so the user can see where each one is. Pass this rule to every collector and
reviewer.
- **Continue** ("continue today's queue", or `queue` already shows unopened
  rows from today): skip steps 1 and 2 and go straight to step 3.

## Steps

1. Clear old rows:
   `python3 tools/screening.py clear-old`

2. Collect. Launch the `job-search-collector` subagent once, in the
   foreground, telling it the mode. When it returns, keep its per-query stats
   for the final report. If it says it STOPPED, report that to the user and stop.

3. Review the queue in batches. Repeat until the queue is empty:
   1. `python3 tools/screening.py queue --batch 10`
   2. Launch the `posting-reviewer` subagent in the FOREGROUND with exactly
      those URLs (with title and company). Run reviewers one at a time,
      never in parallel: they share the user's single Chrome session, and a
      steady one-at-a-time pace is less likely to trip LinkedIn's
      automation checks.
   3. If the reviewer's reply contains `STOPPED:`, stop the loop and tell
      the user what it saw. Don't launch another reviewer.
   4. If a batch makes no progress (the same URLs come back from `queue`
      twice because they failed to load), report them and stop.

4. Report:
   `python3 tools/screening.py report`

   Then give the user:
   - the per-query table (query, location, results shown, rejected from list
     view, duplicates skipped, queued) from the collector's stats
   - the outcome counts from `report`, which come straight from
     screened_log.csv, so they reconcile by construction
   - every presented job: title, company, skills and interest scores,
     feasibility, flags and resume variant (read the flags and variant from
     the job_pool.csv rows added today)
   - anything left unopened and why

## Compare mode

Use when the user asks for "compare mode", or to have Claude rate the jobs the
desktop found. The desktop's daily run has already searched LinkedIn, saved
each page's text and rated every job with its two local judges. Claude rates
the same saved text, with the same `posting-reviewer` and the same rules, and
the three answers are put side by side.

- **Don't run steps 1 or 2.** `clear-old` would wipe the desktop's rows, and
  there's nothing to collect.
- **Steps 3 and 4 change only in the commands.** Repeat until it prints `NONE`:
  1. `python3 tools/compare_ratings.py jobs --batch 10`
  2. Launch `posting-reviewer` in the foreground. Start the message with
     `COMPARE MODE`, then paste the batch lines (URL, title, company, saved
     file). Reviewers can run one after another as usual. They don't open
     Chrome in this mode.
  3. If a batch makes no progress (the same URLs come back twice), report
     them and stop.
- **Report:** `python3 tools/compare_ratings.py report`, then give the user its
  summary: how many jobs Claude rated, how often all three agree, and every
  disagreement.
- Compare mode writes only `dashboard/claude_compare_<date>.csv` and
  `dashboard/compare_<date>.csv`. It never runs `tools/screening.py`, so
  the job lists stay as the desktop left them.

## Hard constraints

- Never open an application flow, fill a form, upload or submit.
- Never enter credentials. Login wall, CAPTCHA, 2FA or a LinkedIn
  unusual-activity notice ends the run.
- Only screened_log.csv, job_pool.csv, reviewed_jobs.csv and
  run_stats_<date>.jsonl change, and only through `tools/screening.py`.
