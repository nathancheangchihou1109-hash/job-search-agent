"""Identity regression tests; all command fixtures live outside the dashboard."""
import importlib.util
import unittest
import csv
import io
import json
import tempfile
from contextlib import redirect_stdout, redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import ExitStack
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("screening", Path(__file__).resolve().parents[1] / "tools/screening.py")
assert SPEC is not None and SPEC.loader is not None
screening = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(screening)


class IdentityTests(unittest.TestCase):
    def test_external_identity_distinct_stable_and_preserves_components(self):
        a = "https://careers.example.org/job?id=1#position-a"
        b = "https://careers.example.org/job?id=2#position-a"
        identity = screening.job_id(a)
        self.assertIsInstance(identity, str)
        self.assertNotEqual(identity, screening.job_id(b))
        self.assertEqual(identity, screening.job_id(a))
        self.assertNotEqual(identity, screening.job_id(a.replace("#position-a", "#position-b")))
        self.assertEqual(screening.canonical_url(a), a)
    def test_invalid_inputs_are_rejected(self):
        for url in (None, 123, "", " ", "not a URL", "/relative/path", "ftp://example.org/job", "https:///job", "https://bad..host/job", "https://example.org:bad/job", "https://user:pass@example.org/job", "https://example.org/job\n", "https://example.org/%ZZ", "https://www.linkedin.com/jobs/view/not-a-number/"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    screening.job_id(url)

    def test_linkedin_compatibility_and_external_lookalikes(self):
        for url in ("https://www.linkedin.com/jobs/view/12345/", "https://www.linkedin.com/jobs/view/research-assistant-12345?trackingId=x", "https://www.linkedin.com/jobs/search/?currentJobId=12345"):
            self.assertEqual(screening.job_id(url), "12345")
            self.assertEqual(screening.canonical_url(url), "https://www.linkedin.com/jobs/view/12345/")
        for url in ("https://example.org/jobs/view/12345/", "https://linkedin.com.evil.example/job?currentJobId=12345", "https://example.org/job?currentJobId=12345"):
            self.assertNotEqual(screening.job_id(url), "12345")
            self.assertEqual(screening.canonical_url(url), url)


class CommandTests(unittest.TestCase):
    A = "https://careers.example.org/job?id=A#details"
    B = "https://careers.example.org/job?id=B#details"
    LI = "https://www.linkedin.com/jobs/view/12345/"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        replacements = {"DASHBOARD": root}
        for attr, name in (("SCREENED_LOG", "screened_log.csv"), ("JOB_POOL", "job_pool.csv"), ("APPLICATION_LOG", "application_log.csv"), ("REVIEWED", "reviewed_jobs.csv")):
            replacements[attr] = root / name
            # Copy only real schemas, never records; command tests cannot reach live files.
            with getattr(screening, attr).open(newline="") as f:
                header = next(csv.reader(f))
            screening.write_csv(root / name, header, [])
        stack = ExitStack()
        self.addCleanup(stack.close)
        for attr, value in replacements.items():
            stack.enter_context(patch.object(screening, attr, value))

    def seed(self, path, rows):
        header, _ = screening.read_csv(path)
        screening.write_csv(path, header, [{c: r.get(c, "") for c in header} for r in rows])

    def invoke(self, command, payload=None, **args):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(out), redirect_stderr(err):
            command(SimpleNamespace(**args))
        self.last_stderr = err.getvalue()
        return out.getvalue()

    def cards(self, *urls):
        return [{"job_url": url, "company": "Example", "job_title": "Research Assistant", "posted_age": "1 hour ago"} for url in urls]

    def add(self, cards):
        return self.invoke(screening.cmd_add_cards, cards, query="fixture", location="Remote US", filters="", results="", max_age_days=1)

    def test_duplicates_keep_distinct_external_and_existing_linkedin(self):
        self.seed(screening.JOB_POOL, [{"job_url": self.LI}, {"job_url": self.B}])
        self.add(self.cards(self.A, self.B, self.A, self.LI))
        _, rows = screening.read_csv(screening.SCREENED_LOG)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["outcome"] for r in rows], [screening.QUEUED, "duplicate", "duplicate"])
        self.assertEqual([r["job_url"] for r in rows], [self.A, self.B, self.LI])

    def test_record_updates_only_target_and_preserves_external_pool_url(self):
        self.add(self.cards(self.A, self.B, self.LI))
        _, before = screening.read_csv(screening.SCREENED_LOG)
        self.invoke(screening.cmd_record, {"job_url": self.B, "outcome": "presented", "fit_score": "60", "job_pool": {"source": "Employer", "location": "Remote US"}})
        _, after = screening.read_csv(screening.SCREENED_LOG)
        self.assertEqual(before[0], after[0])
        self.assertEqual(before[2], after[2])
        self.assertEqual(after[1]["outcome"], "presented")
        _, pool = screening.read_csv(screening.JOB_POOL)
        self.assertEqual(pool[0]["job_url"], self.B)
        self.assertEqual(pool[0]["source"], "Employer")
        self.invoke(screening.cmd_record, {"job_url": self.B, "job_pool": {"source": "Employer"}})
        self.assertEqual(len(screening.read_csv(screening.JOB_POOL)[1]), 1)

    def test_status_updates_only_target_and_apply_queue_excludes_only_submitted(self):
        self.seed(screening.JOB_POOL, [{"job_url": u, "status": "Pending", "company": "Example", "job_title": "RA"} for u in (self.A, self.B, self.LI)])
        self.seed(screening.APPLICATION_LOG, [{"job_url": self.A, "status": "Submitted", "notes": "preserve"}, {"job_url": self.B, "status": "Needs user"}])
        _, before_pool = screening.read_csv(screening.JOB_POOL)
        _, before_log = screening.read_csv(screening.APPLICATION_LOG)
        args = dict(job_url=self.B, status="Skipped", blocker="fixture", platform="", resume_used="", answers_used="", notes="test only", submission_evidence="")
        self.invoke(screening.cmd_app_status, **args)
        _, pool = screening.read_csv(screening.JOB_POOL)
        _, log = screening.read_csv(screening.APPLICATION_LOG)
        self.assertEqual(pool[0], before_pool[0])
        self.assertEqual(pool[2], before_pool[2])
        self.assertEqual(log[0], before_log[0])
        self.assertEqual(log[1]["status"], "Skipped")
        out = self.invoke(screening.cmd_apply_queue, batch=10)
        self.assertNotIn(self.A, out)
        self.assertIn(self.LI, out)
        self.assertNotIn(self.B, out)

    def test_reviewed_external_memory_does_not_collide(self):
        row = dict(job_url=self.A, date="2026-01-01", outcome="blocked", rejection_reason="evidence unverified", job_title="RA", company="Example")
        screening.remember_reviewed([row])
        self.add(self.cards(self.A, self.B))
        _, rows = screening.read_csv(screening.SCREENED_LOG)
        self.assertEqual([r["outcome"] for r in rows], ["duplicate", screening.QUEUED])

    def test_invalid_application_log_identity_does_not_partially_update_pool(self):
        self.seed(screening.JOB_POOL, [{"job_url": self.A, "status": "Pending"}])
        self.seed(screening.APPLICATION_LOG, [{"job_url": "", "status": "Needs user"}])
        before = screening.JOB_POOL.read_bytes()
        with self.assertRaises(ValueError):
            self.invoke(screening.cmd_app_status, job_url=self.A, status="Skipped", blocker="", platform="", resume_used="", answers_used="", notes="", submission_evidence="")
        self.assertEqual(screening.JOB_POOL.read_bytes(), before)

    def test_linkedin_record_pool_and_status_roundtrip(self):
        self.add(self.cards(self.A, self.LI))
        self.invoke(screening.cmd_record, {"job_url": self.LI, "outcome": "presented", "job_pool": {"company": "Example", "job_title": "RA"}})
        _, pool = screening.read_csv(screening.JOB_POOL)
        self.assertEqual(pool[0]["job_url"], self.LI)
        self.assertEqual(pool[0]["source"], "LinkedIn")
        self.invoke(screening.cmd_app_status, job_url=self.LI, status="Needs user", blocker="fixture", platform="", resume_used="", answers_used="", notes="", submission_evidence="")
        _, log = screening.read_csv(screening.APPLICATION_LOG)
        self.assertEqual(log[0]["job_url"], self.LI)
        self.assertEqual(log[0]["status"], "Needs user")

    def test_missing_target_does_not_touch_other_external_records(self):
        self.add(self.cards(self.A))
        before = screening.SCREENED_LOG.read_bytes()
        with self.assertRaises(SystemExit):
            self.invoke(screening.cmd_record, {"job_url": self.B, "outcome": "blocked"})
        self.assertEqual(screening.SCREENED_LOG.read_bytes(), before)
        self.seed(screening.JOB_POOL, [{"job_url": self.A, "status": "Pending"}])
        before = screening.JOB_POOL.read_bytes()
        with self.assertRaises(SystemExit):
            self.invoke(screening.cmd_app_status, job_url=self.B, status="Skipped", blocker="", platform="", resume_used="", answers_used="", notes="", submission_evidence="")
        self.assertEqual(screening.JOB_POOL.read_bytes(), before)

    def test_legacy_skipped_blank_pool_rows_preserved_without_identity(self):
        self.seed(screening.JOB_POOL, [{"job_url": "", "status": "Skipped", "company": "Legacy"}, {"job_url": self.LI, "status": "Pending"}])
        before = screening.JOB_POOL.read_bytes()
        self.add(self.cards(self.A))
        self.assertIn("excluded from matching", self.last_stderr)
        self.assertEqual(screening.read_csv(screening.SCREENED_LOG)[1][0]["outcome"], screening.QUEUED)
        self.assertEqual(screening.JOB_POOL.read_bytes(), before)
        self.invoke(screening.cmd_record, {"job_url": self.A, "outcome": "presented", "job_pool": {"source": "Employer"}})
        _, pool = screening.read_csv(screening.JOB_POOL)
        self.assertEqual(pool[0]["company"], "Legacy")
        self.invoke(screening.cmd_app_status, job_url=self.A, status="Needs user", blocker="", platform="", resume_used="", answers_used="", notes="", submission_evidence="")
        self.assertEqual(screening.read_csv(screening.JOB_POOL)[1][0], pool[0])
        self.invoke(screening.cmd_apply_queue, batch=10)

    def test_invalid_card_batch_does_not_write_partial_results(self):
        before = screening.SCREENED_LOG.read_bytes()
        with self.assertRaises(ValueError):
            self.add(self.cards(self.A, "not-a-url"))
        self.assertEqual(screening.SCREENED_LOG.read_bytes(), before)
        self.assertEqual(list(screening.DASHBOARD.glob("run_stats*")), [])


if __name__ == "__main__":
    unittest.main()
