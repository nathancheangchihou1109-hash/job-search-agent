# Job Search Agent

A multi-agent system, built on [Claude Code](https://claude.com/claude-code),
that runs my daily job search. It searches LinkedIn, screens and scores every
posting against a written rubric, and fills out applications. It always stops
before Submit, so I review each application and send it myself.

I built it to support my own search as a student. Most of the work went into agent design, rules and
evaluation, not model code. The agents are Claude subagents. What I wrote is
the orchestration, the tools they call, the scoring rubric, and the guardrails.

Interactive architecture diagram: download
[`docs/architecture.html`](docs/architecture.html) and open it in a browser.

## How it works

```
me ──► daily-job-search (coordinator skill, never browses)
          │
          ├─► job-search-collector  (subagent)  runs 14 LinkedIn queries, list view only
          │        └─► tools/screening.py add-cards   dedupe + rule-based title/age screen
          │
          ├─► posting-reviewer ×N   (subagent, 10 postings per batch, fresh context each)
          │        └─► tools/screening.py record      score + gate + log
          │
          └─► tools/screening.py report  ──►  ranked shortlist for me

me ──► apply-jobs (coordinator skill)
          └─► application-filler (subagent, one application at a time)
                   fills the form, writes a cover letter if needed,
                   stops on the final review page ──► I review and click Submit
```

| Piece | File | Job |
|---|---|---|
| Coordinator skills | `.claude/skills/*/SKILL.md` | Plan the run, launch subagents in sequence, assemble the report |
| Subagents | `.claude/agents/*.md` | Browse, score and fill, each in its own context window |
| Bookkeeping tool | `apply-pilot/tools/screening.py` | The only thing that writes the CSVs: dedupe, list-view screening, queue, records |
| Rules | `apply-pilot/application_rules.md` | Hard gates, skills and interest scores, warnings, presentation thresholds |
| Writing rules | `apply-pilot/cover_letter_style.md` | Mandatory checks distilled from real failed drafts |

## Design decisions

- **Context isolation instead of a cap.** Early versions ran everything in
  one session and filled the context window after about 12 postings. Now the
  coordinator only ever holds one-line summaries, and all page reading
  happens in short-lived subagents. A run can review any number of postings.
- **Cheap work moves out of the model.** Deduplication, age checks and
  obvious title rejections (senior, clinical, sales, staffing firms) are
  regex rules in Python. The model only reads postings that survive.
- **Auditable scores.** Each posting gets a skills score and an interest score
  (0-100 each). A job is shown only if both clear a threshold, and the exact
  rule is plain Python, not model judgment. Location and start date are kept out
  of the model's score: they are fixed point deductions applied afterwards, so a
  mediocre remote job can't outrank a strong one that is slightly out of range.
- **Log everything, including rejections.** `screened_log.csv` holds every
  posting seen, so I can check whether a good job was wrongly rejected. The
  reported counts must reconcile with the log rows.
- **Learning from disagreement.** When I overrule the agent, the decision
  and reason go to `decision_log.csv`. Thresholds change from those rows, not
  from guesses (see the 2026-09-09 revision in `application_rules.md`).
- **Human in the loop by design.** Agents never submit, sign, accept terms,
  create accounts, type passwords, or touch CAPTCHAs. Identity documents are
  never given to an agent at all.
- **Honesty rules for generated writing.** The cover letter rules come from
  real errors, such as describing a simulated-population study as if it had
  human participants. They are mandatory checks, not style tips.

## Results so far

From 12 logged runs between October 9 and November 5, 2026:

- 266 postings opened and judged by the reviewer agent, after the Python
  rules had already rejected the clear mismatches from list view
- One day's per-query search stats are in `examples/`: 18 queries,
  384 result cards, 280 unique postings logged, 211 rejected by hard gates,
  10 presented

## Running it

Requires Claude Code with the Claude in Chrome extension, signed in to
LinkedIn in your own Chrome.

1. Copy the examples and fill in your details (both files are git-ignored):
   ```bash
   cp apply-pilot/candidate_profile.example.json apply-pilot/candidate_profile.json
   cp apply-pilot/agent_handoff_brief.example.md apply-pilot/agent_handoff_brief.md
   ```
2. Put resume PDFs in `apply-pilot/resumes/` (git-ignored) and adjust
   `resume_routing.md`.
3. In Claude Code, from the repo root, ask for "the daily job search" or
   "apply to the top jobs".

The rules files are written for my own profile (degree, projects,
location). Replace them with yours to reuse the system.

## Privacy

This is a scrubbed copy of a private working repo. Personal details,
work-authorization specifics, school and course names, and application
history are replaced with placeholders or removed. The dashboards ship
with headers only.
