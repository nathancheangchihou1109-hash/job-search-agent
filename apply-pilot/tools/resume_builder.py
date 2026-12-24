"""Build a one-page resume for ONE job from resume_master.md (local agent, no Claude).

resume_master.md holds every true line from the user's resumes. For each job, the local model
(qwen3 through Ollama) picks the projects, bullets and skills that fit the posting, and may
lightly reword a bullet toward the job's words. Python then checks every reworded bullet and
throws the rewrite away (keeping the original) if it adds a number, a tool, a claim, or drops
"simulated" or a team size. Nothing on the resume can come from anywhere but the master doc.

  python tools/resume_builder.py --job 4499006490          # build from dashboard/jd_cache/<id>.json
  python tools/resume_builder.py --job 4499006490 --no-model   # keyword picking only (no Ollama)
  python tools/resume_builder.py --clean                   # delete resumes of jobs marked Submitted

Output: tailored/<job id>.pdf (or .docx if PDF conversion isn't available). The folder is
gitignored and each file is deleted once the user marks that job Submitted.

Contact details come from local_agent/contact.toml and are never shown to the model.
"""
import argparse
import json
import re
import sys
import tomllib
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from local_config import ROOT, load_config  # noqa: E402

MASTER = ROOT / "resume_master.md"
CONTACT = ROOT / "local_agent" / "contact.toml"
TAILORED = ROOT / "tailored"
JD_CACHE = ROOT / "dashboard" / "jd_cache"

# Always 5 projects so the page is full (The user, 2026-12-10); fit_one_page trims bullets, not projects.
MAX_PROJECTS, MIN_PROJECTS = 5, 5
MAX_BULLETS_PER_PROJECT = 4
LINE_BUDGET = 52          # one US Letter page; 56 spilled onto page 2 when exported (2026-12-10)
CHARS_PER_LINE = 112      # a bullet line at 10 pt Calibri across 7.3 in

# Words that turn a bullet into a bigger claim. A rewrite may only use one if the original did.
CLAIM_WORDS = ("led", "lead", "managed", "manage", "increased", "improved", "reduced", "launched", "owned",
               "spearheaded", "supervised", "mentored", "solely", "independently", "alone", "single-handedly",
               "solo", "drove", "grew", "saved", "boosted", "optimized", "expert", "advanced", "proficient")

# The tutoring job is only worth its space when the job is about working with people (resume_routing.md).
PEOPLE_WORK = re.compile(r"participant|session|recruit|tutor|teach|mentor|cantonese|mandarin|bilingual|"
                         r"client-facing|patient|interview(ing)? (participants|users|people)|front desk|outreach", re.I)
NO_TUTOR_TITLE = re.compile(r"analytics|analyst|data|\bAI\b|machine learning|engineer|developer|scientist", re.I)
DATA_FIRST = re.compile(r"data|analytics|analyst|statistic|\bAI\b|machine learning|quantitative|modeling", re.I)


# ---------- reading the master doc ----------

def load_master(path=MASTER):
    """Parse resume_master.md into sections of entries.

    Returns {"Education": [entry], "Experience": [...], "Projects": [...], "Skills": {group: [items]}}.
    An entry is {"id", "title", "fields": {key: value}, "bullets": [(id, text)]}.
    Lines starting with ">" are rules for the agent and are skipped.
    """
    master = {"Education": [], "Experience": [], "Projects": [], "Skills": {}}
    section, entry, group = None, None, None
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section, entry, group = line[3:].strip(), None, None
            continue
        if section not in master or not line or line.startswith(">"):
            continue
        if section == "Skills":
            if line.startswith("### "):
                group = line[4:].strip()
                master["Skills"][group] = []
            elif line.startswith("- ") and group:
                # Skills are separated by semicolons, since some items contain commas.
                master["Skills"][group] += [i.strip() for i in line[2:].split(";") if i.strip()]
            continue
        head = re.match(r"### \[([\w-]+)\]\s*(.+)", line)
        if head:
            entry = {"id": head.group(1), "title": head.group(2).strip(), "fields": {}, "bullets": []}
            master[section].append(entry)
            continue
        if entry is None or not line.startswith("- "):
            continue
        bullet = re.match(r"- \[([\w-]+)\]\s*(.+)", line)
        if bullet:
            entry["bullets"].append((bullet.group(1), bullet.group(2).strip()))
        elif ":" in line:
            key, _, value = line[2:].partition(":")
            entry["fields"].setdefault(key.strip(), value.strip())
    return master


def all_master_text(master):
    """Every word in the master doc, for checking that a rewrite invents nothing."""
    parts = []
    for section in ("Education", "Experience", "Projects"):
        for e in master[section]:
            parts += [e["title"], *e["fields"].values(), *(t for _, t in e["bullets"])]
    for items in master["Skills"].values():
        parts += items
    return " ".join(parts)


def load_contact(path=CONTACT):
    if not Path(path).exists():
        sys.exit(f"Missing {path}. Copy local_agent/contact.example.toml to contact.toml and fill it in.")
    with open(path, "rb") as f:
        return tomllib.load(f)


# ---------- checking a reworded bullet ----------

def _numbers(text):
    return set(re.findall(r"\d[\d,.]*\d|\d", text))


def _words(text):
    return set(re.findall(r"[a-z][a-z'-]*", text.lower()))


def check_rewrite(original, new, master_text):
    """Return (text to use, reason). Any doubt keeps the original bullet."""
    new = (new or "").strip()
    if not new or new == original:
        return original, "unchanged"
    if len(new) > len(original) * 1.25 + 20:
        return original, "rewrite too long"
    if not _numbers(new) <= _numbers(original):
        return original, f"rewrite added a number ({', '.join(sorted(_numbers(new) - _numbers(original)))})"
    added_claims = [w for w in CLAIM_WORDS if w in _words(new) and w not in _words(original)]
    if added_claims:
        return original, f"rewrite added a claim word ({', '.join(added_claims)})"
    if "simulated" in original.lower() and "simulated" not in new.lower():
        return original, "rewrite dropped 'simulated'"
    for team in re.findall(r"\d+-person team", original):
        if team not in new:
            return original, f"rewrite dropped '{team}'"
    # A capitalized word or tool name (R, SPSS, G*Power) that appears nowhere in the master doc
    # is a new tool or proper noun. The first word of the bullet is allowed to be capitalized.
    known = master_text.lower()
    tokens = re.findall(r"[A-Za-z][\w*+#./-]*", new)
    for token in tokens[1:]:
        if (token[0].isupper() or any(c in token for c in "*+#")) and token.lower() not in known:
            return original, f"rewrite added '{token}', which is not in the master doc"
    return new, "reworded"


# ---------- choosing what goes on the resume ----------

def _digits(bullet_id):
    """Which numbered points a bullet covers: 'endo-12s' covers 1 and 2, 'text-1' covers 1."""
    tail = bullet_id.rsplit("-", 1)[-1]
    return set(re.findall(r"\d", tail))


def drop_overlaps(bullet_ids):
    """Keep the first of any bullets that say the same point (a long and a short version)."""
    kept, used = [], set()
    for bid in bullet_ids:
        prefix = bid.rsplit("-", 1)[0]
        points = {(prefix, d) for d in _digits(bid)}
        if points & used:
            continue
        kept.append(bid)
        used |= points
    return kept


def keyword_pick(master, job_text):
    """Model-free choice: score projects by shared words with the job, take each one's long bullets."""
    job_words = _words(job_text)

    def score(project):
        text = " ".join([project["title"], project["fields"].get("Fits", ""), *(t for _, t in project["bullets"])])
        return len(_words(text) & job_words)

    projects = sorted(master["Projects"], key=score, reverse=True)[:5]
    bullets = []
    for p in projects:
        # Long versions only: ids whose last part is just a number.
        long_ids = [bid for bid, _ in p["bullets"] if re.fullmatch(r"\d+", bid.rsplit("-", 1)[-1])]
        bullets += long_ids[:3]
    # Whole-word match, so the skill "R" doesn't match every word with an r in it.
    skills = [s for items in master["Skills"].values() for s in items
              if re.search(r"(?<![\w])" + re.escape(s) + r"(?![\w])", job_text, re.I)]
    skills += ["R", "SPSS", "Excel", "Tableau", "experimental design", "regression", "data cleaning"]
    return {"projects": [p["id"] for p in projects], "bullets": bullets, "skills": skills, "rewrites": []}


PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "projects": {"type": "array", "items": {"type": "string"}},
        "bullets": {"type": "array", "items": {"type": "string"}},
        "skills": {"type": "array", "items": {"type": "string"}},
        "rewrites": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
            "required": ["id", "text"]}},
    },
    "required": ["projects", "bullets", "skills", "rewrites"],
}


def pick_prompt(master, job_title, company, job_text):
    """The model sees the master doc's projects and skills (no contact details) and the job."""
    lines = []
    for p in master["Projects"]:
        lines.append(f"PROJECT {p['id']}: {p['title']} (fits: {p['fields'].get('Fits', '')})")
        lines += [f"  {bid}: {text}" for bid, text in p["bullets"]]
    skills = "; ".join(f"{g}: {', '.join(items)}" for g, items in master["Skills"].items())
    return f"""You build a one-page resume for a student by PICKING from their true resume lines.

JOB: {job_title} at {company}
{job_text[:6000]}

THEIR PROJECTS AND BULLETS:
{chr(10).join(lines)}

THEIR SKILLS: {skills}

Return JSON:
- projects: exactly 5 project ids, best fit for this job first.
- bullets: for each chosen project, 2 to 4 bullet ids, in the order to show them. A bullet id ending
  in "s" is a short version of other bullets; never pick it together with the bullets it shortens.
- skills: 8 to 16 skills copied exactly from THEIR SKILLS that this job would care about.
- rewrites: optional. For a chosen bullet you may give a lightly reworded version that uses the
  job's words for the SAME thing. Never add numbers, tools, results, or bigger claims (led, managed,
  improved). Keep "simulated" and team sizes. If unsure, leave rewrites empty."""


def ask_ollama(cfg, prompt, schema, max_tokens=1500, timeout=300):
    """One JSON answer from the local model (same settings style as tools/local_llm.py)."""
    body = {"model": cfg["model"], "messages": [{"role": "user", "content": prompt}], "stream": False,
            "format": schema, "options": {"temperature": 0, "num_ctx": 16384, "num_predict": max_tokens}}
    if "think" in cfg:
        body["think"] = bool(cfg["think"])
    request = urllib.request.Request(cfg["ollama_url"].rstrip("/") + "/api/chat",
                                     data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(json.loads(response.read())["message"]["content"])


def clean_pick(master, pick, job_text):
    """Keep only ids that exist; fall back to keyword picking where the model's answer is unusable."""
    projects = {p["id"]: p for p in master["Projects"]}
    chosen = [pid for pid in dict.fromkeys(pick.get("projects", [])) if pid in projects][:MAX_PROJECTS]
    if len(chosen) < MIN_PROJECTS:
        fallback = keyword_pick(master, job_text)
        chosen += [pid for pid in fallback["projects"] if pid not in chosen][: MIN_PROJECTS - len(chosen)]
    owner = {bid: p["id"] for p in master["Projects"] for bid, _ in p["bullets"]}
    bullets = drop_overlaps([b for b in dict.fromkeys(pick.get("bullets", [])) if owner.get(b) in chosen])
    per_project = {pid: [b for b in bullets if owner[b] == pid][:MAX_BULLETS_PER_PROJECT] for pid in chosen}
    for pid, ids in per_project.items():
        if not ids:   # the model chose a project but none of its bullets: use its first two long ones
            per_project[pid] = [bid for bid, _ in projects[pid]["bullets"]
                                if re.fullmatch(r"\d+", bid.rsplit("-", 1)[-1])][:2]
    all_skills = {s.lower(): s for items in master["Skills"].values() for s in items}
    skills = [all_skills[s.lower()] for s in dict.fromkeys(pick.get("skills", [])) if s.lower() in all_skills]
    rewrites = {r["id"]: r["text"] for r in pick.get("rewrites", []) if isinstance(r, dict) and "id" in r}
    return {"projects": chosen, "bullets": per_project, "skills": skills, "rewrites": rewrites}


def choose_experience(master, job_title, job_text):
    """Every job in the master resume; the tutoring job only for people-facing roles."""
    picked = []
    for e in master["Experience"]:
        if e["id"] == "exp-tutor":
            if not PEOPLE_WORK.search(job_text) or NO_TUTOR_TITLE.search(job_title):
                continue
        picked.append(e)
    return picked


def skill_lines(master, chosen):
    """Group the chosen skills into the resume's Technical / AI / Tools / Languages lines."""
    groups = master["Skills"]
    chosen_lower = {s.lower() for s in chosen}

    def take(*names):
        out = [s for g in names for s in groups.get(g, []) if s.lower() in chosen_lower]
        return ["Python (beginner)" if s.lower().startswith("python") else s for s in out]

    technical = take("Software", "Statistics and research methods", "UX research")
    if not technical:   # never leave the Technical line empty
        technical = groups.get("Software", [])[:6]
    lines = [("Technical", technical)]
    ai = take("AI and automation")
    if ai:
        lines.append(("AI & Automation", ai))
    tools = take("Tools")
    if tools:
        lines.append(("Tools", tools))
    lines.append(("Languages", groups.get("Languages", [])))
    return lines


def estimate_lines(plan):
    """Rough page fill: wrapped bullet lines plus headings, compared with LINE_BUDGET."""
    def wrapped(text):
        return max(1, -(-len(text) // CHARS_PER_LINE))

    total = 3 + 2 * 4                    # name + contact, four section headings
    total += 4                           # education (two schools, two lines each)
    for e in plan["experience"]:
        total += 1 + sum(wrapped(t) for _, t in e["bullets"])
    for p in plan["projects"]:
        total += 2 + sum(wrapped(t) for _, t in p["bullets"])
    total += sum(wrapped(f"{k}: {', '.join(v)}") for k, v in plan["skills"])
    return total


def fit_one_page(plan):
    """Drop the last bullet of the longest project until the estimate fits one page."""
    while estimate_lines(plan) > LINE_BUDGET:
        longest = max(plan["projects"], key=lambda p: len(p["bullets"]))
        if len(longest["bullets"]) <= 1:
            if len(plan["projects"]) > MIN_PROJECTS:
                plan["projects"].pop()
                continue
            break
        longest["bullets"].pop()
    return plan


def make_plan(master, job_title, company, job_text, cfg=None, use_model=True):
    """Everything that goes on the resume, plus a record of what the model changed."""
    pick, model_error = None, ""
    if use_model and cfg:
        try:
            pick = ask_ollama(cfg, pick_prompt(master, job_title, company, job_text), PICK_SCHEMA)
        except Exception as error:   # timeouts, bad JSON: fall back to keyword picking
            model_error = f"{type(error).__name__}: {error}"
    if not pick:
        pick = keyword_pick(master, job_text)
    choice = clean_pick(master, pick, job_text)

    master_text = all_master_text(master)
    by_id = {p["id"]: p for p in master["Projects"]}
    rewrite_log = []
    projects = []
    for pid in choice["projects"]:
        p = by_id[pid]
        text_of = dict(p["bullets"])
        bullets = []
        for bid in choice["bullets"][pid]:
            text, why = check_rewrite(text_of[bid], choice["rewrites"].get(bid, ""), master_text)
            if why != "unchanged":
                rewrite_log.append({"id": bid, "result": why, "text": text})
            bullets.append((bid, text))
        projects.append({"id": pid, "title": p["title"], "fields": p["fields"], "bullets": bullets})

    plan = {
        "education": master["Education"],
        "data_first": bool(DATA_FIRST.search(job_title)),
        "experience": choose_experience(master, job_title, job_text),
        "projects": projects,
        "skills": skill_lines(master, choice["skills"]),
        "rewrites": rewrite_log,
        "model_error": model_error,
    }
    return fit_one_page(plan)


# ---------- writing the file ----------

def write_docx(plan, contact, path):
    """Write the plan as a one-page .docx in the same layout as the old General resume."""
    from docx import Document   # lazy: python-docx is only needed when a file is written
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(0.6)
    # 0.45 in top/bottom: at 0.6 a full 5-project page spilled 2 lines onto page 2 (2026-12-10).
    sec.top_margin = sec.bottom_margin = Inches(0.45)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.space_before = Pt(0)
    right_edge = Inches(7.3)

    def para(text="", bold=False, italic=False, size=None, align=None, before=0):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(before)
        if align:
            p.alignment = align
        if text:
            run = p.add_run(text)
            run.bold, run.italic = bold, italic
            if size:
                run.font.size = Pt(size)
        return p

    def heading(text):
        p = para(text.upper(), bold=True, size=10.5, before=6)
        # Bottom border line under the section heading.
        border = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for key, value in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "000000")):
            bottom.set(qn(key), value)
        border.append(bottom)
        p._p.get_or_add_pPr().append(border)

    def left_right(left, right, bold=False, italic=False):
        p = para()
        p.paragraph_format.tab_stops.add_tab_stop(right_edge, WD_TAB_ALIGNMENT.RIGHT)
        run = p.add_run(left)
        run.bold, run.italic = bold, italic
        if right:
            r = p.add_run("\t" + right)
            r.italic = italic
        return p

    def bullet(text):
        p = para()
        p.paragraph_format.left_indent = Inches(0.2)
        p.paragraph_format.first_line_indent = Inches(-0.15)
        p.add_run("•  " + text)

    para(contact["name"], bold=True, size=16, align=WD_ALIGN_PARAGRAPH.CENTER)
    contact_line = "  |  ".join(x for x in (contact.get("city"), contact.get("phone"), contact.get("email"),
                                            contact.get("linkedin")) if x)
    para(contact_line, size=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    heading("Education")
    for e in plan["education"]:
        f = e["fields"]
        degree = f.get("Degree (stats-first order, for data/AI roles)") if plan["data_first"] else None
        left_right(e["title"], f.get("Dates", ""), bold=True)
        left_right(degree or f.get("Degree", ""), f.get("Place", ""))

    if plan["experience"]:
        heading("Experience")
        for e in plan["experience"]:
            title = e["title"] + (f"  |  {e['fields']['Place']}" if e["fields"].get("Place") else "")
            dates = e["fields"].get("Dates", "")
            if "hour" in dates:   # "Oct 2026 – Present | about 10–15 hours per week": hours stay off the page
                dates = dates.split("|")[0].strip()
            left_right(title, dates, bold=True)
            for _, text in e["bullets"]:
                bullet(text)

    heading("Projects")
    for p in plan["projects"]:
        left_right(p["title"], p["fields"].get("Dates", ""), bold=True)
        if p["fields"].get("Context"):
            para(p["fields"]["Context"], italic=True)
        for _, text in p["bullets"]:
            bullet(text)

    heading("Skills")
    for label, items in plan["skills"]:
        p = para()
        p.add_run(f"{label}:  ").bold = True
        p.add_run(", ".join(items))

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return Path(path)


def to_pdf(docx_path):
    """Convert with docx2pdf (uses Word on Windows/Mac). Returns the .docx if that isn't possible."""
    pdf_path = Path(docx_path).with_suffix(".pdf")
    try:
        from docx2pdf import convert
        convert(str(docx_path), str(pdf_path))
        return pdf_path if pdf_path.exists() else Path(docx_path)
    except Exception:
        return Path(docx_path)


def build_resume(job_id, job_title, company, job_text, cfg=None, use_model=True,
                 master_path=MASTER, contact_path=CONTACT, out_dir=TAILORED):
    """Build tailored/<job_id>.pdf (or .docx). Returns (path, plan)."""
    master = load_master(master_path)
    plan = make_plan(master, job_title, company, job_text, cfg=cfg, use_model=use_model)
    docx_path = write_docx(plan, load_contact(contact_path), Path(out_dir) / f"{job_id}.docx")
    return to_pdf(docx_path), plan


def delete_tailored(job_id, out_dir=TAILORED):
    """Remove a job's tailored resume files once it has been submitted."""
    removed = []
    for path in Path(out_dir).glob(f"{job_id}.*"):
        path.unlink()
        removed.append(path.name)
    return removed


def clean_submitted(out_dir=TAILORED):
    """Delete tailored resumes for every job marked Submitted in job_pool.csv."""
    import screening
    _, pool = screening.read_csv(screening.JOB_POOL)
    submitted = {screening.job_id(r["job_url"]) for r in pool if r.get("job_url") and r["status"] == "Submitted"}
    return [name for jid in submitted for name in delete_tailored(jid, out_dir)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--job", help="LinkedIn job id (its text must be in dashboard/jd_cache/)")
    parser.add_argument("--title", default="", help="job title (optional, helps picking)")
    parser.add_argument("--company", default="")
    parser.add_argument("--no-model", action="store_true", help="pick by keywords only, no Ollama")
    parser.add_argument("--clean", action="store_true", help="delete resumes of jobs marked Submitted")
    args = parser.parse_args()

    if args.clean:
        removed = clean_submitted()
        print(f"Deleted {len(removed)} tailored resume file(s).")
        return
    if not args.job:
        parser.error("give --job <id> or --clean")
    cache = JD_CACHE / f"{args.job}.json"
    if not cache.exists():
        sys.exit(f"No saved text for job {args.job} in {JD_CACHE}.")
    text = json.loads(cache.read_text(encoding="utf-8"))["text"]
    path, plan = build_resume(args.job, args.title, args.company, text,
                              cfg=load_config(), use_model=not args.no_model)
    print(f"Resume: {path}")
    print("Projects:", ", ".join(p["title"] for p in plan["projects"]))
    for r in plan["rewrites"]:
        print(f"  {r['id']}: {r['result']}")
    if plan["model_error"]:
        print(f"(model failed, used keyword picking: {plan['model_error']})")


if __name__ == "__main__":
    main()
