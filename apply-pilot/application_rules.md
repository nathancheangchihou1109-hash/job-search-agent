# Application Rules — <Candidate Name>

## Mode

Selected mode: **Precision** (fewer applications, more tailoring, review before submit).

## First Trial Boundary

Selected first trial boundary, staged:

1. **Trial 1 — Lead finding only.** Find, screen, classify, and populate the dashboard. Do not open application flows or submit anything.
2. **Trial 2+ — Review before every apply.** Ask the user before opening each application flow and before final submit, until the user is confident in the fit-scoring and answers.
   **Current stage (The user, 2026-11-02):** the agent opens and fills out
   applications from job_pool.csv without asking first (`apply-jobs` skill),
   then stops before Submit. The user reviews each open tab and clicks Submit
   themselves. Sign-ins, account creation and CAPTCHAs are left to them.
3. **Later — Limited/full autonomy** (likely migrated to Claude Code): only after the user explicitly says the user trusts the rules enough to stop reviewing every application.

## Fit Scoring and Decision Gate

### Step 1: Hard gates (fail = Skip, do not score)

Claude and v3 (`agent/rules.py`) use the same gates (The user, 2026-12-15):

- Requires 2+ years professional experience, or a senior-style title
- The posting refuses visa sponsorship (silence about sponsorship is fine)
- **Requires academic/course credit** (which means being a student now)
- Therapy/clinical or sales/quota role, UNLESS in person or hybrid near where
  the user lives (Metroville, Northport or Westbrook County, or the Baytown area)
- A required professional license the user doesn't hold
- **Requires US citizenship (or "US person" status) or a security clearance**,
  including the ability to obtain one. "Preferred" is not a gate
- Closed, posted too long ago for the run's window (not checked in compare
  mode), or a duplicate

NOT gates, only warnings: an unnamed-client staffing firm, a required Master's
or PhD, expecting further study later (a master's program, returning to school,
a 2027/2028 graduation), needing to be a current student, and a late start
date.

### Step 2: Score the WORK: two scores, each 0-100 (the same as v3)

- **skills_score** - how well their skills and projects match the work described:
  R, Tableau, Excel, SPSS, jamovi, experimental design, power analysis, ANOVA,
  regression, classification, survey design, literature review, data cleaning.
- **interest_score** - how interesting the work is to them. Higher: psychology
  research and lab work, UX research, consumer insights (especially gaming and
  tech), product analytics, AI research, research with real data analysis.
  A little lower, never a deal-breaker: pure data analyst roles, business,
  finance or marketing, policy, biology or chemistry research, clinical-only.

### Step 2b: Preference deductions

Taken off BOTH scores:

- **-10** on-site or hybrid away from where the user lives (start the notes with
  `ELSEWHERE: <city, state>`)
- **-5** stated start later than January 2027 (including Summer 2027)

### Step 3: Feasibility (a label only)

**Stretch** if the job is elsewhere or has any warning, otherwise **Feasible**.
Check the posting body: a "Remote" tag with an office location or regional
preference is not plain remote.

### Step 4: The verdict

| Verdict | Condition (after deductions) | Outcome |
|---|---|---|
| yes | skills 65+ and interest 65+ | presented |
| maybe | skills 50+ and interest 40+ | presented, notes start `MAYBE` |
| no | everything else | below_threshold |

- Unsure and skills 50+: maybe rather than no.
- A yes that needs them to be a current student (with no later-study option)
  drops to maybe.

Record `fit_score` = the skills score, leave the four old sub-score columns
empty, and put `interest NN` in the reason or notes.

**Present means show it to the user. It does NOT mean apply.**

### Flags: surface, never block

- The warnings listed under Step 1
- Hours above 10-12/week during term, travel, a skill the user would have to learn
- Unpaid, especially with vague hours or "training program" framing

### Decision Logging

Every job presented to the user gets a row in `dashboard/decision_log.csv` once
the user rules on it, including the reason. Yes/no alone is not enough signal to
learn from.

Reason codes: role_mismatch, too_senior, location, hours, sponsorship,
company, not_interesting, timing, good_fit, stretch_worth_trying,
credit_requirement, unpaid_concern, other

**credit_requirement**: the role requires academic credit or a school
sponsorship arrangement. The user does NOT need or want academic credit, so this
is a real blocker for them even when the work itself is a strong match. Add it
to the flag list and surface it prominently.

Note: this code was added after the very first logged decision, where a
70-point job with a perfect 10/10 domain score was rejected on an academic
credit requirement alone. Non-work requirements can override a strong work
match, so surface them clearly rather than burying them in the notes.

The valuable rows are DISAGREEMENTS: high score plus a "no", or low score plus
a "yes". Those are what recalibrate the weights.

### Screening log (recall check)

Every posting the agent evaluates gets a row in `dashboard/screened_log.csv`,
including rejected ones. `job_pool.csv` holds only what passed; the screening
log holds everything seen **that day**. Each run deletes rows from earlier
days before searching, so the file never piles up. Older rows survive only in
git history, if they were committed.

This exists to answer a question a funnel summary cannot: **was a good job
wrongly rejected?** An agent reporting "reviewed 40, presented 2" cannot tell
you whether any of the 38 deserved to be shown. Only the full list can.

Weekly: skim the 40-49 band. If genuinely good roles are sitting there, the
scoring weights are wrong. If it is all noise, the gate is calibrated.

The reported counts must reconcile with the number of rows in the screening
log. A mismatch means something went unlogged.

### Threshold calibration

The 50 / 65 / 80 thresholds are starting guesses, not derived values. They get
adjusted from real decisions, not from reasoning in advance.

Review checkpoint every ~20 logged decisions: pull the disagreements, see
which dimension mispredicted, adjust weights. Expect 30-50 decisions before
patterns are meaningful.

### Path to auto-apply

Auto-apply is the long-term goal. The graduation criterion is the measured
agreement rate between the agent's recommendation and the user's decision across
a meaningful number of jobs, not elapsed time and not confidence. Until the user
reviews that number and explicitly says so, the agent presents and never
submits.

## Targeting Principle (read this before the title lists below)

**Match on the job description, not the job title.** The role families and
titles listed below are REFERENCE POINTS, not a whitelist. If a posting's
described responsibilities and required skills line up with the user's actual
experience, it is in scope even when the title appears nowhere in this file.

- Never skip a posting solely because its title is not listed.
- Read the responsibilities and requirements first, then decide.
- Titles vary widely across employers for the same underlying work.
  "Research Coordinator", "Data & Evaluation Associate", "Insights Analyst",
  "Study Coordinator", "Assessment Specialist" and similar unlisted titles can
  all be strong fits.

What the user actually brings, to match against a JD:

- Experimental design: factorial designs, randomization, power analysis,
  controlling extraneous variables
- Statistical analysis in R: ANOVA and post-hoc testing, regression
  (logistic, ridge, lasso), classification models, cross-validation,
  model diagnostics and assumption testing
- Data cleaning at scale: missingness handling, outlier detection,
  merging and standardizing across sources
- Data visualization and communication: Tableau, ggplot2, building a public
  analysis site, presenting findings
- Literature review and synthesis of peer-reviewed research
- Survey/behavioral research tooling: SPSS, jamovi
- <major(s)> framing

The Skip list below still applies in full. Those are genuine exclusions
(seniority, therapy or sales work away from home, refused sponsorship,
required course credit). Title absence is NOT an exclusion.

## Prioritize

Apply quickly / tailor when a job matches:

- Role families: Research Assistant, UX Research, People Analytics, Quantitative/Behavioral Research (data-leaning)
- Reference titles (illustrative, NOT exhaustive): "Research Assistant", "UX Researcher", "UX Research Intern", "Quantitative UX Researcher", "People Analytics Intern", "Data Analyst Intern", "Research Intern", "Behavioral Research Intern", "Behavioral Science Analyst", "Applied Insights Analyst", "Program Evaluation Analyst", "Impact Evaluation Analyst", "Institutional Research Analyst", "Psychometric Data Analyst", "Assessment Analyst"
- Level: Internship, part-time research assistant, entry-level/student roles
- Freshness: posted in last 24–48 hours preferred
- Locations: Northport / Metroville / Westbrook / Baytown area incl. Bridgetown and Harborview (in-person or hybrid), or Remote (US); on-site or hybrid elsewhere in the US is listed as ELSEWHERE, not rejected
- Company types: open to any — research institutes, university labs, EdTech, consumer/product research teams, corporate People Analytics/HR Analytics teams, general data teams, boutique analytics consultancies
- Industries: open to any industry, as long as the role title and required skills are a genuine match (not limited to a named employer/industry shortlist)
- Work authorization: roles the user's current authorization covers (see the handoff brief)
- Form length: any length acceptable for high-fit Precision targets

## Consider

Review before applying when:

- Stretch role: requires more advanced technical skills than currently listed (e.g. heavy SQL/Python production experience)
- Location ambiguity: unclear onsite frequency for "hybrid" postings
- Compensation ambiguity: unpaid/volunteer status unclear, or unclear if role would satisfy 20+ hrs/week + major-credit requirement
- Company fit uncertain: unfamiliar smaller companies outside the known target list
- Resume variant uncertain: unclear whether "Research Assistant" framing or "UX Research" framing fits the posting better

## Skip

Default skip when:

- Title or level: requires 2+ years of professional experience, or is a senior/full-time non-student role. (Seniority is a valid skip. An unlisted title is not.)
- Required years of experience: 2+ years
- Work authorization: posting explicitly refuses sponsorship
- Academic/course credit required
- Role type: direct one-on-one clinical/therapy work (e.g. RBT, therapist, clinician roles) or sales/quota/commission-driven roles (BDR, Account Executive, quota-based Customer Success), unless in person or hybrid near where the user lives
- Long custom form: only skip if fit is not high (see Prioritize/Consider — Precision mode allows long forms for high-fit roles)
- Missing materials: role requires a portfolio, writing sample, or references the user doesn't have ready — flag as `Needs user`, don't skip outright
- Duplicate or already applied: skip
- Closed role: skip

## Hand Off to User

Stop and ask the user when:

- Legal, identity, work authorization, sponsorship, or compensation wording is unclear or doesn't match the profile.
- A posting's sponsorship, authorization, relocation, or compensation requirement conflicts with the profile.
- CAPTCHA, Cloudflare, login, 2FA, or anti-bot appears.
- Resume upload cannot be verified.
- Portfolio, video, writing sample, references, or custom materials are required.
- Any custom short-answer/cover-letter question needs drafting (Precision mode — the user wants to see and approve tailored language).
- Before every final submit, per the First Trial Boundary above.

Default form behavior:

- Fill clear basic fields automatically from Candidate Profile.
- Ask focused questions for high-impact missing facts instead of stopping the entire workflow.
- Leave voluntary self-ID blank / "Prefer not to say" unless the form requires an answer and the profile's provided values clearly apply.
- Draft custom answers/cover letters grounded only in confirmed resume facts; ask the user to confirm before use.
- Always stop before final submit with a short summary (company, role, resume version used, any custom answers given).

## Status Classification

(unchanged from template)

- `Pending`: worth later review or application, no known high-impact blocker.
- `Needs user`: missing user-owned fact or action blocks the decision (sponsorship, comp, relocation, login, CAPTCHA, upload, sensitive answer, missing materials).
- `Skipped`: does not match rules or is not worth applying.
- `Blocked`: attempted workflow could not safely proceed.
- `Submitted`: explicit confirmation evidence was observed.

## Freshness Policy

- Search jobs posted in the last 24 hours first.
- Expand to 48 hours if needed.
- Older jobs only when fit is unusually strong (e.g. a named target employer like TRI/Honda Research/Experian/Khan Academy/APA).

## Account Policy

- LinkedIn: the user's own account, used only via their logged-in browser session in this chat. No credentials handled or stored by the agent.
- Email: the user's own email, referenced only, never logged into by the agent.
- Job boards: LinkedIn primary; others only if the user explicitly adds them.

If a different account appears, stop and ask.
