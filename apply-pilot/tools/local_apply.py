"""Local apply agent: fills job applications in the agent's Chrome and STOPS before Submit.

Runs on the desktop with Ollama (qwen3) and the same Chrome profile local_search.py uses.
For each job on the shortlist it:
  1. builds a one-page resume for that job from resume_master.md (tools/resume_builder.py),
  2. opens the LinkedIn posting and clicks Easy Apply, or follows Apply to the company's site,
  3. creates an account / signs in on that site with the user's job email and the saved password,
     and finishes email verification by reading that Gmail inbox,
  4. fills every field it can (fixed answers first, the local model for the rest),
  5. uploads the tailored resume, and stops on the page with the Submit button.
The user reviews each open tab and clicks Submit themselves. This script never clicks Submit.

  python tools/local_apply.py --make-password        # once: save a job-site password in .env
  python tools/local_apply.py --login-gmail          # once: sign the agent's Chrome into Gmail
  python tools/local_apply.py --shortlist 2026-12-08 --batch 5
  python tools/local_apply.py --shortlist 2026-12-08 --dry-run   # build resumes, open nothing
  python tools/local_apply.py --mark-submitted       # after you submit: record it, delete the resume

What it never does: click Submit/Send/Finish/Certify/e-sign, tick terms or consent boxes, type
passport/SEVIS/I-94/date of birth/SSN, solve CAPTCHAs. Those wait for the user (it pauses and asks).
The model only ever sees agent/profile_public.json, the safe parts of answer_bank.md and the
question; never contact.toml, the password, candidate_profile.json or Gmail.
"""
import argparse
import csv
import datetime
import json
import re
import secrets
import string
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resume_builder  # noqa: E402
import screening  # noqa: E402
from local_config import ROOT, load_config, screening_cmd  # noqa: E402

DASHBOARD = ROOT / "dashboard"
ENV_PATH = ROOT / ".env"
ACCOUNTS = ROOT / "local_agent" / "accounts.csv"
PROFILE_PUBLIC = ROOT / "agent" / "profile_public.json"
ANSWER_BANK = ROOT / "answer_bank.md"
LOG_COLS = ["date", "job_url", "job_title", "company", "platform", "status", "resume_file",
            "left_for_you", "model_answers", "resume_bullets", "resume_rewrites"]
MAX_STEPS = 10   # form pages per application before giving up

# ---------- buttons: the one place that decides what may be clicked ----------

# Any of these on a button means "this sends the application". Never clicked.
FINAL_BUTTON = re.compile(
    r"\bsubmit\b|\bsend\b|\bfinish\b|\bcertify\b|e-?sign|\bsignature\b|sign and|complete (my |your )?application"
    r"|confirm (and|&) (apply|submit)|\bconfirm application|\bdone\b", re.I)
# On an application form, a bare "Apply" button is the submit button too.
APPLY_WORD = re.compile(r"\bapply\b", re.I)
PROGRESS_BUTTON = re.compile(r"^(next|continue|review|save and continue|save & continue|next step|"
                             r"review (your )?application|proceed)\b", re.I)
SIGNUP_BUTTON = re.compile(r"create (an |my )?account|sign up|register|^sign in$|^log ?in$|^continue$|verify", re.I)


class FinalButton(Exception):
    """Raised instead of clicking a button that would submit the application."""


def is_final_button(label, on_form=True):
    label = (label or "").strip()
    if FINAL_BUTTON.search(label):
        return True
    return on_form and bool(APPLY_WORD.search(label))


def safe_click(locator, label, on_form=True, signup_page=False):
    """Click a button unless it would submit the application.

    The only exception: on a page already identified as a sign-up or sign-in page, the
    create-account / sign-in button may be clicked (The user asked for accounts to be made).
    """
    if is_final_button(label, on_form) and not (signup_page and SIGNUP_BUTTON.search(label or "")):
        raise FinalButton(label)
    locator.click(timeout=8000)


# ---------- fixed answers (no model) ----------

WITHHELD = re.compile(r"passport|sevis|i-?94|i-?20|date of birth|birth ?date|\bdob\b|social security|\bssn\b|"
                      r"national id|government id|driver'?s? licen[cs]e|bank|routing|credit card|visa (issue|expir)", re.I)
CONSENT = re.compile(r"\bagree|consent|certify|acknowledge|terms|privacy|attest|i understand|accurate and complete", re.I)
SELF_ID_DECLINE = re.compile(r"decline|do not (wish|want)|don't wish|prefer not|choose not|not to (say|answer|disclose)", re.I)


def contact_answers(contact):
    """Label patterns answered from local_agent/contact.toml (order matters: specific first)."""
    first = contact.get("first_name") or contact["name"].split()[0]
    last = contact.get("last_name") or contact["name"].split()[-1]
    return [
        (r"first name|given name|^first$", first),
        (r"last name|family name|surname|^last$", last),
        (r"preferred name", first),
        (r"full name|^name\b|legal name", contact["name"]),
        (r"e-?mail", contact.get("email", "")),
        (r"phone|mobile|telephone", contact.get("phone", "")),
        (r"linkedin", contact.get("linkedin", "")),
        (r"street|address line 1|^address$", contact.get("street", "")),
        (r"zip|postal", contact.get("zip", "")),
        (r"^city$|city\b", contact.get("address_city", "")),
        (r"\bstate\b|province", contact.get("state", "")),
        (r"country", contact.get("country", "United States")),
        (r"website|portfolio", "example.com/portfolio"),
    ]


# Work authorization verbatim from agent_handoff_brief.md section 3, then answer_bank.md answers.
RULE_ANSWERS = [
    (r"(require|need).{0,40}sponsor|sponsorship", "Yes"),
    (r"(legally )?authori[sz]ed to work|eligible to work|right to work", "Yes"),
    (r"at least 18|18 years|over 18|of legal age", "Yes"),
    (r"(ever|previously|currently).{0,40}(work|employ|contract|intern).{0,40}(for|at|with|by) (us|this|our|the company)"
     r"|former employee|worked (here|for us) before", "No"),
    (r"referr|know anyone|relatives?.{0,20}(work|employ)|how did you hear.*employee", "No"),
    (r"non-?compete|restrictive (covenant|agreement)", "No"),
    (r"highest (level of )?(education|degree).{0,30}(completed|earned|attained)", "<EDIT: highest completed education>"),
    (r"(school|university|college|institution)( name)?$|which (school|university)", "<EDIT: school name>"),
    (r"\bgpa\b|grade point", "<GPA>"),
    (r"graduat\w* (date|year|month)|expected graduation|when (do|will) you graduate", "<EDIT: graduation month and year>"),
    (r"\bmajor\b|field of study|discipline", "<EDIT: major>"),
    (r"\bdegree\b(?!.*highest)", "Bachelor's"),
    (r"start date|available to start|earliest.{0,20}start|when can you start", "Flexible"),
    (r"notice period", "Immediately"),
    (r"how did you hear|where did you (hear|find|see)|source", "LinkedIn"),
    (r"disabilit", "<EDIT: disability answer>"),
    (r"veteran", "<EDIT: veteran status answer>"),
    (r"\brace\b", "<EDIT: race answer>"),
    (r"salary|compensation|pay expectation|desired pay", "Open to discussion"),
]
SELF_ID_ASK = re.compile(r"gender|sex\b|hispanic|latino|ethnicity|sexual orientation|transgender|pronoun", re.I)


def pick_option(options, wanted):
    """The option that means `wanted` (exact, then contains, then yes/no starts), or None."""
    if not options:
        return wanted
    low = [o.lower().strip() for o in options]
    w = wanted.lower().strip()
    for o, lo in zip(options, low):
        if lo == w:
            return o
    for o, lo in zip(options, low):
        if w in lo or (len(lo) > 2 and lo in w):
            return o
    if w in ("yes", "no"):
        for o, lo in zip(options, low):
            if lo.startswith(w):
                return o
    return None


def fixed_answer(field, contact):
    """('answer', value) / ('leave', why) / (None, '') when the model should decide.

    field: {"label", "kind" (text/select/radio/checkbox/file/textarea/password), "options", "required"}
    """
    label, kind, options = field["label"], field["kind"], field.get("options") or []
    if WITHHELD.search(label):
        return "leave", "withheld (brief section 9): fill it yourself"
    if kind == "checkbox" and CONSENT.search(label + " " + " ".join(options)):
        return "leave", "terms / consent box: tick it yourself"
    if re.search(r"signature|sign your name|type your (full )?name to sign", label, re.I):
        return "leave", "e-signature: yours to sign"
    if kind == "password":
        return "leave", "password field on the application form"
    if kind == "file":
        if re.search(r"resume|cv\b|curriculum", label, re.I):
            return "answer", "__RESUME__"
        return "leave", "file upload the agent can't match"
    if re.search(r"cover letter", label, re.I):
        return "leave", "cover letter: add your own if you want one"
    if re.search(r"authori[sz]", label, re.I) and re.search(r"sponsor", label, re.I):
        return "leave", "work authorization + sponsorship in one question: brief section 3 says ask the user"
    if re.search(r"relocat", label, re.I):
        return "leave", "relocation: brief section 10 says ask the user"
    if SELF_ID_ASK.search(label):
        choice = next((o for o in options if SELF_ID_DECLINE.search(o)), None)
        return ("answer", choice) if choice else ("leave", "self-ID with no decline option")
    if kind in ("text", "textarea", "select", "radio", "combobox"):
        for pattern, value in contact_answers(contact):
            if value and re.search(pattern, label, re.I):
                chosen = pick_option(options, value)
                return ("answer", chosen) if chosen else ("leave", f"no option matches '{value}'")
    for pattern, value in RULE_ANSWERS:
        if re.search(pattern, label, re.I):
            if field.get("numeric") and not value[0].isdigit():
                return "leave", "needs a number (salary?): your call"
            chosen = pick_option(options, value)
            return ("answer", chosen) if chosen else ("leave", f"no option matches '{value}'")
    return None, ""


# ---------- model answers (only profile_public + safe answer bank) ----------

ANSWER_SCHEMA = {"type": "object",
                 "properties": {"answer": {"type": "string"}, "confident": {"type": "boolean"}},
                 "required": ["answer", "confident"]}
# answer_bank.md sections the model may see. Not Contact Email or Standard Screening Questions
# (home address), which Python fills itself from contact.toml.
SAFE_SECTIONS = ("Work Authorization", "Location", "Compensation", "Start Date", "Why This Company",
                 "Why This Role", "Portfolio / Work Samples", "Custom Questions", "Optional Questions")


def safe_answer_bank(path=ANSWER_BANK):
    text = Path(path).read_text(encoding="utf-8")
    parts = re.split(r"(?m)^## ", text)
    return "\n".join("## " + p for p in parts if p.split("\n", 1)[0].strip() in SAFE_SECTIONS)


def model_prompt(field, job_title, company, profile, bank):
    options = f"\nChoose EXACTLY one of these options: {json.dumps(field['options'])}" if field.get("options") else ""
    return f"""You fill one job-application question for a student, using ONLY the facts below.
If the facts don't answer it, return confident=false and an empty answer. Never invent experience,
numbers, dates, employers or tools. Keep free-text answers to 2-4 plain sentences, first person,
no em-dashes.

JOB: {job_title} at {company}
STUDENT PROFILE: {json.dumps(profile)}
ANSWER BANK:
{bank}

QUESTION: {field['label']}{options}"""


def model_answer(cfg, field, job_title, company, ask=None):
    """Ask the local model. Returns the answer, or None if it isn't usable."""
    ask = ask or resume_builder.ask_ollama
    profile = json.loads(PROFILE_PUBLIC.read_text(encoding="utf-8"))
    profile.pop("_note", None)   # a note for humans, not facts
    reply = ask(cfg, model_prompt(field, job_title, company, profile, safe_answer_bank()), ANSWER_SCHEMA,
                max_tokens=600)
    answer = (reply.get("answer") or "").strip().replace("—", ", ")
    if not reply.get("confident") or not answer:
        return None
    if field.get("options"):
        return pick_option(field["options"], answer)
    return answer


# ---------- password, accounts, Gmail verification ----------

PASSWORD_SYMBOLS = "!@#$%&*?"


def new_password(length=20):
    """Random password that meets common rules: upper, lower, digit and a symbol."""
    alphabet = string.ascii_letters + string.digits + PASSWORD_SYMBOLS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw) and any(c in PASSWORD_SYMBOLS for c in pw)):
            return pw


def read_env(path=ENV_PATH):
    env = {}
    if Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                env[key.strip()] = value.strip().strip('"')
    return env


def make_password(path=ENV_PATH):
    """Save JOB_SITE_PASSWORD in .env once. Never printed. Returns True if a new one was made."""
    if read_env(path).get("JOB_SITE_PASSWORD"):
        return False
    with open(path, "a", encoding="utf-8") as f:
        f.write(f'\n# Password the local apply agent uses for every job-site account (made {datetime.date.today()})\n'
                f'JOB_SITE_PASSWORD="{new_password()}"\n')
    return True


def note_account(site, path=ACCOUNTS):
    """Remember which sites have an account (site and date only, never the password)."""
    new = not Path(path).exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(["site", "date_created"])
        writer.writerow([site, datetime.date.today().isoformat()])


# A 4-8 character code with at least one digit, shortly after "code" / "verification".
CODE_RE = re.compile(r"(?:code|passcode|verification|one[- ]time|pin)\D{0,60}?\b(?=[A-Z0-9]{4,8}\b)([A-Z0-9]*\d[A-Z0-9]*)\b", re.I)
VERIFY_LINK = re.compile(r"verif|confirm|activat|validat|magic|login\?token|email-?link", re.I)


def extract_verification(text, links):
    """From an email's text and links: ('link', url), ('code', code) or (None, '')."""
    for href in links:
        if href.startswith("http") and VERIFY_LINK.search(href) and "unsubscribe" not in href.lower():
            return "link", href
    match = CODE_RE.search(text)
    if match and any(c.isdigit() for c in match.group(1)):
        return "code", match.group(1)
    return None, ""


def site_words(url, company):
    """Words a verification email's sender or subject should contain for this site."""
    host = urlsplit(url).hostname or ""
    words = {w for w in re.split(r"[.\-]", host) if len(w) > 3 and w not in ("www", "careers", "jobs", "apply", "boards")}
    words |= {w.lower() for w in re.findall(r"[A-Za-z]{4,}", company or "")}
    return words


def get_verification(context, url, company, wait_seconds=180):
    """Open Gmail in a new tab, find this site's verification email from the last hour, read it.

    Only an email whose row mentions the site or company is opened. Nothing is sent, deleted,
    archived or forwarded. Returns ('link'|'code', value) or (None, why).
    """
    words = site_words(url, company)
    gmail = context.new_page()
    query = quote("newer_than:1h (verify OR verification OR confirm OR activate OR code)")
    try:
        waited = 0
        while waited <= wait_seconds:
            gmail.goto(f"https://mail.google.com/mail/u/0/#search/{query}", wait_until="domcontentloaded")
            gmail.wait_for_timeout(5000)
            if "accounts.google.com" in gmail.url:
                return None, "Gmail isn't signed in (run --login-gmail once)"
            rows = gmail.locator("tr.zA")
            for i in range(min(rows.count(), 10)):
                row_text = rows.nth(i).inner_text().lower()
                if any(w in row_text for w in words):
                    rows.nth(i).click()
                    gmail.wait_for_timeout(3000)
                    body = gmail.locator("div.a3s").last
                    text = body.inner_text()
                    links = body.locator("a[href]").evaluate_all("els => els.map(e => e.href)")
                    return extract_verification(text, links)
            gmail.wait_for_timeout(15000)
            waited += 20
        return None, "no verification email arrived"
    finally:
        gmail.close()


# ---------- reading and filling a form ----------

# Marks every visible field with data-la-idx and describes it. Radios are grouped per question.
FIELDS_JS = r"""
(root) => {
  const scope = root || document;
  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 &&
                          getComputedStyle(el).visibility !== 'hidden'; };
  const text = el => (el ? el.innerText || el.textContent || '' : '').replace(/\s+/g, ' ').trim();
  const labelOf = el => {
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    if (el.id) { const l = scope.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return text(l); }
    const wrap = el.closest('label'); if (wrap) return text(wrap);
    const by = el.getAttribute('aria-labelledby');
    if (by) return by.split(' ').map(id => text(document.getElementById(id))).join(' ');
    const box = el.closest('fieldset, [role=group], .form-group, .field, div');
    const legend = box && box.querySelector('legend, label, .label, span');
    return legend ? text(legend) : (el.placeholder || el.name || '');
  };
  // Clear marks from the previous page so each index points at exactly one element.
  document.querySelectorAll('[data-la-idx]').forEach(e => e.removeAttribute('data-la-idx'));
  document.querySelectorAll('[data-la-radio]').forEach(e => e.removeAttribute('data-la-radio'));
  const out = []; const seenRadio = new Set(); let i = 0;
  for (const el of scope.querySelectorAll('input, select, textarea')) {
    const type = (el.type || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (type !== 'file' && !visible(el)) continue;
    let kind = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : type;
    if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete')) kind = 'combobox';
    if (['email', 'tel', 'url', 'number', 'date'].includes(kind)) kind = 'text';
    const idx = String(i++); el.setAttribute('data-la-idx', idx);
    const field = {idx, kind, label: labelOf(el).slice(0, 300), required: el.required ||
                   el.getAttribute('aria-required') === 'true' || /\*/.test(labelOf(el)),
                   numeric: type === 'number', value: el.value || '', options: []};
    if (kind === 'select') {
      field.options = [...el.options].map(o => o.text.trim()).filter(t => t && !/^(select|choose|please)/i.test(t));
      // The first option is usually a "Select..." placeholder, so only a later choice counts as filled.
      field.value = el.selectedIndex > 0 && !/^(select|choose|please)/i.test(el.options[el.selectedIndex].text) ? el.value : '';
    }
    if (kind === 'radio') {
      if (seenRadio.has(el.name)) continue; seenRadio.add(el.name);
      const group = [...scope.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)];
      group.forEach((r, n) => r.setAttribute('data-la-radio', `${idx}:${n}`));
      field.options = group.map(r => { const l = r.id && scope.querySelector(`label[for="${CSS.escape(r.id)}"]`);
                                       return l ? text(l) : (r.value || ''); });
      const fs = el.closest('fieldset'); const lg = fs && fs.querySelector('legend');
      if (lg) field.label = text(lg).slice(0, 300);
      field.value = group.some(r => r.checked) ? 'checked' : '';
    }
    if (kind === 'checkbox') field.value = el.checked ? 'checked' : '';
    out.push(field);
  }
  return out;
}
"""

BUTTONS_JS = r"""
(root) => { document.querySelectorAll('[data-la-btn]').forEach(e => e.removeAttribute('data-la-btn'));
  return [...(root || document).querySelectorAll('button, input[type=submit], [role=button], a.button, a[class*=btn]')]
  .filter(b => { const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !b.disabled; })
  .map((b, i) => { b.setAttribute('data-la-btn', String(i));
                   return {idx: String(i), label: (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim()}; }); }
"""


def fill_field(page, field, value, resume_path):
    """Put one answer into the page. Returns a note if it couldn't."""
    el = page.locator(f'[data-la-idx="{field["idx"]}"]')
    kind = field["kind"]
    if kind == "file":
        el.set_input_files(str(resume_path))
    elif kind == "select":
        el.select_option(label=value)
    elif kind == "radio":
        n = field["options"].index(value)
        page.locator(f'[data-la-radio="{field["idx"]}:{n}"]').check(force=True)
    elif kind == "combobox":
        el.fill(value)
        page.wait_for_timeout(800)
        el.press("ArrowDown")
        el.press("Enter")
    else:
        el.fill(value)
    return ""


def fill_page(page, root, job, ctx):
    """Fill every field on the current form page. Returns the list of things left for the user."""
    left = []
    fields = root.evaluate(FIELDS_JS) if root is not None else page.evaluate(FIELDS_JS, None)
    for field in fields:
        if field["kind"] != "file" and field["kind"] != "checkbox" and field["value"]:
            continue   # already filled (LinkedIn pre-fills email and phone)
        verdict, value = fixed_answer(field, ctx["contact"])
        if verdict is None and field["kind"] not in ("file", "checkbox"):
            try:
                value = model_answer(ctx["cfg"], field, job["job_title"], job["company"])
            except Exception as error:   # Ollama slow or down: leave this one field
                value, ctx["model_errors"] = None, ctx.get("model_errors", 0) + 1
                print(f"    model failed on '{field['label'][:50]}': {type(error).__name__}")
            if value:
                ctx["model_answers"][field["label"][:120]] = value
                verdict = "answer"
            else:
                verdict, value = "leave", "not in your files"
        if verdict is None:
            verdict, value = "leave", "checkbox the agent doesn't tick"
        if verdict == "leave":
            if field["required"] or WITHHELD.search(field["label"]) or CONSENT.search(field["label"]):
                left.append(f"{field['label'][:90]} ({value})")
            continue
        try:
            note = fill_field(page, field, value, ctx["resume"])
            if note:
                left.append(f"{field['label'][:90]} ({note})")
        except Exception as error:
            left.append(f"{field['label'][:90]} (couldn't fill: {type(error).__name__})")
    return left


def buttons(root):
    return root.evaluate(BUTTONS_JS)


def press_progress(page, root):
    """Click Next/Continue/Review if there is one. Returns 'moved', 'final' or 'stuck'."""
    found = buttons(root)
    for b in found:
        if PROGRESS_BUTTON.search(b["label"]) and not is_final_button(b["label"]):
            safe_click(root.locator(f'[data-la-btn="{b["idx"]}"]'), b["label"])
            page.wait_for_timeout(2500)
            return "moved"
    if any(is_final_button(b["label"]) for b in found):
        return "final"
    return "stuck"


# ---------- page types ----------

CAPTCHA = re.compile(r"captcha|i'?m not a robot|verify you are human|security check|hcaptcha", re.I)
SIGNUP_TEXT = re.compile(r"create (an |your )?account|sign up|register|new user", re.I)
SIGNIN_TEXT = re.compile(r"sign in|log ?in|existing user", re.I)
VERIFY_TEXT = re.compile(r"verification code|verify your email|check your (email|inbox)|confirm your email|"
                         r"we('ve| have) sent|enter the code", re.I)


def page_kind(text, n_password):
    """'captcha', 'verify', 'signup', 'signin' or 'form'."""
    if CAPTCHA.search(text[:6000]):
        return "captcha"
    if VERIFY_TEXT.search(text[:6000]) and n_password == 0:
        return "verify"
    if n_password >= 2 or (n_password == 1 and SIGNUP_TEXT.search(text[:4000]) and not SIGNIN_TEXT.search(text[:600])):
        return "signup"
    if n_password == 1:
        return "signin"
    return "form"


def platform_of(url):
    host = (urlsplit(url).hostname or "").lower()
    for key, name in (("linkedin.com", "LinkedIn Easy Apply"), ("greenhouse", "Greenhouse"), ("lever.co", "Lever"),
                      ("ashbyhq", "Ashby"), ("myworkday", "Workday"), ("icims", "iCIMS"), ("oraclecloud", "Oracle"),
                      ("taleo", "Taleo"), ("smartrecruiters", "SmartRecruiters"), ("jobvite", "Jobvite"),
                      ("successfactors", "SuccessFactors"), ("bamboohr", "BambooHR"), ("workable", "Workable")):
        if key in host:
            return name
    return host or "unknown"


def do_account(page, kind, contact, password, signup_page=True):
    """Fill email + password on a sign-up or sign-in page and press its button."""
    email = contact["email"]
    for el in page.locator("input[type=email], input[name*=email i], input[id*=email i]").all():
        if el.is_visible():
            el.fill(email)
    for el in page.locator("input[type=password]").all():
        if el.is_visible():
            el.fill(password)
    for b in buttons(page):
        if SIGNUP_BUTTON.search(b["label"]):
            safe_click(page.locator(f'[data-la-btn="{b["idx"]}"]'), b["label"], signup_page=True)
            page.wait_for_timeout(4000)
            if kind == "signup":
                note_account(urlsplit(page.url).hostname or "")
            return True
    return False


def pause_for_user(message, ctx):
    """Ask the user to do one thing in the open window, then carry on."""
    if ctx.get("no_pause"):
        return False
    input(f"    >>> {message}\n    Press Enter here when done (or just Enter to skip)... ")
    return True


# ---------- one application ----------

def apply_one(context, job, ctx):
    """Fill one application in a new tab. Returns (status, platform, left_for_you)."""
    page = context.new_page()
    page.goto(job["job_url"], wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)
    text = page.inner_text("body")
    if re.search(r"no longer accepting applications", text, re.I):
        return "skipped", "LinkedIn", ["posting is closed"]

    easy = page.get_by_role("button", name=re.compile(r"easy apply", re.I))
    if easy.count():
        easy.first.click()
        page.wait_for_timeout(2500)
        return fill_steps(page, page.locator("[role=dialog]").first, job, ctx, "LinkedIn Easy Apply")

    apply_btn = page.get_by_role("button", name=re.compile(r"^apply", re.I))
    if not apply_btn.count():
        apply_btn = page.get_by_role("link", name=re.compile(r"^apply", re.I))
    if not apply_btn.count():
        return "needs_you", "LinkedIn", ["no Apply button found on the posting"]
    try:
        with context.expect_page(timeout=10000) as new_tab:
            apply_btn.first.click()   # opens the company's site; this is the posting, not a form
        site = new_tab.value
        page.close()
    except Exception:
        site = page   # some postings open the site in the same tab
    site.wait_for_load_state("domcontentloaded")
    site.wait_for_timeout(3000)
    return fill_steps(site, None, job, ctx, platform_of(site.url))


def fill_steps(page, root, job, ctx, platform):
    """Walk the form page by page: accounts, verification, fields, Next. Stop at Submit."""
    left_all = []
    password = ctx["password"]
    for _ in range(MAX_STEPS):
        scope = root if root is not None else page
        text = scope.inner_text() if root is not None else page.inner_text("body")
        kind = page_kind(text, page.locator("input[type=password]:visible").count())
        if kind == "captcha":
            if not pause_for_user(f"CAPTCHA on {platform}: please solve it in the open window.", ctx):
                return "needs_you", platform, left_all + ["CAPTCHA"]
            continue
        if kind in ("signup", "signin"):
            if not password:
                return "needs_you", platform, left_all + ["no JOB_SITE_PASSWORD in .env (run --make-password)"]
            if not do_account(page, kind, ctx["contact"], password):
                return "needs_you", platform, left_all + [f"{kind} page: couldn't find the button"]
            if page_kind(page.inner_text("body"), page.locator("input[type=password]:visible").count()) == kind:
                # Still on the same page: a terms box or a rule the agent can't meet.
                if not pause_for_user(f"{platform} {kind}: finish this page (terms box, password rule?).", ctx):
                    return "needs_you", platform, left_all + [f"{kind} page needs you"]
            continue
        if kind == "verify":
            how, value = get_verification(page.context, page.url, job["company"])
            if how == "link":
                page.goto(value, wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
            elif how == "code":
                code_box = page.locator("input[name*=code i], input[id*=code i], input[autocomplete=one-time-code], "
                                        "input[type=text]:visible").first
                code_box.fill(value)
                press_progress(page, page)
            elif not pause_for_user(f"Email verification for {platform}: {value}. Please do it by hand.", ctx):
                return "needs_you", platform, left_all + [f"email verification: {value}"]
            continue

        # A field still on screen from the last page shows up again: list it once.
        left_all += [x for x in fill_page(page, root, job, ctx) if x not in left_all]
        state = press_progress(page, scope)
        if state == "final":
            return ("ready_to_submit" if not left_all else "ready_with_gaps"), platform, left_all
        if state == "stuck":
            # No Next and no Submit: maybe the site wants "Apply" on its posting page to open the form.
            for b in buttons(scope):
                if APPLY_WORD.search(b["label"]) and not FINAL_BUTTON.search(b["label"]) \
                        and page.locator("input:visible, textarea:visible").count() < 3:
                    safe_click(scope.locator(f'[data-la-btn="{b["idx"]}"]'), b["label"], on_form=False)
                    page.wait_for_timeout(3000)
                    break
            else:
                return "needs_you", platform, left_all + ["no Next or Submit button found"]
    return "needs_you", platform, left_all + [f"more than {MAX_STEPS} form pages"]


# ---------- the run ----------

def shortlist_jobs(date):
    """Shortlist jobs still Pending in job_pool.csv, in shortlist order."""
    path = DASHBOARD / f"apply_shortlist_{date}.csv"
    if not path.exists():
        sys.exit(f"No {path.name}. Run: python tools/compare_ratings.py shortlist --date {date} --top 20")
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    _, pool = screening.read_csv(screening.JOB_POOL)
    status = {screening.job_id(r["job_url"]): r["status"] for r in pool if r.get("job_url")}
    return [r for r in rows if status.get(screening.job_id(r["job_url"]), "Pending") == "Pending"]


def job_text(job_url):
    cache = DASHBOARD / "jd_cache" / f"{screening.job_id(job_url)}.json"
    return json.loads(cache.read_text(encoding="utf-8")).get("text", "") if cache.exists() else ""


def log_result(job, status, platform, left, ctx, plan, resume_path):
    path = DASHBOARD / f"local_apply_{datetime.date.today().isoformat()}.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_COLS)
        if new:
            writer.writeheader()
        writer.writerow({
            "date": datetime.date.today().isoformat(), "job_url": job["job_url"], "job_title": job["job_title"],
            "company": job["company"], "platform": platform, "status": status,
            "resume_file": str(resume_path) if resume_path else "", "left_for_you": " | ".join(left),
            "model_answers": json.dumps(ctx.get("model_answers", {}), ensure_ascii=False),
            "resume_bullets": ";".join(b for p in plan["projects"] for b, _ in p["bullets"]) if plan else "",
            "resume_rewrites": json.dumps(plan["rewrites"], ensure_ascii=False) if plan else ""})


def record_status(job, status, platform, left, resume_path):
    """job_pool.csv / application_log.csv through screening.py app-status (never 'Submitted' here)."""
    app_status = "Filled - awaiting user's submit" if status.startswith("ready") else \
        "Skipped" if status == "skipped" else "Needs user"
    subprocess.run(screening_cmd("app-status", "--job-url", job["job_url"], "--status", app_status,
                                 "--platform", platform, "--resume-used", str(resume_path or ""),
                                 "--blocker", "; ".join(left)[:300], "--notes", "Filled by the local apply agent"),
                   check=False, capture_output=True, text=True)


def run(date, batch, dry_run=False, no_pause=False):
    cfg = load_config()
    jobs = shortlist_jobs(date)[:batch]
    contact = resume_builder.load_contact()
    password = read_env().get("JOB_SITE_PASSWORD", "")
    print(f"{len(jobs)} job(s) to fill from apply_shortlist_{date}.csv" + (" (dry run)" if dry_run else ""))
    if not jobs:
        return 0

    built = []
    for job in jobs:
        jid = screening.job_id(job["job_url"])
        path, plan = resume_builder.build_resume(jid, job["job_title"], job["company"], job_text(job["job_url"]),
                                                 cfg=cfg)
        built.append((job, path, plan))
        print(f"- resume for {job['job_title'][:45]} | {job['company'][:25]}: {path.name}"
              + (f" (model failed, keyword pick: {plan['model_error'][:60]})" if plan["model_error"] else ""))
    if dry_run:
        print("Dry run: resumes built, no browser opened, nothing recorded.")
        return 0

    from local_browser import Browser
    summary = []
    with Browser(cfg) as browser:
        for job, path, plan in built:
            ctx = {"cfg": cfg, "contact": contact, "password": password, "resume": path,
                   "model_answers": {}, "no_pause": no_pause}
            print(f"\n{job['job_title']} | {job['company']}")
            try:
                status, platform, left = apply_one(browser.context, job, ctx)
            except FinalButton as stop:   # safety net: a fill step tried to press Submit
                status, platform, left = "ready_to_submit", "?", [f"stopped before '{stop}'"]
            except Exception as error:
                status, platform, left = "needs_you", "?", [f"error: {type(error).__name__}: {str(error)[:120]}"]
            print(f"  {status} on {platform}" + "".join(f"\n    left for you: {x}" for x in left))
            log_result(job, status, platform, left, ctx, plan, path)
            record_status(job, status, platform, left, path)
            summary.append((status, job))
        print("\nDone. Tabs stay open:")
        for status, job in summary:
            print(f"  {status:<16} {job['job_title'][:45]} | {job['company'][:25]}")
        input("\nReview each tab, finish what's left, click Submit yourself. Then run --mark-submitted.\n"
              "Press Enter here to close the browser... ")
    return 0


def mark_submitted():
    """Ask about each filled job; record the yes ones as Submitted and delete their resumes."""
    _, pool = screening.read_csv(screening.JOB_POOL)
    waiting = [r for r in pool if r["status"] == "Filled - awaiting user's submit"]
    for r in waiting:
        if input(f"Did you submit {r['job_title']} | {r['company']}? [y/N] ").strip().lower() == "y":
            subprocess.run(screening_cmd("app-status", "--job-url", r["job_url"], "--status", "Submitted",
                                         "--evidence", "The user submitted"), check=False)
            removed = resume_builder.delete_tailored(screening.job_id(r["job_url"]))
            print(f"  recorded; deleted {', '.join(removed) or 'no resume file'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--shortlist", help="date of apply_shortlist_<date>.csv")
    parser.add_argument("--batch", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true", help="build the resumes only")
    parser.add_argument("--no-pause", action="store_true", help="don't stop for CAPTCHAs / terms; mark needs_you")
    parser.add_argument("--make-password", action="store_true")
    parser.add_argument("--login-gmail", action="store_true")
    parser.add_argument("--mark-submitted", action="store_true")
    args = parser.parse_args()

    if args.make_password:
        made = make_password()
        print("Saved a new JOB_SITE_PASSWORD in .env." if made else "JOB_SITE_PASSWORD already in .env; kept it.")
        return 0
    if args.login_gmail:
        from local_browser import Browser
        with Browser(load_config()) as browser:
            browser.page.goto("https://mail.google.com/")
            input("Sign in to your job Gmail in the window that opened, then press Enter here... ")
        return 0
    if args.mark_submitted:
        mark_submitted()
        return 0
    if not args.shortlist:
        parser.error("give --shortlist <date> (or --make-password / --login-gmail / --mark-submitted)")
    return run(args.shortlist, args.batch, args.dry_run, args.no_pause)


if __name__ == "__main__":
    sys.exit(main())
