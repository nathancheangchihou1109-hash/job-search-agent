"""Offline CLI tests. Fixtures and queue writes use real temporary directories."""
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/search_workflow.py"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name)

    def cli(self, *args, ok=True) -> Any:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args, "--run-dir", str(self.run_dir)],
            text=True, capture_output=True, cwd=ROOT,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def test_plan_preserves_32_families_two_broad_variants_and_geography(self):
        output = self.cli("plan")
        plan = json.loads((self.run_dir / "search_plan.json").read_text())
        self.assertEqual(output["query_count"], 64)
        self.assertEqual(plan["max_age_hours"], 24)
        roles = ["research assistant", "research associate", "research analyst", "data analyst intern",
                 "data analyst entry level", "UX research", "people analytics", "program evaluation",
                 "survey research", "behavioral research", "AI analytics engineer", "AI data analyst",
                 "market research", "consumer insights", "product analyst", "research coordinator"]
        # Every role runs remote (R) and local (L) since 2026-11-30.
        expected = {f"{p}{i:02d}": role for p in ("R", "L") for i, role in enumerate(roles, 1)}
        self.assertEqual({f["family_id"] for f in plan["families"]}, set(expected))
        for family in plan["families"]:
            with self.subTest(family=family["family_id"]):
                queries = family["queries"]
                self.assertEqual(len(queries), 2)
                self.assertEqual({q["variant"] for q in queries}, {"public", "employer_ats"})
                self.assertEqual(len({q["query"] for q in queries}), 2)
                for query in queries:
                    text = query["query"]
                    self.assertEqual(query["limit"], 10)
                    self.assertIn(expected[family["family_id"]], text)
                    if family["family_id"].startswith("R"):
                        self.assertEqual(family["location"], "Remote US")
                        self.assertIn("remote United States", text)
                        self.assertNotIn("Northport", text)
                    else:
                        self.assertIn('"Metroville" OR Northport OR "Westbrook"', text)
                        self.assertNotIn("remote", text)
                    if any(term in text for term in ("UX research", "people analytics", "behavioral research", "survey research")):
                        self.assertNotIn("intern", text.lower())
                self.assertIn("site:boards.greenhouse.io", queries[1]["query"])
                self.assertIn("inurl:careers", queries[1]["query"])
        before = (self.run_dir / "search_plan.json").read_bytes()
        self.cli("plan")
        self.assertEqual((self.run_dir / "search_plan.json").read_bytes(), before)
        self.assertFalse((self.run_dir / "review_queue.json").exists())
    def write_input(self, records, name="candidates.json"):
        path = self.run_dir / name
        if path.suffix == ".jsonl":
            path.write_text("".join(json.dumps(r) + "\n" for r in records))
        else:
            path.write_text(json.dumps(records))
        return path

    def queue(self):
        return json.loads((self.run_dir / "review_queue.json").read_text())

    def test_import_preserves_exact_records_and_dedupes_only_exact_scoped_urls(self):
        url = "https://careers.example.org/job?id=A&src=raw#details"
        first = {"candidate_id": "original-01", "posting_url": url, "origin_url": "https://search.example.org/?q=research", "title": "Research Assistant", "company": "A", "notes": {"age": "unknown"}, "priority": 9}
        second = dict(first, candidate_id="original-02", family_ids=["R02"])
        other_url = dict(first, posting_url=url.replace("id=A", "id=B"))
        other_employer = dict(first, company="B")
        raw_linkedin = {"job_url": "https://www.linkedin.com/jobs/view/research-12345?trackingId=x", "job_id": "keep-me", "company": "C", "job_title": "Research Analyst"}
        records = [first, second, other_url, other_employer, raw_linkedin]
        result = self.cli("import", "--input", str(self.write_input(records)))
        self.assertEqual(result["added"], 4)
        queue = self.queue()
        self.assertEqual(len(queue["candidates"]), 4)
        merged = next(c for c in queue["candidates"] if len(c["records"]) == 2)
        self.assertEqual(merged["records"], [first, second])
        self.assertEqual(merged["identity"]["url"], url)
        self.assertEqual(merged["identity"]["confidence"], "specific_url")
        self.assertTrue(all(c["status"] == "pending" for c in queue["candidates"]))
        self.assertIn(raw_linkedin, [r for c in queue["candidates"] for r in c["records"]])
        before = (self.run_dir / "review_queue.json").read_bytes()
        repeat = self.cli("import", "--input", str(self.write_input(records, "repeat.jsonl")))
        self.assertEqual(repeat["added"], 0)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        # IDs derive from identity, not import order or Python's randomized hash.
        saved = [c["id"] for c in self.queue()["candidates"]]
        (self.run_dir / "review_queue.json").unlink()
        self.cli("import", "--input", str(self.write_input(list(reversed(records)))))
        self.assertEqual(set(saved), {c["id"] for c in self.queue()["candidates"]})
    def test_search_indexes_and_multi_role_buckets_never_merge_as_jobs(self):
        search = "https://www.indeed.com/q-research-assistant-l-remote-jobs.html?vjk=raw-id"
        indexes = [
            search, "https://careers.example.org/", "https://careers.example.org/jobs",
            "https://example.org/jobs/search?query=research", "https://example.org/jobs/category/research",
            "https://example.org/jobs/remote/research", "https://example.org/careers?department=research",
            "https://jobgether.com/remote-jobs/people-analytics", "https://example.org/unknown-page",
        ]
        records = [{"candidate_id": str(i), "origin_url": url, "company": "A", "title": "Research Assistant"} for i, url in enumerate(indexes)]
        records += [
            dict(records[0], candidate_id="distinct", title="Data Analyst"),
            {"posting_url": "https://example.org/job/123", "company": "A", "title": "Research Assistant / Data Analyst"},
            {"posting_url": "https://example.org/job/124", "roles": ["RA", "Analyst"]},
            {"posting_url": "https://example.org/job/125", "multi_role": True},
            {"posting_url": "not a URL", "job_id": "unverified-raw-id"},
            {"candidate_id": "no-url", "company": "A", "title": "RA"},
        ]
        result = self.cli("import", "--input", str(self.write_input(records)))
        self.assertEqual(result["added"], len(records))
        self.assertEqual(len(self.queue()["candidates"]), len(records))
        self.assertTrue(all(c["identity"]["confidence"] == "needs_identity" for c in self.queue()["candidates"]))
        self.assertEqual([c["records"][0] for c in self.queue()["candidates"]], records)
        self.cli("import", "--input", str(self.write_input(records, "again.jsonl")))
        self.assertEqual(len(self.queue()["candidates"]), len(records))
    def test_claim_next_ranks_bounded_batch_and_resume_keeps_active_claim(self):
        records: list[dict] = [{"job_url": f"https://employer.example.org/job/{i}", "company": "A", "title": "Operations"} for i in range(18)]
        records[14]["title"] = "Research Assistant"
        records[17]["priority"] = 100
        records.append({"origin_url": "https://example.org/jobs", "title": "Research Analyst", "company": "B"})
        self.cli("import", "--input", str(self.write_input(records)))
        before = self.cli("stats")
        self.assertEqual((before["pending"], before["claimed"], before["unresolved"]), (19, 0, 1))
        batch = self.cli("claim-next")
        self.assertEqual(len(batch["candidates"]), 12)
        self.assertEqual(batch["candidates"][0]["records"][0], records[17])
        self.assertEqual(batch["candidates"][1]["records"][0], records[14])
        self.assertEqual((batch["pending"], batch["claimed"], batch["unresolved"]), (7, 12, 1))
        self.assertTrue(all(c["status"] == "in_review" for c in batch["candidates"]))
        state = (self.run_dir / "review_queue.json").read_bytes()
        failed = self.cli("claim-next", "--batch", "1", ok=False)
        self.assertIn("active claim", failed.stderr.lower())
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), state)
        stats = self.cli("stats")
        self.assertEqual(stats["active_claim_id"], batch["claim_id"])
        self.assertEqual((stats["total"], stats["pending"], stats["claimed"], stats["completed"]), (19, 7, 12, 0))
        self.cli("import", "--input", str(self.write_input(records)))
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), state)
        for size in ("0", "-1", "13", "1.5", "abc"):
            with self.subTest(size=size):
                error = self.cli("claim-next", "--batch", size, ok=False)
                self.assertIn("batch", error.stderr)
                self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), state)
    def test_record_result_persists_explicit_evidence_and_drains_remaining_batches(self):
        records = [{"job_url": f"https://example.org/job/{i}", "company": "A", "title": "Research Assistant"} for i in range(15)]
        self.cli("import", "--input", str(self.write_input(records)))
        batch = self.cli("claim-next", "--batch", "12")
        ids = [c["id"] for c in batch["candidates"]]
        first = {"candidate_id": ids[0], "outcome": "blocked", "evidence": {"source_url": records[0]["job_url"], "error": "fixture timeout"}}
        result_file = self.write_input(first, "result.json")
        partial = self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(result_file))
        self.assertEqual((partial["recorded"], partial["pending"], partial["claimed"], partial["completed"]), (1, 3, 11, 1))
        self.assertEqual(partial["active_claim_id"], batch["claim_id"])
        saved = next(c for c in self.queue()["candidates"] if c["id"] == ids[0])
        self.assertEqual(saved["results"], [{"claim_id": batch["claim_id"], "result": first}])
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["records"], [records[0]])
        results = [{"candidate_id": candidate_id, "outcome": "scored" if i == 0 else "rejected", "evidence": ["fixture posting text reviewed"], "fit_score": 60 if i == 0 else None} for i, candidate_id in enumerate(ids[1:])]
        final = self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input(results, "results.jsonl")))
        self.assertEqual((final["completed"], final["claimed"], final["pending"]), (12, 0, 3))
        self.assertIsNone(final["active_claim_id"])
        # Retrying a completed exact result is harmless, without losing evidence.
        state = (self.run_dir / "review_queue.json").read_bytes()
        replay = self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(result_file))
        self.assertEqual(replay["recorded"], 0)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), state)
        last = self.cli("claim-next", "--batch", "12")
        self.assertEqual(len(last["candidates"]), 3)
        self.assertEqual(last["pending"], 0)
        self.assertEqual(len(self.queue()["candidates"]), 15)
        last_results = [{"candidate_id": c["id"], "outcome": "closed", "evidence": "fixture expired"} for c in last["candidates"]]
        done = self.cli("record-result", "--claim-id", last["claim_id"], "--input", str(self.write_input(last_results)))
        self.assertEqual(done["completed"], 15)
        empty = self.cli("claim-next")
        self.assertEqual(empty["candidates"], [])
        self.assertIsNone(empty["claim_id"])
        self.assertIsNone(empty["active_claim_id"])
    def test_result_requires_explicit_valid_outcome_and_nonempty_evidence_atomically(self):
        records = [{"job_url": f"https://example.org/job/{i}"} for i in range(3)]
        self.cli("import", "--input", str(self.write_input(records)))
        batch = self.cli("claim-next", "--batch", "2")
        first, second = [c["id"] for c in batch["candidates"]]
        valid = {"candidate_id": first, "outcome": "blocked", "evidence": "fixture WAF"}
        base = {"candidate_id": second, "outcome": "rejected", "evidence": "fixture requirements"}
        invalids = [
            {k: v for k, v in base.items() if k != "outcome"},
            dict(base, outcome="invented"), dict(base, outcome=[]),
            {k: v for k, v in base.items() if k != "evidence"},
            *[dict(base, evidence=e) for e in (None, "", "   ", [], {}, False, 0)],
            dict(base, candidate_id="not-in-claim"),
            dict(base, candidate_id=self.queue()["candidates"][2]["id"]),
        ]
        before = (self.run_dir / "review_queue.json").read_bytes()
        for invalid in invalids:
            with self.subTest(invalid=invalid):
                error = self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input([valid, invalid])), ok=False)
                self.assertNotIn("Traceback", error.stderr)
                self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        error = self.cli("record-result", "--claim-id", "wrong", "--input", str(self.write_input(valid)), ok=False)
        self.assertIn("claim", error.stderr.lower())
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input(valid)))
        saved = (self.run_dir / "review_queue.json").read_bytes()
        self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input(dict(valid, outcome="rejected"))), ok=False)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), saved)
    def test_explicit_resume_and_release_recover_only_unfinished_candidates(self):
        records = [{"job_url": f"https://example.org/job/{i}"} for i in range(4)]
        self.cli("import", "--input", str(self.write_input(records)))
        batch = self.cli("claim-next", "--batch", "3")
        complete = {"candidate_id": batch["candidates"][0]["id"], "outcome": "rejected", "evidence": "fixture required experience"}
        self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input(complete)))
        before = (self.run_dir / "review_queue.json").read_bytes()
        resumed = self.cli("resume")
        self.assertEqual(resumed["claim_id"], batch["claim_id"])
        self.assertEqual(len(resumed["candidates"]), 2)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        self.cli("release", "--claim-id", "wrong", "--reason", "fixture worker stopped", ok=False)
        self.cli("release", "--claim-id", batch["claim_id"], "--reason", "   ", ok=False)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        release = self.cli("release", "--claim-id", batch["claim_id"], "--reason", "fixture worker stopped")
        self.assertEqual((release["released"], release["pending"], release["claimed"], release["completed"]), (2, 3, 0, 1))
        claim = self.queue()["claims"][0]
        self.assertEqual(claim["status"], "released")
        self.assertEqual(claim["release_reason"], "fixture worker stopped")
        self.assertIsNone(self.cli("resume")["claim_id"])
        new = self.cli("claim-next")
        self.assertNotEqual(new["claim_id"], batch["claim_id"])
        self.assertNotIn(complete["candidate_id"], [c["id"] for c in new["candidates"]])
        stale = {"candidate_id": batch["candidates"][1]["id"], "outcome": "blocked", "evidence": "fixture stale worker"}
        before = (self.run_dir / "review_queue.json").read_bytes()
        self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input(stale)), ok=False)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        self.assertEqual(self.cli("stats")["claimed"], 3)
    def test_file_lock_blocks_writes_and_competing_claims_never_both_succeed(self):
        self.cli("import", "--input", str(self.write_input([{"job_url": f"https://example.org/job/{i}"} for i in range(20)])))
        before = (self.run_dir / "review_queue.json").read_bytes()
        lock_path = self.run_dir / ".search_workflow.lock"
        with lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            error = self.cli("claim-next", ok=False)
            self.assertIn("locked", error.stderr.lower())
            self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        # A leftover lock file does not mean an OS lock is still held.
        command = [sys.executable, str(SCRIPT), "claim-next", "--run-dir", str(self.run_dir)]
        workers = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        outputs = [worker.communicate(timeout=10) for worker in workers]
        self.assertEqual(sum(worker.returncode == 0 for worker in workers), 1, outputs)
        self.assertEqual(len([c for c in self.queue()["claims"] if c["status"] == "active"]), 1)
        self.assertEqual((self.cli("stats")["claimed"], self.cli("stats")["pending"]), (12, 8))
        # Locking also protects import's entire read-modify-replace transaction.
        state = (self.run_dir / "review_queue.json").read_bytes()
        with lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            error = self.cli("import", "--input", str(self.write_input({"job_url": "https://example.org/job/999"})), ok=False)
            self.assertIn("locked", error.stderr.lower())
            self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), state)
    def test_malformed_record_files_and_non_numeric_priorities_fail_without_writes(self):
        good = {"job_url": "https://example.org/job/123"}
        self.cli("import", "--input", str(self.write_input(good)))
        before = (self.run_dir / "review_queue.json").read_bytes()
        invalids = [None, "text", 12, [good, None], [good, []], [dict(good, priority=p) for p in ("urgent", None, True)], dict(good, priority=float("nan")), dict(good, priority=float("inf"))]
        for invalid in invalids:
            with self.subTest(invalid=invalid):
                error = self.cli("import", "--input", str(self.write_input(invalid)), ok=False)
                self.assertNotIn("Traceback", error.stderr)
                self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        broken = self.run_dir / "broken.jsonl"
        broken.write_text(json.dumps(good) + "\n{broken\n")
        self.cli("import", "--input", str(broken), ok=False)
        self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), before)
        batch = self.cli("claim-next")
        state = (self.run_dir / "review_queue.json").read_bytes()
        for invalid in (None, [None], {"outcome": "blocked", "evidence": "fixture"}):
            error = self.cli("record-result", "--claim-id", batch["claim_id"], "--input", str(self.write_input(invalid)), ok=False)
            self.assertNotIn("Traceback", error.stderr)
            self.assertEqual((self.run_dir / "review_queue.json").read_bytes(), state)
    def test_index_paths_with_digits_and_explicit_buckets_remain_unresolved(self):
        records = [
            {"posting_url": "https://example.org/jobs/index/2026"},
            {"posting_url": "https://example.org/jobs/search-results/2026"},
            {"posting_url": "https://example.org/jobs/research-jobs-2026"},
            {"posting_url": "https://example.org/jobs/browse/2026"},
            {"posting_url": "https://example.org/job/123", "source_type": "multi-role bucket"},
            {"posting_url": "https://example.org/job/123", "job_titles": ["RA", "Analyst"]},
            {"posting_url": "https://example.org/job/123", "jobs": [{"title": "RA"}, {"title": "Analyst"}]},
        ]
        result = self.cli("import", "--input", str(self.write_input(records)))
        self.assertEqual(result["total"], len(records))
        self.assertEqual(result["unresolved"], len(records))
        self.assertEqual([c["records"][0] for c in self.queue()["candidates"]], records)
    def test_specific_url_dedupe_keeps_distinct_employer_names_and_ids(self):
        url = "https://ats.example.org/job/123"
        records = [
            {"job_url": url, "employer": "A"}, {"job_url": url, "employer": "B"},
            {"job_url": url, "employer_id": "A-01"}, {"job_url": url, "employer_id": "B-01"},
            {"job_url": url, "company_name": "A"}, {"job_url": url, "company_name": "B"},
        ]
        output = self.cli("import", "--input", str(self.write_input(records)))
        self.assertEqual(output["added"], len(records))
        self.assertEqual([c["records"] for c in self.queue()["candidates"]], [[r] for r in records])


if __name__ == "__main__":
    unittest.main()
