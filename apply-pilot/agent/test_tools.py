"""Run:  .venv/bin/python -m unittest agent/test_tools.py   (from apply-pilot/)"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tempfile  # noqa: E402
import tools  # noqa: E402

tools.RUNS = Path(tempfile.mkdtemp())   # tests must never write into eval/agent_runs
from rules import check_hard_rules, location_check  # noqa: E402


class Location(unittest.TestCase):
    def test_remote_ok(self):
        self.assertEqual(location_check("United States", "Remote")[0], "ok")

    def test_la_hybrid_ok(self):
        self.assertEqual(location_check("Metroville, CA", "Hybrid")[0], "ok")

    def test_far_onsite_violation(self):
        self.assertEqual(location_check("Seattle, WA", "Onsite")[0], "violation")

    def test_bay_area_ok_since_nov_30(self):
        self.assertEqual(location_check("Bridgetown, CA", "Onsite")[0], "ok")
        self.assertEqual(location_check("Harborview, MI", "Onsite")[0], "violation")

    def test_see_posting_unknown(self):
        self.assertEqual(location_check("See posting", "See posting")[0], "unknown")


class Rules(unittest.TestCase):
    def job(self, **kw):
        base = {"title": "Research Intern", "location": "United States", "remote_policy": "Remote", "text": ""}
        return {**base, **kw}

    def test_sponsorship_refusal(self):
        r = check_hard_rules(self.job(text="We are unable to sponsor employment visas."))
        self.assertFalse(r["passed"])

    def test_sponsorship_other_wordings(self):
        for text in ("should not require, now or in the future, sponsorship for employment visa status",
                     "Relocation: No relocation  VISA Sponsorship  No  Travel Requirements",
                     "we are unable to provide support or provide sponsorship for immigration benefits"):
            self.assertFalse(check_hard_rules(self.job(text=text))["passed"], text)

    def test_sponsorship_offered_is_fine(self):
        for text in ("Visa sponsorship is available for this role.", "We do sponsor H-1B visas. No travel required."):
            self.assertTrue(check_hard_rules(self.job(text=text))["passed"], text)

    def test_sponsorship_silent_is_fine(self):
        self.assertTrue(check_hard_rules(self.job(text="Great team, flexible hours."))["passed"])

    def test_senior_title(self):
        self.assertFalse(check_hard_rules(self.job(title="Senior Associate"))["passed"])

    def test_staff_research_associate_is_entry_level(self):
        self.assertTrue(check_hard_rules(self.job(title="Staff Research Associate 1, Jules Stein Eye Institute"))["passed"])
        self.assertFalse(check_hard_rules(self.job(title="Staff Data Scientist"))["passed"])

    def test_manager_intern_is_ok(self):
        self.assertTrue(check_hard_rules(self.job(title="Product Manager Intern"))["passed"])

    def test_summer_2027_is_a_flag_not_a_no(self):
        r = check_hard_rules(self.job(text="Internship runs Summer 2027."))
        self.assertTrue(r["passed"])
        self.assertTrue(any(f.startswith("start:") for f in r["flags"]))

    def test_january_start_with_later_end_is_ok(self):
        r = check_hard_rules(self.job(text="Anticipated start date of January 4, 2027, and end date of March 2027."))
        self.assertTrue(r["passed"])

    def test_late_start_is_a_flag_not_a_no(self):
        r = check_hard_rules(self.job(text="Internship runs Fall 2027."))
        self.assertTrue(r["passed"])
        self.assertTrue(any(f.startswith("start:") for f in r["flags"]))

    def test_citizenship_and_clearance_are_a_no(self):
        for text in ("US citizenship is required.", "Must be a U.S. citizen.", "Active Secret clearance required.",
                     "Ability to obtain a security clearance.",
                     "Active TS/SCI with Polygraph", "Ability to obtain a DoE Q clearance."):
            self.assertFalse(check_hard_rules(self.job(text=text))["passed"], text)
        for text in ("Security clearance preferred.", "No security clearance required.",
                     "We hire without regard to citizenship status."):
            self.assertTrue(check_hard_rules(self.job(text=text))["passed"], text)

    def test_current_student_flag(self):
        r = check_hard_rules(self.job(text="Must be currently enrolled in a degree program."))
        self.assertTrue(any(f.startswith("enrollment:") for f in r["flags"]))

    def test_soft_flag_lowers_yes_to_maybe(self):
        self.assertEqual(tools.score_fit(90, 90, True, "high", ["enrollment: x"])["decision"], "maybe")


class Decision(unittest.TestCase):
    def test_yes(self):
        self.assertEqual(tools.score_fit(80, 75, True)["decision"], "yes")

    def test_hard_rule_overrides(self):
        self.assertEqual(tools.score_fit(95, 95, False)["decision"], "no")

    def test_unsure_becomes_maybe(self):
        self.assertEqual(tools.score_fit(55, 20, True, "low")["decision"], "maybe")


class Resume(unittest.TestCase):
    def test_default_four(self):
        self.assertEqual(len(tools.pick_resume("Data Analyst")["projects"]), 4)

    def test_ux_swaps_in_ux_project(self):
        self.assertIn("UX research", tools.pick_resume("UX Research")["projects"])


class FakeBlock:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeClient:
    """Pretends to be Claude: asks for get_profile, then log_decision, then stops."""
    def __init__(self):
        self.calls = 0
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        if self.calls == 1:
            return FakeBlock(stop_reason="tool_use", content=[
                FakeBlock(type="tool_use", id="t1", name="get_profile", input={})])
        if self.calls == 2:
            return FakeBlock(stop_reason="tool_use", content=[
                FakeBlock(type="tool_use", id="t2", name="score_fit",
                          input={"skills_score": 80, "interest_score": 80, "hard_rules_passed": True})])
        return FakeBlock(stop_reason="end_turn", content=[FakeBlock(type="text", text="done")])


class Loop(unittest.TestCase):
    def test_loop_runs_tools_and_stops(self):
        import run_agent
        client = FakeClient()
        job = {"job_id": "1", "title": "t", "company": "c", "location": "l", "remote_policy": "r", "text": "x"}
        run_agent.run_job(client, job)
        self.assertEqual(client.calls, 3)


class OllamaLoop(unittest.TestCase):
    def test_ollama_loop_runs_tools(self):
        import run_agent
        script = iter([
            {"role": "assistant", "tool_calls": [{"function": {"name": "get_profile", "arguments": {}}}]},
            {"role": "assistant", "tool_calls": [{"function": {"name": "log_decision", "arguments": {
                "job_id": "1", "decision": "yes", "skills_score": 80, "interest_score": 80, "reason": "r"}}}]},
            {"role": "assistant", "content": "done"}])
        job = {"job_id": "1", "title": "t", "company": "c", "location": "l", "remote_policy": "r", "text": "x"}
        result = run_agent.run_job_ollama(job, chat=lambda messages, model: next(script))
        self.assertEqual(result["decision"], "yes")


class Nudge(unittest.TestCase):
    def test_silent_model_gets_nudged(self):
        import run_agent
        script = iter([
            {"role": "assistant", "content": ""},      # goes quiet
            {"role": "assistant", "tool_calls": [{"function": {"name": "log_decision", "arguments": {
                "job_id": "1", "decision": "no", "skills_score": 10, "interest_score": 10, "reason": "r"}}}]},
            {"role": "assistant", "content": "done"}])
        job = {"job_id": "1", "title": "t", "company": "c", "location": "l", "remote_policy": "r", "text": "x"}
        result = run_agent.run_job_ollama(job, chat=lambda m, model: next(script))
        self.assertEqual(result["decision"], "no")


class Structured(unittest.TestCase):
    def test_structured_run_uses_python_rules(self):
        import run_agent
        fake = lambda profile, job, rules: {"skills_score": 90, "interest_score": 90, "confidence": "high",
                                            "role_family": "UX Research", "mentions_participants": False, "reason": "good"}
        job = {"job_id": "1", "title": "Research Intern", "company": "c", "location": "United States",
               "remote_policy": "Remote", "text": "Internship runs Summer 2027."}
        result = run_agent.run_job_structured(job, judge=fake)
        self.assertEqual(result["skills_score"], 85)   # late start costs 5 points, not the job
        self.assertEqual(result["decision"], "yes")
        self.assertTrue(result["flags"])


class Guardrails(unittest.TestCase):
    def test_failed_rule_forces_no(self):
        import run_agent
        out = run_agent.enforce_guardrails({"decision": "yes"}, {"rules_passed": False, "score_decision": "yes"})
        self.assertEqual(out["decision"], "no")

    def test_score_fit_decides(self):
        import run_agent
        out = run_agent.enforce_guardrails({"decision": "yes"}, {"rules_passed": True, "score_decision": "maybe"})
        self.assertEqual(out["decision"], "maybe")

    def test_loop_overrides_a_lying_model(self):
        import run_agent
        script = iter([
            {"role": "assistant", "tool_calls": [{"function": {"name": "check_hard_rules", "arguments": {}}}]},
            {"role": "assistant", "tool_calls": [{"function": {"name": "log_decision", "arguments": {
                "job_id": "1", "decision": "yes", "skills_score": 99, "interest_score": 99, "reason": "great"}}}]},
            {"role": "assistant", "content": "done"}])
        job = {"job_id": "1", "title": "Research Intern", "company": "c", "location": "United States",
               "remote_policy": "Remote", "text": "We are unable to sponsor employment visas."}
        result = run_agent.run_job_ollama(job, chat=lambda m, model: next(script))
        self.assertEqual(result["decision"], "no")


class PageLocation(unittest.TestCase):
    def test_header(self):
        import run_agent
        page = "Acme\n\nResearch Intern\n\nMetroville, CA · 2 days ago · 40 applicants\n\nHybrid\nApply\nAbout the job\nText"
        self.assertEqual(run_agent.page_location(page), ("Metroville, CA", "Hybrid"))

    def test_missing_workplace(self):
        import run_agent
        self.assertEqual(run_agent.page_location("Acme\nChicago, IL · 1 day ago\nAbout the job\nx"), ("Chicago, IL", ""))


class CleanPosting(unittest.TestCase):
    def test_keeps_only_the_description(self):
        import run_agent
        page = "Header junk\nAbout the job\nDo research.\nSet alert for similar jobs\nSidebar junk"
        self.assertEqual(run_agent.clean_posting(page), "Do research.")

    def test_no_marker_keeps_text(self):
        import run_agent
        self.assertEqual(run_agent.clean_posting("plain text"), "plain text")


if __name__ == "__main__":
    unittest.main()
