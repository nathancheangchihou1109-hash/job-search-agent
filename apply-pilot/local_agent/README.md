# Free local job-search agent

Runs the daily LinkedIn search on your desktop at no token cost. The search
runs every morning on its own. You read one report and pick jobs.

| Step | Done by | Cost |
|---|---|---|
| Run the searches and read the cards | Plain script (Playwright) | Free |
| Screen titles, companies and age, skip postings already seen | `screening.py`, same rules as before | Free |
| Hard gates (closed, Summer 2027, start after January 2027, 2+ years) | Plain rules in Python | Free |
| Score the job description | Local model on your GPU (Ollama) | Free |
| Fill applications | Claude or Codex, only when you ask | Tokens |

The scoring copies Claude's past judgement. Each prompt shows the model
similar postings Claude already scored, plus any corrections you saved.
When the model is unsure, it keeps the job as a **Maybe** instead of
dropping it.

---

## 1. One-time setup (Windows desktop, GPU)

**a. Get the project folder onto the desktop.**
Use [Syncthing](https://syncthing.net) (free, device to device, no cloud) to
sync the `AI agent auto job apply` folder from your laptop.

- Don't use public GitHub. The folder holds identity documents.
- Only the desktop should run the daily search, so the CSV files are never
  written from two places at once.

**b. Install three free programs.**

1. **Python 3.12 or newer** from python.org. On the first installer screen,
   tick **"Add python.exe to PATH"**.
2. **Ollama** from ollama.com. It runs in the background and uses your GPU
   automatically.
3. **Google Chrome**, if it isn't installed yet.

**c. Install Playwright.** Open PowerShell in the `apply-pilot` folder.
(In File Explorer, Shift + right-click the folder, then "Open in Terminal".)
Then run:

```
pip install -r local_agent/requirements.txt
python -m playwright install chromium
```

**d. Download the models for the bake-off** (each is a few GB):

```
ollama pull qwen3:14b
ollama pull gemma3:12b
```

Also check ollama.com/library for any newer model of about 14B or smaller,
which fits in your 16GB card, and pull it too.

**e. Sign in to LinkedIn once, in the agent's own Chrome profile:**

```
python tools/local_search.py --login
```

A Chrome window opens. Sign in yourself, including any 2FA, then press Enter
in the terminal. The agent never sees or types your password. The sign-in
is saved in `local_agent/chrome-profile/`.

## 2. Pick the model: the bake-off (once, about 30 to 60 minutes)

This scores 40 postings Claude has already judged with each model and
compares the results:

```
python tools/local_review.py --rescore --models qwen3:14b,gemma3:12b --n 40
```

It prints a table like:

```
model                  postings  avg gap  agree %  wrong drops  sec each
qwen3:14b                    38      8.2       92            1      14.0
```

- **avg gap**: how far the score lands from Claude's, on average. Aim for
  about 10 or less.
- **agree %**: how often it made the same keep-or-drop call as Claude. Aim
  for 95% or more.
- **wrong drops**: jobs Claude kept that this model would have dropped. This
  is the number that matters most. Aim for 0 to 1.

Put the winner's name in `local_agent/config.toml` (`model = "..."`).

If a thinking model like qwen3 is slow, add `think = false` to the config
and run the bake-off again to see if it stays accurate.

## 3. Try one live day

```
python tools/local_search.py --dry-run --only "research assistant"
python tools/local_daily.py
```

The first command only prints cards: compare them with LinkedIn to check the
job IDs and titles. The second runs the whole day. Then open
`dashboard/daily_report_<today>.md`.

## 4. Make it automatic

In PowerShell, run this once. Replace the path with yours:

```
schtasks /create /tn "Job search" /sc daily /st 08:00 /tr "\"C:\Users\YOU\AI agent auto job apply\apply-pilot\local_agent\run_daily.bat\""
```

- Open Task Scheduler, find "Job search", and check **"Run only when user
  is logged on"**. Chrome needs your desktop session.
- Leave the PC on, or set it to wake for the task.
- On a Mac, point cron or launchd at `local_agent/run_daily.sh` instead.

## 5. Every day

Open `dashboard/daily_report_<date>.md`. It has:

- **Worth applying**: scored above the gate.
- **Maybe, worth a look**: the model was unsure, or the score was just under
  the gate.
- **Near-misses**: the 5 best rejected jobs, so a bad call is easy to spot.
- **STOPPED**: LinkedIn showed a sign-in or security page. Run
  `python tools/local_search.py --login`, deal with it yourself, then run
  `python tools/local_daily.py` again.

**When you disagree with a score**, save your own:

```
python tools/screening.py correct --job-url https://www.linkedin.com/jobs/view/123/ --score 75 --why "real survey work, I'd apply"
```

From then on the model sees your correction as an example, and your
corrections count more than Claude's past calls.

To apply, ask Claude or Codex as before, for example "fill the top 3". The
jobs are in `job_pool.csv` like always.

## Safety rules built in

- **It only reads.** It never clicks Apply, never logs in and never types
  into LinkedIn.
- **It stops on any problem page.** On a login wall, CAPTCHA, security
  check or "unusual activity" notice, it stops for the day and writes
  STOPPED in the report.
- **It goes slowly.** It opens one page at a time, waits 4 to 9 random
  seconds between pages, opens at most 150 postings a day, and runs once a
  day. LinkedIn can still restrict accounts that use automation; that risk
  is the same as with the Claude agents, and this script stays gentle.
- **Nothing leaves your PC.** The model runs locally. Job descriptions are
  cached in `dashboard/jd_cache/`, and every model answer is saved in
  `dashboard/local_scores_<date>.jsonl` so you can check any decision.

## Files

| File | What it does |
|---|---|
| `tools/local_daily.py` | Runs one whole day and writes the report |
| `tools/local_search.py` | Runs the searches and logs the cards (`--login`, `--dry-run`) |
| `tools/local_review.py` | Opens, gates, scores and records postings; `--rescore` runs the bake-off |
| `tools/local_llm.py` | The scoring prompt, built from `application_rules.md`; talks to Ollama |
| `tools/local_browser.py` | Chrome control and the stop checks |
| `local_agent/config.toml` | Model, pacing, daily cap |
