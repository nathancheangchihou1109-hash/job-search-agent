"""Offline tests for the free local agent: no browser, no Ollama, no real dashboard files."""
import csv
import datetime
import inspect
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import local_browser  # noqa: E402
import local_daily  # noqa: E402
import local_llm  # noqa: E402
import local_review  # noqa: E402
import local_search  # noqa: E402
import screening  # noqa: E402


def model_answer(**overrides):
    answer = {
        "hard_gate": "", "start_date_stated": "", "responsibilities_why": "survey analysis",
        "score_responsibilities": 35, "skills_why": "R", "score_skills": 20, "level_why": "intern",
        "score_level": 12, "domain_why": "psych", "score_domain": 8, "feasibility": "Feasible",
        "feasibility_why": "remote US", "role_family": "Research Assistant", "level": "Internship",
        "location": "Remote", "remote_policy": "Remote", "resume_variant": "ResearchAssistant",
        "why_matched": "Cleans survey data in R.", "flags": ["sponsorship not stated"], "confidence": "high",
    }
    answer.update(overrides)
    return answer


class BrowserParsingTests(unittest.TestCase):
    def test_card_line(self):
        card = local_browser.parse_card_line(
            "4486978926 | User Experience Research Intern / User Experience Research Intern / Tinder / "
            "Metroville, CA (Hybrid) / $30/hr / Reposted 21 hours ago")
        self.assertEqual(card["job_url"], "https://www.linkedin.com/jobs/view/4486978926/")
        self.assertEqual(card["job_title"], "User Experience Research Intern")
        self.assertEqual(card["company"], "Tinder")
        self.assertEqual(card["posted_age"], "Reposted 21 hours ago")
        self.assertNotIn("outcome", card)

    def test_closed_card_and_junk(self):
        card = local_browser.parse_card_line("123 | Analyst / Acme / No longer accepting applications")
        self.assertEqual(card["outcome"], "closed")
        self.assertIsNone(local_browser.parse_card_line("not-an-id | x"))

    def test_stop_pages(self):
        # Words in the job description itself must not stop the run.
        self.assertEqual(local_browser.page_problem("https://www.linkedin.com/jobs/view/1/",
                         "Ally\nFraud Analyst\nAbout the job\nSpot trends and unusual activity."), "")
        self.assertTrue(local_browser.page_problem("https://www.linkedin.com/checkpoint/challenge/x", ""))
        self.assertTrue(local_browser.page_problem("https://www.linkedin.com/jobs/view/1/",
                                                   "Let's do a quick security check"))
        self.assertEqual(local_browser.page_problem("https://www.linkedin.com/jobs/view/1/",
                                                    "Research Assistant. Analyze survey data."), "")

    def test_posting_facts(self):
        facts = local_browser.posting_facts("Tinder\nMetroville, CA · 1 day ago · Over 100 applicants")
        self.assertEqual(facts, {"posted_age": "1 day ago", "still_open": "yes"})
        self.assertEqual(local_browser.posting_facts("No longer accepting applications")["still_open"], "no")


class GateTests(unittest.TestCase):
    def test_start_dates(self):
        tinder = "The internship program will run from June 1 through August 31, 2027."
        self.assertTrue(local_review.start_gate(tinder))
        self.assertTrue(local_review.start_gate("Join our Summer 2027 cohort."))
        self.assertEqual(local_review.start_gate("Applications close March 15, 2027. Analyze data."), "")
        self.assertEqual(local_review.start_gate("Start date: January 2027."), "")
        self.assertEqual(local_review.start_gate("Analyze survey data in R."), "")
        self.assertTrue(local_review.start_gate("", "Fall 2027"))
        self.assertEqual(local_review.start_gate("", "January 5, 2027"), "")

    def test_experience(self):
        self.assertTrue(local_review.experience_gate("Minimum of 3 years of experience required."))
        self.assertTrue(local_review.experience_gate("Requires at least 2 years of research experience."))
        self.assertEqual(local_review.experience_gate("1-2 years of experience required."), "")
        self.assertEqual(local_review.experience_gate("2+ years of experience preferred."), "")
        self.assertEqual(local_review.experience_gate("At least 3 years of experience or an equivalent combination."), "")


class DecisionTests(unittest.TestCase):
    def scored(self, **overrides):
        return local_llm.clean(json.dumps(model_answer(**overrides)))

    def test_clean_clamps_and_sums(self):
        result = self.scored(score_responsibilities=99, score_skills=-5, resume_variant="Nonsense")
        self.assertEqual(result["score_responsibilities"], 45)
        self.assertEqual(result["score_skills"], 0)
        self.assertEqual(result["fit_score"], 45 + 0 + 12 + 8)
        self.assertEqual(result["resume_variant"], "General")
        with self.assertRaises(ValueError):
            local_llm.clean(json.dumps({"score_skills": 3}))

    def test_gate_table(self):
        self.assertEqual(local_review.gate_outcome(50, "Feasible"), "presented")
        self.assertEqual(local_review.gate_outcome(54, "Stretch"), "below_threshold")
        self.assertEqual(local_review.gate_outcome(90, "Blocked"), "blocked")

    def test_decide(self):
        self.assertEqual(local_review.decide(self.scored())[:2], ("presented", False))
        # Just under the gate -> kept as MAYBE.
        near = self.scored(score_responsibilities=20, score_skills=10, score_level=10, score_domain=5)
        self.assertEqual(local_review.decide(near)[:2], ("presented", True))
        # Far under -> dropped with a reason.
        low = self.scored(score_responsibilities=10, score_skills=5, score_level=5, score_domain=2)
        outcome, maybe, reason, _ = local_review.decide(low)
        self.assertEqual((outcome, maybe), ("below_threshold", False))
        self.assertIn("22/Feasible", reason)
        # An unsure model gate is scored and flagged, a sure one gates.
        unsure = self.scored(hard_gate="maybe 2+ years", confidence="medium")
        self.assertEqual(local_review.decide(unsure)[0], "presented")
        self.assertTrue(local_review.decide(unsure)[3])
        self.assertEqual(local_review.decide(self.scored(hard_gate="RBT role"))[0], "hard_gate")
        # An unsure Blocked is treated as Stretch, a rule gate always wins.
        self.assertEqual(local_review.decide(self.scored(feasibility="Blocked", confidence="low"))[0], "presented")
        self.assertEqual(local_review.decide(self.scored(), "start date after January 2027")[0], "hard_gate")

    def test_payload(self):
        result = self.scored()
        facts = {"posted_age": "3 hours ago", "still_open": "yes"}
        payload = local_review.record_payload("https://www.linkedin.com/jobs/view/9/", facts, result,
                                              "presented", True, "", ["extra"], "qwen3:14b")
        self.assertEqual(payload["fit_score"], 75)
        self.assertTrue(payload["job_pool"]["notes"].startswith("MAYBE"))
        self.assertIn("extra", payload["job_pool"]["notes"])
        self.assertEqual(payload["job_pool"]["priority"], "Low")
        gated = local_review.record_payload("u", facts, None, "hard_gate", False, "why", [], "m")
        self.assertNotIn("job_pool", gated)
        self.assertNotIn("fit_score", gated)


class PromptTests(unittest.TestCase):
    def test_rubric_sections_found(self):
        rubric = local_llm.build_rubric("2026-11-13")
        for needle in ("Hard gates", "Score the WORK", "Feasibility", "Flags", "What the user actually brings",
                       "Variant Selection", "What to apply to"):
            self.assertIn(needle, rubric)

    def test_examples_prefer_similar_and_exclude_self(self):
        examples = {
            "kept": [{"id": "1", "title": "Research Assistant", "text": "KEPT RA"},
                     {"id": "2", "title": "Software Engineer", "text": "KEPT SWE"}],
            "rejected": [{"id": "3", "title": "Research Assistant II", "text": "REJ RA"}],
            "corrections": [{"id": "4", "title": "Research Assistant", "text": "USER RA"}],
        }
        picked = local_llm.pick_examples(examples, "Research Assistant", exclude_id="1", k=2)
        self.assertEqual(picked[0], "USER RA")
        self.assertNotIn("KEPT RA", picked)
        messages = local_llm.build_messages({"job_title": "Research Assistant", "company": "X",
                                             "text": "Analyze data"}, examples, "2026-11-13")
        self.assertIn("USER RA", messages[0]["content"])
        self.assertIn("Analyze data", messages[1]["content"])

    def test_ollama_call(self):
        reply = io.BytesIO(json.dumps({"message": {"content": json.dumps(model_answer())}}).encode())
        cfg = {"model": "m", "ollama_url": "http://localhost:11434", "think": False}
        with patch("urllib.request.urlopen", return_value=reply) as urlopen:
            result = local_llm.score_posting(cfg, {"job_title": "RA", "company": "X", "text": "t"},
                                             {"kept": [], "rejected": [], "corrections": []}, "2026-11-13")
        body = json.loads(urlopen.call_args[0][0].data)
        self.assertIs(body["think"], False)
        self.assertEqual(body["format"], local_llm.SCHEMA)
        self.assertEqual(result["fit_score"], 75)


class SearchTests(unittest.TestCase):
    def test_queries(self):
        queries = local_search.build_queries(1)
        self.assertEqual(len(queries), 16 * 6)   # 16 searches in 6 areas
        self.assertIn("geoId=000000003&distance=25", queries[16 * 4 - 1][2])   # Westbrook
        self.assertIn("geoId=000000004&distance=50", queries[16 * 5 - 1][2])   # Baytown
        self.assertIn("f_WT=1%2C3", queries[-1][2])                              # rest of US, run last
        self.assertIn("keywords=research+assistant", queries[0][2])
        self.assertTrue(all("f_TPR=r86400" in q[2] for q in queries))

    def test_window(self):
        friday = datetime.date(2026, 11, 13)
        self.assertEqual(local_search.search_window(False, "Friday", friday), 7)
        with patch.object(local_search, "days_since_last_run", return_value=3):
            self.assertEqual(local_search.search_window(False, "Friday", friday + datetime.timedelta(days=1)), 2)


class FileTests(unittest.TestCase):
    """screening.py correct and the daily report, against temporary CSVs."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "dashboard").mkdir()
        self.log = self.tmp / "dashboard" / "screened_log.csv"
        self.pool = self.tmp / "dashboard" / "job_pool.csv"
        today = screening.today()
        log_header = ["date", "job_url", "company", "job_title", "posted_age", "still_open", "outcome",
                      "fit_score", "score_responsibilities", "score_skills", "score_level", "score_domain",
                      "feasibility", "rejection_reason"]
        rows = [
            {"date": today, "job_url": "https://www.linkedin.com/jobs/view/1/", "company": "A",
             "job_title": "Research Assistant", "outcome": "presented", "fit_score": "80", "feasibility": "Feasible"},
            {"date": today, "job_url": "https://www.linkedin.com/jobs/view/2/", "company": "B",
             "job_title": "Data Intern", "outcome": "presented", "fit_score": "47", "feasibility": "Feasible"},
            {"date": today, "job_url": "https://www.linkedin.com/jobs/view/3/", "company": "C",
             "job_title": "Analyst", "outcome": "below_threshold", "fit_score": "41", "feasibility": "Stretch",
             "rejection_reason": "41/Stretch under the gate"},
        ]
        screening.write_csv(self.log, log_header, [{**{c: "" for c in log_header}, **r} for r in rows])
        pool_header = ["date_found", "company", "job_title", "job_url", "resume_variant", "notes",
                       "fit_score", "feasibility", "status"]
        screening.write_csv(self.pool, pool_header, [
            {"date_found": today, "company": "A", "job_title": "Research Assistant",
             "job_url": "https://www.linkedin.com/jobs/view/1/", "resume_variant": "ResearchAssistant",
             "notes": "Good.", "fit_score": "80", "feasibility": "Feasible", "status": "Pending"},
            {"date_found": today, "company": "B", "job_title": "Data Intern",
             "job_url": "https://www.linkedin.com/jobs/view/2/", "resume_variant": "PeopleAnalytics",
             "notes": "MAYBE (local model unsure, worth a look): ok", "fit_score": "47",
             "feasibility": "Feasible", "status": "Pending"},
        ])
        self.patches = [patch.object(screening, "SCREENED_LOG", self.log), patch.object(screening, "JOB_POOL", self.pool),
                        patch.object(screening, "REVIEWED", self.tmp / "dashboard" / "reviewed_jobs.csv"),
                        patch.object(screening, "CORRECTIONS", self.tmp / "dashboard" / "score_corrections.csv"),
                        patch.object(local_daily, "ROOT", self.tmp)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_correct_saves_and_replaces(self):
        args = SimpleNamespace(job_url="https://www.linkedin.com/jobs/view/3/", score=72, feasibility="", why="real survey work")
        with redirect_stdout(io.StringIO()):
            screening.cmd_correct(args)
            args.score = 70
            screening.cmd_correct(args)
        with open(screening.CORRECTIONS, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["job_title"], rows[0]["local_score"], rows[0]["user_score"]), ("Analyst", "41", "70"))

    def test_report(self):
        path = local_daily.write_report(["STOPPED: LinkedIn redirected to /checkpoint"])
        text = path.read_text(encoding="utf-8")
        self.assertIn("STOPPED", text)
        self.assertIn("## Worth applying (1)", text)
        self.assertIn("## Maybe, worth a look (1)", text)
        self.assertIn("41 Stretch | Analyst", text)


if __name__ == "__main__":
    unittest.main()


class ShadowV3Tests(unittest.TestCase):
    """The v3 judge runs beside the old one and only writes its own CSV."""

    ROW = {"job_url": "https://www.linkedin.com/jobs/view/123/", "job_title": "Research Intern", "company": "Acme"}
    PAGE = "Acme\nResearch Intern\nMetroville, CA · 1 day ago\nHybrid\nAbout the job\nRun studies with R."

    def fake_judge(self, profile, job, rules):
        return {"skills_score": 80, "interest_score": 80, "confidence": "high", "role_family": "Research",
                "mentions_participants": False, "reason": "good fit"}

    def run_shadow(self, judge, text=None, outcome="presented", maybe=True):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
        import tools as agent_tools  # agent/tools.py
        path = Path(tempfile.mkdtemp()) / "shadow.csv"
        with patch.object(agent_tools, "RUNS", Path(tempfile.mkdtemp())):   # keep test logs out of eval/
            entry = local_review.shadow_v3({"model": "m", "ollama_url": "u"}, self.ROW,
                                           {"text": text or self.PAGE}, outcome, maybe, {"fit_score": 70},
                                           path=path, judge=judge)
        return entry, path

    def test_old_decision_mapping(self):
        self.assertEqual([local_review.old_decision("presented", False), local_review.old_decision("presented", True),
                          local_review.old_decision("below_threshold", False)], ["yes", "maybe", "no"])

    def test_logs_both_answers(self):
        entry, path = self.run_shadow(self.fake_judge)
        self.assertEqual((entry["old_decision"], entry["v3_decision"]), ("maybe", "yes"))
        rows = list(csv.DictReader(open(path, encoding="utf-8")))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["YOUR_fit"], "")

    def test_v3_rules_apply(self):
        entry, _ = self.run_shadow(self.fake_judge, text=self.PAGE + " We are unable to sponsor visas.")
        self.assertEqual(entry["v3_decision"], "no")

    def test_elsewhere_gets_a_rating_without_location(self):
        page = "Acme\nResearch Intern\nBoston, MA · 1 day ago\nOn-site\nAbout the job\nRun studies with R."
        entry, _ = self.run_shadow(self.fake_judge, text=page)
        self.assertEqual(entry["v3_decision"], "no")                 # still rejected for location
        self.assertEqual(entry["elsewhere_decision"], "yes")         # but rated for the Elsewhere list
        self.assertIn("Boston, MA", entry["location"])

    def test_san_jose_is_allowed(self):
        page = "Acme\nResearch Intern\nBaytown, CA · 1 day ago\nHybrid\nAbout the job\nRun studies with R."
        entry, _ = self.run_shadow(self.fake_judge, text=page)
        self.assertEqual((entry["v3_decision"], entry["elsewhere_decision"]), ("yes", ""))

    def test_failure_never_breaks_the_run(self):
        def broken(profile, job, rules):
            raise ConnectionError("Ollama down")
        entry, path = self.run_shadow(broken)
        self.assertIsNone(entry)
        self.assertFalse(path.exists())


class OllamaTimeoutTests(unittest.TestCase):
    """A stuck Ollama answer skips that one job; two in a row (sleep or hung Ollama) stop cleanly."""

    def run_review(self, answers, n_rows):
        rows = [{"job_url": f"https://www.linkedin.com/jobs/view/{i}/", "job_title": f"Analyst {i}",
                 "company": "Acme", "posted_age": "1 hour ago"} for i in range(n_rows)]
        facts = {"text": "Acme\nAnalyst\nAbout the job\nAnalyze data.", "still_open": "yes", "posted_age": "1 hour ago"}

        class FakeBrowser:
            def __init__(self, cfg): pass
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def pause(self): pass

        cfg = {"daily_cap": 5, "weekly_day": "Friday", "examples_per_posting": 6, "model": "m",
               "ollama_url": "http://x", "shadow_v3": False, "judge": "old"}
        left = iter([[r] for r in rows] + [[]])
        with patch.object(local_review, "Browser", FakeBrowser), \
                patch.object(local_review, "queued_rows", lambda skip: next(left)), \
                patch.object(local_review, "cached_posting", lambda b, u: (facts, False)), \
                patch.object(local_review.local_llm, "load_examples", lambda: []), \
                patch.object(local_review.local_llm, "score_posting", side_effect=answers) as score, \
                patch.object(local_review, "decide", lambda result, gate: ("below_threshold", False, "low", [])), \
                patch.object(local_review, "append_jsonl", lambda *a: None), \
                patch.object(local_review.screening, "record", lambda *a, **k: None, create=True), \
                redirect_stdout(io.StringIO()) as out:
            try:
                code = local_review.review_queue(cfg)
            except Exception as error:   # recording details aren't under test here
                code = repr(error)
        return code, out.getvalue(), score.call_count

    def test_two_timeouts_in_a_row_stop_cleanly(self):
        code, out, calls = self.run_review([TimeoutError("timed out")] * 2, n_rows=3)
        self.assertEqual(code, 3)
        self.assertIn("STOPPED", out)
        self.assertEqual(calls, 2)

    def test_one_timeout_skips_that_job_only(self):
        code, out, calls = self.run_review([TimeoutError("timed out"), TimeoutError("timed out")], n_rows=1)
        self.assertNotIn("STOPPED", out)
        self.assertIn("skipped (Ollama took too long): Analyst 0", out)
        self.assertEqual(calls, 1)

    def test_answer_length_is_capped(self):
        self.assertIn("num_predict", inspect.getsource(local_review.local_llm.call_ollama))


class CompareRatingsTests(unittest.TestCase):
    """Compare mode: Claude's ratings go to their own file and line up with the old judge and v3."""

    def setUp(self):
        import compare_ratings
        self.cr = compare_ratings
        self.dash = Path(tempfile.mkdtemp())
        (self.dash / "jd_cache").mkdir()
        self.date = "2026-11-30"
        shadow = self.dash / f"shadow_v3_{self.date}.csv"
        with open(shadow, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=local_review.SHADOW_COLS)
            w.writeheader()
            for jid, old, v3 in (("1", "yes", "yes"), ("2", "no", "maybe"), ("3", "maybe", "no")):
                w.writerow({"date": self.date, "job_url": f"https://www.linkedin.com/jobs/view/{jid}/",
                            "job_title": f"Job {jid}", "company": "Acme", "old_decision": old,
                            "v3_decision": v3, "v3_reason": "r"})
        for jid in ("1", "2"):   # job 3 has no saved text
            (self.dash / "jd_cache" / f"{jid}.json").write_text('{"text": "x"}', encoding="utf-8")

    def url(self, jid):
        return f"https://www.linkedin.com/jobs/view/{jid}/"

    def test_jobs_lists_only_saved_and_unrated(self):
        batch, left, missing = self.cr.next_jobs(self.date, 10, self.dash)
        self.assertEqual(([r["job_url"] for r in batch], missing), ([self.url("1"), self.url("2")], 1))
        self.cr.record(self.date, {"job_url": self.url("1"), "outcome": "presented", "fit_score": 80}, self.dash)
        batch, _, _ = self.cr.next_jobs(self.date, 10, self.dash)
        self.assertEqual([r["job_url"] for r in batch], [self.url("2")])

    def test_rerecord_replaces(self):
        self.cr.record(self.date, {"job_url": self.url("1"), "outcome": "presented"}, self.dash)
        self.cr.record(self.date, {"job_url": self.url("1"), "outcome": "below_threshold"}, self.dash)
        rows = self.cr.read_rows(self.dash / f"claude_compare_{self.date}.csv")
        self.assertEqual([r["outcome"] for r in rows], ["below_threshold"])
        self.assertEqual(rows[0]["job_title"], "Job 1")   # filled in from the shadow file

    def test_report_lines_up_and_keeps_labels(self):
        self.cr.record(self.date, {"job_url": self.url("1"), "outcome": "presented"}, self.dash)
        self.cr.record(self.date, {"job_url": self.url("2"), "outcome": "hard_gate", "reason": "Summer 2027"}, self.dash)
        rows, out = self.cr.build_report(self.date, self.dash)
        by = {r["job_url"]: r for r in rows}
        self.assertEqual((by[self.url("1")]["claude"], by[self.url("1")]["all_agree"]), ("yes", "yes"))
        self.assertEqual((by[self.url("2")]["claude"], by[self.url("2")]["all_agree"]), ("no", ""))
        self.assertEqual(by[self.url("3")]["claude"], "not rated yet")
        self.assertEqual(rows[0]["job_url"], self.url("2"))     # disagreements first
        # A label typed into the compare file survives the next report.
        data = self.cr.read_rows(out)
        data[0]["YOUR_fit"] = "maybe"
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=self.cr.COMPARE_COLS)
            w.writeheader()
            w.writerows(data)
        rows, _ = self.cr.build_report(self.date, self.dash)
        self.assertEqual({r["job_url"]: r["YOUR_fit"] for r in rows}[self.url("2")], "maybe")

    def test_screening_files_untouched(self):
        self.cr.record(self.date, {"job_url": self.url("1"), "outcome": "presented"}, self.dash)
        self.cr.build_report(self.date, self.dash)
        self.assertEqual(sorted(p.name for p in self.dash.glob("*.csv")),
                         sorted([f"shadow_v3_{self.date}.csv", f"claude_compare_{self.date}.csv",
                                 f"compare_{self.date}.csv"]))


class LocationRuleNov30Tests(unittest.TestCase):
    """Baytown is allowed; on-site/hybrid elsewhere is listed with its city, not rejected."""

    def test_elsewhere_location(self):
        self.assertEqual(local_review.elsewhere_location("Baytown, CA", "On-site"), "")
        self.assertEqual(local_review.elsewhere_location("Metroville, CA", "Hybrid"), "")
        self.assertEqual(local_review.elsewhere_location("United States", "Remote"), "")
        self.assertEqual(local_review.elsewhere_location("Bridgetown, CA", "On-site"), "")
        self.assertEqual(local_review.elsewhere_location("Harborview, CA", "Hybrid"), "")
        self.assertEqual(local_review.elsewhere_location("Boston, MA", "On-site"), "Boston, MA")
        self.assertEqual(local_review.elsewhere_location("Fremont, NE", "Hybrid"), "Fremont, NE")

    def test_old_judge_is_told_the_new_rule(self):
        with patch.object(local_llm, "section", lambda *a, **k: ""):
            rubric = local_llm.build_rubric("2026-11-30")
        self.assertIn("Baytown", rubric)
        self.assertIn("NOT Blocked", rubric)

    def test_elsewhere_note_in_job_pool(self):
        result = {"fit_score": 80, "feasibility": "Stretch", "flags": [], "why_matched": "Good match.",
                  "confidence": "high", "role_family": "Research", "level": "Entry", "location": "Austin, TX",
                  "remote_policy": "On-site", "resume_variant": "General",
                  **{k: 1 for k in local_llm.SUBSCORES}}
        payload = local_review.record_payload("u", {"posted_age": "1 day ago", "still_open": "yes"},
                                              result, "presented", False, "", [], "m")
        self.assertTrue(payload["job_pool"]["notes"].startswith("ELSEWHERE: Austin, TX."))


class V3JudgeTests(unittest.TestCase):
    """Since 2026-12-02 v3 is the desktop's only judge: its answer decides what gets recorded."""

    def v3(self, decision="yes", skills=80, interest=75, violations=(), flags=(), confidence="high"):
        return {"decision": decision, "skills_score": skills, "interest_score": interest,
                "confidence": confidence, "role_family": "Research Assistant",
                "hard_rule_violations": list(violations), "flags": list(flags),
                "projects": ["Project A", "Project B"], "reason": "runs studies in R"}

    FACTS = {"posted_age": "3 hours ago", "still_open": "yes"}
    URL = "https://www.linkedin.com/jobs/view/9/"

    def test_yes_goes_to_job_pool(self):
        v3 = self.v3()
        outcome, maybe, reason = local_review.decide_v3(v3, "")
        self.assertEqual((outcome, maybe), ("presented", False))
        payload = local_review.v3_payload(self.URL, self.FACTS, v3, "Metroville, CA", "Hybrid", "",
                                          outcome, maybe, reason, "qwen3:14b")
        self.assertEqual((payload["fit_score"], payload["feasibility"]), (80, "Feasible"))
        self.assertEqual(payload["job_pool"]["resume_variant"], "ResearchAssistant")
        self.assertIn("skills 80, interest 75", payload["job_pool"]["notes"])

    def test_maybe_is_kept_and_marked(self):
        outcome, maybe, _ = local_review.decide_v3(self.v3("maybe", 55, 50), "")
        self.assertEqual((outcome, maybe), ("presented", True))

    def test_no_is_below_threshold(self):
        outcome, maybe, reason = local_review.decide_v3(self.v3("no", 30, 40), "")
        self.assertEqual(outcome, "below_threshold")
        self.assertIn("skills 30", reason)

    def test_hard_rule_is_a_gate(self):
        v3 = self.v3("no", violations=["visa: posting says it will not sponsor"])
        outcome, _, reason = local_review.decide_v3(v3, "")
        self.assertEqual(outcome, "hard_gate")
        payload = local_review.v3_payload(self.URL, self.FACTS, v3, "", "", "", outcome, False, reason, "m")
        self.assertNotIn("job_pool", payload)
        self.assertNotIn("fit_score", payload)

    def test_elsewhere_is_listed_as_stretch(self):
        v3 = self.v3("no", violations=["location: on-site in Boston, MA"])
        outcome, maybe, reason = local_review.decide_v3(v3, "yes")
        self.assertEqual(outcome, "presented")
        payload = local_review.v3_payload(self.URL, self.FACTS, v3, "Boston, MA", "On-site", "yes",
                                          outcome, maybe, reason, "m")
        self.assertEqual(payload["feasibility"], "Stretch")
        self.assertTrue(payload["job_pool"]["notes"].startswith("ELSEWHERE: Boston, MA."))

    def test_resume_variants(self):
        self.assertEqual([local_review.resume_variant_for(f) for f in ("UX Research", "People Analytics",
                                                                         "Clinical Research", "Data Analyst")],
                         ["UXResearch", "PeopleAnalytics", "ResearchAssistant", "General"])

    def test_review_loop_uses_v3_and_logs_it(self):
        """v3 decides, the old judge is never called, and the v3 log row has no old answer."""
        row = {"job_url": self.URL, "job_title": "Research Assistant", "company": "Acme", "posted_age": "3 hours ago"}
        facts = {"text": "Acme\nResearch Assistant\nMetroville, CA · 3 hours ago\nHybrid\nAbout the job\nRun studies.",
                 "still_open": "yes", "posted_age": "3 hours ago"}

        class FakeBrowser:
            def __init__(self, cfg): pass
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def pause(self): pass

        recorded, logged = [], []
        left = iter([[row], []])
        cfg = {"daily_cap": 5, "weekly_day": "Friday", "examples_per_posting": 6, "model": "m",
               "ollama_url": "http://x", "judge": "v3"}
        with patch.object(local_review, "Browser", FakeBrowser), \
                patch.object(local_review, "queued_rows", lambda skip: next(left)), \
                patch.object(local_review, "cached_posting", lambda b, u: (facts, False)), \
                patch.object(local_review, "ask_v3", lambda c, r, f: (self.v3(), "Metroville, CA", "Hybrid", "")), \
                patch.object(local_review, "log_v3", lambda *a, **k: logged.append(a)), \
                patch.object(local_review, "append_jsonl", lambda *a: None), \
                patch.object(local_review, "record", recorded.append), \
                patch.object(local_review.local_llm, "score_posting", side_effect=AssertionError("old judge called")), \
                redirect_stdout(io.StringIO()) as out:
            code = local_review.review_queue(cfg)
        self.assertEqual(code, 0)
        self.assertEqual(recorded[0]["outcome"], "presented")
        self.assertEqual(len(logged), 1)
        self.assertIn("presented | 80/75 | Research Assistant", out.getvalue())

    def test_february_start_reaches_v3(self):
        """The old January cutoff must not stop a February 2027 start before v3 sees it."""
        row = {"job_url": self.URL, "job_title": "Research Assistant", "company": "Acme", "posted_age": "3 hours ago"}
        facts = {"text": "About the job\nThe position will start in February 2027.",
                 "still_open": "yes", "posted_age": "3 hours ago"}

        class FakeBrowser:
            def __init__(self, cfg): pass
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def pause(self): pass

        asked = []
        left = iter([[row], []])
        cfg = {"daily_cap": 5, "weekly_day": "Friday", "examples_per_posting": 6, "model": "m",
               "ollama_url": "http://x", "judge": "v3"}
        with patch.object(local_review, "Browser", FakeBrowser), \
                patch.object(local_review, "queued_rows", lambda skip: next(left)), \
                patch.object(local_review, "cached_posting", lambda b, u: (facts, False)), \
                patch.object(local_review, "ask_v3", lambda c, r, f: asked.append(1) or (self.v3(), "Metroville", "Hybrid", "")), \
                patch.object(local_review, "log_v3", lambda *a, **k: None), \
                patch.object(local_review, "append_jsonl", lambda *a: None), \
                patch.object(local_review, "record", lambda p: None), \
                redirect_stdout(io.StringIO()):
            local_review.review_queue(cfg)
        self.assertEqual(asked, [1])


if __name__ == "__main__":
    unittest.main()
