"""Browser helpers for the free local job-search agent (no AI involved).

Opens LinkedIn in a dedicated Chrome profile that the user signs in to once by
hand, reads search cards and job descriptions straight from the page, and
stops the moment LinkedIn shows a login wall or security check.

It never clicks Apply, never types into LinkedIn, and never logs in.
Playwright is imported lazily so the parsing helpers (and the tests) work
on a machine without it.
"""
import random
import re
import time

# The JavaScript from daily_prompt.txt "VERIFIED METHOD": one line per job card,
# "<job id> | title / company / location / ... / Posted N ago".
CARDS_JS = r"""
() => [...new Map([...document.querySelectorAll('[componentkey^="job-card-component-ref-"]')]
  .map(c => [c.getAttribute('componentkey'), c])).values()]
  .map(c => c.getAttribute('componentkey').replace('job-card-component-ref-', '')
    + ' | ' + c.innerText.split('\n').map(s => s.trim()).filter(Boolean)
      .filter(s => !/Verified job|^Selected/.test(s)).join(' / '))
"""

# Scroll every scrollable element a little, so LinkedIn loads the rest of the
# 25 cards on a results page (it only renders the ones on screen at first).
SCROLL_JS = r"""
() => {
  for (const el of document.querySelectorAll('*')) {
    if (el.scrollHeight > el.clientHeight + 50 &&
        /(auto|scroll)/.test(getComputedStyle(el).overflowY)) {
      el.scrollTop = el.scrollTop + 900;
    }
  }
  window.scrollBy(0, 900);
}
"""

# Anything that means "a human has to deal with this". Matching any of these
# stops the whole run for the day, same rule the Claude agents follow.
STOP_URL_PARTS = ("/checkpoint", "/login", "/authwall", "/uas/", "/signup")
STOP_TEXT = re.compile(
    r"security verification|unusual activity|verify you('| a)re (a )?human|"
    r"let's do a quick security check|\bcaptcha\b|you've reached the (weekly|monthly) limit|"
    r"sign in to view more jobs",
    re.I,
)

AGE_RE = re.compile(r"((?:Reposted\s+)?\d+\s+(?:minute|hour|day|week|month)s?\s+ago)", re.I)
CLOSED_RE = re.compile(r"no longer accepting applications", re.I)


class Stopped(Exception):
    """LinkedIn put up something only the user should handle."""


def parse_card_line(line):
    """Turn one CARDS_JS line into the dict screening.py add-cards expects."""
    job_id, _, rest = line.partition(" | ")
    job_id = job_id.strip()
    if not job_id.isdigit():
        return None
    parts = [p.strip() for p in rest.split(" / ") if p.strip()]
    # The title is sometimes repeated (visible text + screen-reader text).
    if len(parts) > 1 and parts[0] == parts[1]:
        parts.pop(1)
    age_match = AGE_RE.search(rest)
    card = {
        "job_url": f"https://www.linkedin.com/jobs/view/{job_id}/",
        "job_title": parts[0] if parts else "",
        "company": parts[1] if len(parts) > 1 else "",
        "posted_age": age_match.group(1) if age_match else "",
    }
    if CLOSED_RE.search(rest):
        card.update(outcome="closed", rejection_reason="search card says no longer accepting applications")
    return card


def page_problem(url, text):
    """Return a short description if the page needs a human, else ''."""
    if any(part in url for part in STOP_URL_PARTS):
        return f"LinkedIn redirected to {url}"
    # A real job page can contain these words in its description (a fraud analyst job mentions
    # "unusual activity"), so on a loaded posting only the part above "About the job" is checked.
    about = text.find("About the job")
    match = STOP_TEXT.search(text[:about] if about >= 0 else text[:4000])
    return f"page says '{match.group(0)}'" if match else ""


def posting_facts(text):
    """Posted age and open/closed status from a job page's text."""
    age = AGE_RE.search(text[:3000])
    return {
        "posted_age": age.group(1) if age else "",
        "still_open": "no" if CLOSED_RE.search(text) else "yes",
    }


class Browser:
    """A single Chrome window in the agent's own profile, one page at a time."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._pw = None
        self.context = None
        self.page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright  # lazy: only needed for live runs

        self._pw = sync_playwright().start()
        self.context = self._pw.chromium.launch_persistent_context(
            user_data_dir=self.cfg["chrome_profile_dir"],
            channel=self.cfg.get("chrome_channel") or None,
            headless=bool(self.cfg.get("headless", False)),
            viewport={"width": 1366, "height": 900},
        )
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self

    def __exit__(self, *exc):
        if self.context:
            self.context.close()
        if self._pw:
            self._pw.stop()

    def pause(self):
        """Wait a random, human-like amount of time between page loads."""
        time.sleep(random.uniform(self.cfg.get("min_wait_seconds", 4), self.cfg.get("max_wait_seconds", 9)))

    def open(self, url):
        """Load a page and stop the run if LinkedIn wants a human."""
        self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self.page.wait_for_timeout(2500)
        problem = page_problem(self.page.url, self.text())
        if problem:
            raise Stopped(problem)

    def text(self):
        try:
            return self.page.inner_text("body", timeout=10000)
        except Exception:
            return ""

    def read_cards(self):
        """All job cards on the current results page, after scrolling to load them."""
        lines = []
        for _ in range(6):
            lines = self.page.evaluate(CARDS_JS)
            if len(lines) >= 25:
                break
            self.page.evaluate(SCROLL_JS)
            self.page.wait_for_timeout(1200)
        lines = self.page.evaluate(CARDS_JS)
        return [card for card in (parse_card_line(line) for line in lines) if card]

    def read_posting(self, url):
        """Open one posting and return its text, posted age and open status."""
        self.open(url)
        # Expand a collapsed description. This only reveals text; it is never
        # an Apply or Save button.
        try:
            more = self.page.get_by_role("button", name=re.compile(r"^(see|show) more$|^… more$", re.I))
            if more.count():
                more.first.click(timeout=3000)
                self.page.wait_for_timeout(800)
        except Exception:
            pass
        text = self.text()
        if not text.strip():
            self.page.wait_for_timeout(3000)
            text = self.text()
        facts = posting_facts(text)
        facts["text"] = text
        return facts
