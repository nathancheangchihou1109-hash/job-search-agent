"""Hard rules as plain Python. No AI here: a rule either fires or it does not.

check_hard_rules(job) is the first thing the agent runs on every posting. If a rule
fires, the job is a 'no' no matter how interesting it sounds.
"""
import re
import sys
from pathlib import Path

# Reuse the start-date and years-of-experience checks the local agent already has.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import local_review  # noqa: E402
import screening  # noqa: E402

# Towns inside driving distance of Northport / Westbrook / Metroville.
NEAR = ("northport", "eastford", "westbrook", "metroville", "metroville county")

# Baytown area (50 mi), allowed since 2026-11-30. Several of these names exist in other states too
# (Fremont, Newark, Saratoga...), so they only count when the location also says California.
BAY_AREA = ("baytown", "southvale", "bridgetown", "harborview")

# "cannot sponsor", "unable to sponsor", "does not provide ... sponsorship", "never sponsor", ...
NO_SPONSOR = re.compile(
    r"(cannot|can't|unable to|does not|do not|never|not available|no future|will not)\W+(\w+\W+){0,3}sponsor"
    r"|never sponsor|no future sponsorship"
    r"|sponsorship\W+(\w+\W+){0,6}(is\W+)?not\W+(available|offered|provided)"
    # "unable to provide support or provide sponsorship" (more words between than the first pattern allows)
    r"|(cannot|can't|unable to|does not|do not|will not)\W+(\w+\W+){0,7}sponsorship"
    # "should not require, now or in the future, sponsorship"
    r"|not\W+require\W+(\w+\W+){0,8}sponsorship"
    # A form field: "VISA Sponsorship  No"
    r"|visa sponsorship\W{0,6}no\b", re.I)

# Points taken off both v3 scores (The user, 2026-12-15). Neither one rejects a job.
ELSEWHERE_PENALTY = 10   # on-site/hybrid outside their areas
LATE_START_PENALTY = 5   # starts after January 2027

# Language meaning "must still be a student", which a graduate fails.
NEEDS_STUDENT = re.compile(
    r"currently\s+(enrolled|pursuing|attending)|must\s+be\s+(a\s+)?(current\s+)?(student|enrolled)"
    r"|returning\s+to\s+(school|university|college)|rising\s+(junior|senior)"
    r"|(graduat\w+|degree|completion)[^.\n]{0,40}(2027|2028)|(2027|2028)[^.\n]{0,20}(graduat\w+|graduate)", re.I)
# Expecting more study later (for example a master's) is fine (The user, 2026-12-15).
LATER_STUDY = re.compile(
    r"return(ing)?\s+to\s+(school|university|college)"
    r"|continu\w+\s+(your\s+|their\s+)?(education|studies)"
    r"|(enrolled|enrolling|pursuing)\s+(in\s+)?(a\s+|an\s+)?master"
    r"|(graduat\w+|degree|completion)[^.\n]{0,40}(2027|2028)|(2027|2028)[^.\n]{0,20}(graduat\w+|graduate)", re.I)
# Required course credit is a no: it means being a student now and earning credit for the job.
_CREDIT = r"(academic|course|school|college)\s+credit"
CREDIT_REQUIRED = re.compile(
    r"(must|required to|needs? to)\W+(\w+\W+){0,4}(receive|earn|obtain|be eligible for|qualify for)\W+(\w+\W+){0,2}" + _CREDIT
    + r"|" + _CREDIT + r"\s+(is\s+)?(required|mandatory)"
    + r"|for\s+" + _CREDIT + r"\s+only|credit[- ]only\s+(internship|position)"
    + r"|unpaid[^.\n]{0,30}for\s+" + _CREDIT, re.I)
# Only a warning (The user, 2026-12-15).
UNNAMED_CLIENT = re.compile(
    r"\bour client\b|on behalf of (our|a) client|unnamed client|\bstaffing (agency|firm|company)\b", re.I)
# Citizenship and clearance requirements are a no (The user, 2026-12-15).
# "Preferred" wording and equal-opportunity boilerplate don't match or are skipped.
_US = r"(u\.?\s?s\.?a?\.?|united states)"
_CLEARANCE = r"(security|secret|top[- ]secret|ts/sci|dod)\s+clearance"
CITIZEN_OR_CLEARANCE = re.compile(
    r"\b" + _US + r"\s+citizenship\s+(status\s+)?(is\s+)?(required|mandatory|needed)"
    r"|\b(must|required to|requires?)\s+(be\s+|hold\s+|have\s+|possess\s+)?(an?\s+)?" + _US + r"\s+(citizen(ship)?|person)\b"
    r"|\b" + _US + r"\s+citizens?\s+only\b"
    r"|\b(active|current)\s+" + _CLEARANCE
    + r"|\b(ability|able|eligible|eligibility)\s+(to\s+)?(obtain|get|maintain)[^.\n]{0,40}" + _CLEARANCE
    + r"|\b(requires?|required to (obtain|hold|have)|must (have|hold|possess|obtain))[^.\n]{0,40}" + _CLEARANCE
    + r"|" + _CLEARANCE + r"\s+(is\s+)?(required|mandatory)"
    + r"|\bts/sci\b|\bts\s+clearance\b|\bdoe\s+q\s+clearance"
    + r"|\bclearance required to start:\s*(secret|top[- ]secret)"
    + r"|\bto be an? " + _US + r"\s+person\b"
    + r"|\b" + _US + r"\s+citizenship with\b"
    + r"|\b" + _US + r"\s+citizens,[^.\n]{0,40}permanent residents", re.I)


def citizenship_gate(text):
    """The wording that requires citizenship or a clearance, or ''."""
    for match in CITIZEN_OR_CLEARANCE.finditer(text):
        before = text[max(0, match.start() - 12):match.start()]
        after = text[match.end():match.end() + 30].split("\n")[0]
        if re.search(r"\b(no|not)\s+(\w+\s+)?$", before, re.I) or re.search(r"preferred|a plus|not required", after, re.I):
            continue
        return match.group(0)
    return ""


NEW_GRAD_OK = re.compile(r"new\s+grad|recent\s+(college\s+)?graduate|entry[- ]level", re.I)

END_DATE = re.compile(r"(and\s+)?(an?\s+)?end(ing)?(\s+date)?\s+(of|on|in|by)?\s*[A-Za-z]+\.?\s+(\d{1,2},?\s+)?20\d\d", re.I)

SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|lead|principal|staff|manager|director|head of|vp)\b", re.I)
DEGREE_REQ = re.compile(r"(master'?s|phd|doctorate)[^.\n]{0,40}(required|must|minimum)|(requires|required)[^.\n]{0,30}(master'?s|phd|doctorate)", re.I)


def location_check(location, remote_policy, text=""):
    """Return ('ok'|'violation'|'unknown', reason)."""
    where = f"{location} {remote_policy}".lower()
    onsite_words = re.search(r"on-?site|in-?person|hybrid", where)
    remote_words = "remote" in where
    if remote_words and not re.search(r"remote tag|no remote|remote not permitted", where):
        return "ok", "remote"
    in_california = re.search(r",\s*ca\b|california|bay area", where)
    if any(town in where for town in NEAR) or (in_california and any(town in where for town in BAY_AREA)):
        return "ok", "on-site/hybrid within driving range"
    if onsite_words:
        return "violation", f"on-site/hybrid outside driving range ({location})"
    return "unknown", f"could not tell where this job is ({location} / {remote_policy})"


def check_hard_rules(job):
    """job: dict with title, location, remote_policy, text (the posting body).
    Returns {'passed': bool, 'violations': [...], 'flags': [...]}"""
    title, text = job.get("title", ""), job.get("text", "")
    violations, flags = [], []

    status, why = location_check(job.get("location", ""), job.get("remote_policy", ""), text)
    if status == "violation":
        violations.append("location: " + why)
    elif status == "unknown":
        flags.append("location: " + why)

    match = NO_SPONSOR.search(text)
    if match:
        violations.append(f"sponsorship: posting refuses it ('{match.group(0)[:60]}')")

    # "Product Manager Intern" is an internship, not a senior role.
    # "Staff Research Associate 1" (and Assistant) is an entry-level UC title, not a senior one.
    level_title = re.sub(r"\bstaff research (associate|assistant)\b", "research \\1", title, flags=re.I)
    if SENIOR_TITLE.search(level_title) and not re.search(r"\b(intern|internship)\b", title, re.I):
        violations.append(f"level: senior-style title ('{title}')")
    years = screening.years_required(title)
    if years and years >= 2:
        violations.append(f"level: title asks for {years}+ years")
    gate = local_review.experience_gate(text)
    if gate:
        violations.append("level: " + gate)

    # An END date after January is fine ("starts January 4, 2027 and ends March 2027"), so remove
    # end-date phrases before looking for a late START.
    gate = local_review.start_gate(END_DATE.sub(" ", text))
    if gate:
        flags.append("start: " + gate)

    # Therapy and sales jobs are allowed only in person or hybrid near the user.
    nearby = why == "on-site/hybrid within driving range"
    if not nearby:
        for pattern, label in screening.THERAPY_RULES + screening.SALES_RULES:
            if re.search(pattern, title, re.I):
                violations.append(f"role: {label} away from home")
                break

    credit = CREDIT_REQUIRED.search(text)
    if credit and not re.search(r"\b(no|not)\s+$", text[max(0, credit.start() - 8):credit.start()], re.I):
        violations.append(f"credit: requires course credit ('{credit.group(0)[:60]}')")

    wording = citizenship_gate(text)
    if wording:
        violations.append(f"citizenship: requires US citizenship or a clearance ('{wording[:60]}')")

    if job.get("company", "").strip().lower() in screening.STAFFING_COMPANIES or UNNAMED_CLIENT.search(text):
        flags.append("staffing: may be a recruiter for an unnamed client; check who the employer is")

    student = NEEDS_STUDENT.search(text)
    if LATER_STUDY.search(text):
        flags.append("study: expects further study later, fine if you continue (e.g. a master's)")
    elif student:
        flags.append(f"enrollment: likely screened out, wants a current student or a later graduate ('{student.group(0)[:60]}')")
    elif NEW_GRAD_OK.search(text):
        flags.append("plus: entry-level / new-grad wording, a near-term graduation fits")

    if DEGREE_REQ.search(text):
        flags.append("degree: posting may require a master's/PhD; check before applying")

    return {"passed": not violations, "violations": violations, "flags": flags}
