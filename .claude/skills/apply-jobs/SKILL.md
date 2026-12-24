---
name: apply-jobs
description: Fill out job applications for the user from job_pool.csv, one at a time, stopping before Submit so the user can review each open tab and submit themselves. Use when the user asks to apply, fill out applications, or continue applications after signing in somewhere.
---

# Apply to jobs (fill, the user submits)

You are the coordinator. The user's rule (2026-11-02): fill out everything,
and **the user clicks Submit themselves**. Neither you nor any subagent ever
submits, certifies, or e-signs.

All commands run from `<project root>/apply-pilot`.

## Steps

1. Pick the jobs.
   - If the user named jobs, use those.
   - Otherwise run `python3 tools/screening.py apply-queue --batch 5` and
     take those, best score first.
   - "Continue <company>" after the user has signed in: rerun that one job.
2. For each job, launch the `application-filler` subagent in the
   FOREGROUND with the posting URL, title, company and `resume_variant`
   from job_pool.csv. One at a time, never in parallel: they share the user's
   Chrome. Each one leaves its tab open.
3. If a reply starts with `STOPPED:`, stop and tell the user what it saw.
4. Report to the user, grouped:
   - **Ready for you to submit**: title, company, resume, cover letter,
     every free-text answer the agent wrote, and the fields left for them
     (self-ID, terms checkboxes, anything unmapped, with suggestions).
   - **Needs you first**: what to do in which open tab (sign in, create an
     account, CAPTCHA). Say "tell me 'continue <company>' when done".
   - **Skipped**: closed or hard-gated (a late start date alone is not a reason).
5. When the user says the user submitted one, record it:
   `python3 tools/screening.py app-status --job-url "<url>" --status Submitted --evidence "The user confirmed the user submitted"`

## Hard constraints

- Never click Submit, Send, Finish, Certify or e-sign, and never accept
  terms or consent boxes.
- Never create accounts, type passwords, or attempt CAPTCHAs or 2FA.
- Never enter anything on `agent_handoff_brief.md` section 9's withheld list.
- Only `job_pool.csv` and `application_log.csv` change, only through
  `tools/screening.py app-status`, plus new files in `drafts/`.
