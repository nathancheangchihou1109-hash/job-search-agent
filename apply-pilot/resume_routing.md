# Resume Routing — <Candidate Name>

## Strategy

Selected strategy: **Precision tailoring** — apply to fewer high-fit jobs, tailor materials, review before submit.

## Resume File Format

Source resume: `resumes/the user_<Surname>_Resume_General.docx` (DOCX — best format for tailoring).

## Fit Signals

No external fit-score tool in use. Qualitative fit:

| Signal | Notes |
|---|---|
| Responsibilities match | PRIMARY signal. Does the described day-to-day work match the user's experience? Weigh this above the title. |
| Role/title match | Secondary signal only. A non-matching title is not a disqualifier. |
| Level and years match | Internship, entry-level, part-time student RA roles |
| Skill/keyword match | R, statistical methods (ANOVA, regression, cross-validation), experimental design, data cleaning, Tableau |
| Domain/industry match | Research institutes, EdTech, consumer/behavioral research |
| Location/work authorization feasibility | Driveable from Northport, or remote; work authorization fits the role stage |
| Candidate story coherence | <major(s)> framed as "quantitative behavioral research" |
| Form complexity vs value | Long forms acceptable for named target employers or unusually strong fits |

Fit labels:

- High: the described responsibilities map clearly onto the user's experience, regardless of title
- Medium: matches 1 primary role family, industry unclear or adjacent
- Low: only tangential overlap in the actual described work
- Stretch: role asks for more technical depth (e.g. production SQL/Python) than currently listed — still worth a look if otherwise strong fit

## Variant Selection Is JD-Driven

The four variants are framings, not a list of the only roles the user wants.
Pick the variant whose emphasis best matches the posting's described work:

- Heavy on study design, data collection, lab process -> ResearchAssistant
- Heavy on users, qualitative work, product/design research -> UXResearch
- Heavy on modeling, metrics, dashboards, people/org data -> PeopleAnalytics
- Mixed or unclear -> General

If a posting is a genuine fit but its title matches none of the four, still
apply. Choose the closest variant by the JD's actual responsibilities and
note the reasoning in `job_pool.csv`.

## Resume Variants

| Role family | Resume file path | Use for titles | Do not use for | Notes |
|---|---|---|---|---|
| General / unsure fit | `resumes/the user_<Surname>_Resume_General.docx` | Any role where the family below is unclear | — | Broadest variant — use when in doubt |
| Research Assistant | `resumes/the user_<Surname>_Resume_ResearchAssistant.docx` | Research Assistant, Research Intern, Lab Assistant | Pure UX/product or pure data-analytics titles | Drops Project C; keeps Project A, Project B, Project D, Project E |
| UX Research (incl. Quantitative UX) | `resumes/the user_<Surname>_Resume_UXResearch.docx` | UX Researcher, UX Research Intern, Quantitative UX Researcher, Design Research | Heavy ML/data-engineering titles | Drops Project B; keeps Project C, Project A, Project D, Project E |
| People Analytics / Data / Quantitative-Behavioral | `resumes/the user_<Surname>_Resume_PeopleAnalytics.docx` | People Analytics Intern, Data Analyst Intern, HR Analytics, Behavioral Science Analyst, Applied Insights Analyst, Program/Impact Evaluation Analyst, Institutional Research Analyst, Psychometric/Assessment Data Analyst | Pure qualitative/UX-only titles | Drops Project D; keeps Project C, Project A, Project B, Project E — this variant's stats/modeling depth is the best fit for the new quant-leaning role families |

All four variants are one page and differ only in which one project is dropped to keep length.

Every US variant exists as a pair (plain / `_WithExperience`). See the
Experience Section Rule below before choosing.


All four were fact-checked against source documents on 2026-08-30 (see `_backup_data_v1/` and `resumes/_backup_v2/` for the prior state). Verified against: the Project A final paper, the Project B final report in Drive, the Project C site, the Project D literature review, and the Project E poster.

## Experience Section Rule

The user's only employment is a short past job. It is not automatically included.

**Include it only when the job description calls for something it genuinely
demonstrates**, the same test `cover_letter_style.md` applies to letters:

- participant contact, or working directly with people
- running sessions
- explaining material to non-experts
- adapting delivery to an individual's level
- delivery in a second language

By role family:

| Variant | Default | Reasoning |
|---|---|---|
| UXResearch | Use the `_WithExperience` file | Moderating usability sessions is the closest analogue the user has to participant-facing work |
| ResearchAssistant | Use the `_WithExperience` file when the posting mentions participants, sessions, or recruitment; otherwise the plain file | Many RA roles are pure data work |
| General | Plain file | Fallback for unclear roles; projects carry more weight than four lines of unrelated work |
| PeopleAnalytics | Plain file, always | Analytical and internal-stakeholder work. That job adds nothing the projects do not already show, and this variant needs the space |
| AIAgentBuilder | Plain file, always | No overlap |

Every US variant now exists as a pair: the plain file has no Experience
section, and `The user_<Surname>_Resume_<X>_WithExperience.docx` keeps it. Pick per
posting using the test above. Default to the plain file when unsure.

Rule added 2026-09-20 after the user noticed the experience section was on every resume
regardless of fit. The section was present even on resumes where it
added least.

## Tailoring Rules

Tailor only when:

- Fit score or qualitative fit is High.
- Company or role is on the named target list (TRI, Honda Research, Experian, Khan Academy, APA, university labs) or otherwise clearly high priority.
- The user explicitly asks for a custom resume/cover letter.
- The application requires a custom answer or cover letter.

Do not tailor when:

- Role is low fit.
- Form is long and conversion probability is low.
- Stable resume variant is already a strong match.

## Editable Source Requirements

Preferred source format: DOCX — `resumes/the user_<Surname>_Resume_General.docx`.

Versioning rule:

- Never overwrite the source resume.
- Save tailored resumes as new versions (e.g. `The user_<Surname>_Resume_UXResearch.docx`).
- Record the tailored file path in the dashboard (`resume_rules.csv` / `job_pool.csv`).

Truthfulness rule (The user's explicit priority — no inflated language):

- Treat summary, bullets, keywords, metrics, tools, and domain framing as suggestions until the user confirms they are true.
- Reorder, emphasize, tighten, and keyword-align only after truthfulness is confirmed.
- Do not invent experience, metrics, employers, degrees, tools, dates, or authorization.

## Verification

Before submitting:

- Confirm the selected resume is the intended file/version.
- Confirm upload succeeded.
- Confirm the file name displayed on the site matches the selected variant.
