"""Offline discovery plans and run-local review bookkeeping; never searches or applies."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
import re
from pathlib import Path
import tempfile
import uuid

# fcntl only exists on Mac/Linux. On Windows the same lock is done with msvcrt.
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt
from urllib.parse import parse_qs, urlsplit

try:
    from .screening import job_id, priority
except ImportError:  # Direct CLI execution places tools/ on sys.path.
    from screening import job_id, priority


REMOTE_ROLES = (
    "research assistant", "research associate", "research analyst",
    "data analyst intern", "data analyst entry level", "UX research",
    "people analytics", "program evaluation", "survey research", "behavioral research",
    # Added 2026-11-30 from the user's resumes and the jobs the user labeled yes.
    "AI analytics engineer", "AI data analyst", "market research", "consumer insights",
    "product analyst", "research coordinator",
)
# the user, 2026-11-30: run every search in every area, not a shorter local list.
LOCAL_ROLES = REMOTE_ROLES
EMPLOYER_TARGETS = (
    "(site:boards.greenhouse.io OR site:job-boards.greenhouse.io OR site:jobs.lever.co "
    "OR site:myworkdayjobs.com OR inurl:careers OR inurl:jobs)"
)


def atomic_json(path, value):
    """Replace only after the entire JSON document has been written and flushed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="." + path.name, delete=False) as stream:
            name = stream.name
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


@contextmanager
def run_lock(run_dir):
    """Keep a separate, permanent inode: replacing/deleting a lock file breaks flock."""
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / ".search_workflow.lock").open("a+", encoding="utf-8") as lock:
        try:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)   # lock the first byte
        except (BlockingIOError, OSError):
            raise ValueError("Run is locked by another workflow command; retry after it finishes") from None
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_UN)
            else:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def make_plan():
    families = []
    for prefix, roles in (("R", REMOTE_ROLES), ("L", LOCAL_ROLES)):
        remote = prefix == "R"
        geography = "remote United States" if remote else '("Metroville" OR Northport OR "Westbrook")'
        location = "Remote US" if remote else "Metroville/Northport/Westbrook corridor"
        for index, role in enumerate(roles, 1):
            query = f"{role} {geography} jobs"
            families.append({
                "family_id": f"{prefix}{index:02}", "location": location,
                "queries": [
                    {"variant": "public", "query": query, "limit": 10},
                    {"variant": "employer_ats", "query": f"{query} {EMPLOYER_TARGETS}", "limit": 10},
                ],
            })
    return {"version": 1, "max_age_hours": 24, "families": families}


def read_records(path):
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        value = json.loads(text)
        records = value if isinstance(value, list) else [value]
    if not all(isinstance(record, dict) for record in records):
        raise ValueError("Input must be a JSON object, an array of objects, or JSONL objects")
    # JSON's NaN/Infinity extensions cannot be preserved in a portable queue.
    json.dumps(records, allow_nan=False)
    return records


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def posting_shaped(url):
    """Conservative offline hint, not confirmation that a job exists or is open."""
    parts = urlsplit(url)
    path = parts.path.lower().rstrip("/")
    # Search pages remain unresolved even when they embed a selected-card ID.
    if re.search(r"(?:^|/)(?:search(?:-results)?|category|categories|index(?:\.html)?|browse|listings|remote-jobs|q-[^/]*)(?:/|$)", path):
        return False
    if re.search(r"-jobs(?:[-.]|$)", path):
        return False
    query = parse_qs(parts.query)
    if path.endswith(("/job", "/viewjob", "/jobdetail")):
        if any(len(query.get(k, [])) == 1 and query[k][0] for k in
               ("id", "jk", "jobId", "jobid", "gh_jid", "requisitionId")):
            return True
    if re.search(r"/(?:job|jobs|jobdetail|requisition|position)/.+", path):
        # Avoid treating a bare category/role slug as a posting.
        return bool(re.search(r"\d", path.rsplit("/", 1)[-1]))
    # Lever and some employer sites use /employer/<UUID>.
    return bool(re.search(r"/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", path))


def identify(record):
    url = next((record[k] for k in ("posting_url", "job_url", "origin_url", "source_url", "url") if record.get(k)), None)
    identity = {"confidence": "needs_identity", "url": url, "reason": "Missing or unrecognized specific posting URL"}
    title = record.get("job_title", record.get("title", ""))
    multiple = any(isinstance(record.get(key), list) and len(record[key]) > 1
                   for key in ("roles", "job_titles", "jobs", "postings"))
    multi = record.get("multi_role") or record.get("is_bucket")
    bucket_label = re.search(r"bucket|multi.role|(?:index|category|search) page", str(record.get("source_type", "")), re.I)
    if multi or multiple or bucket_label or isinstance(title, list) or (
            isinstance(title, str) and re.search(r"\s[/|]\s|;|\bmultiple roles\b", title, re.I)):
        identity["reason"] = "Multi-role bucket needs individual posting identities"
        return identity
    try:
        job_id(url)  # Validate only; retain the literal URL and original fields.
    except (ValueError, UnicodeError):
        return identity
    if posting_shaped(url):
        identity.update(confidence="specific_url", reason="Exact posting-shaped URL; not live-verified")
    return identity


def import_candidates(queue, records):
    by_id = {candidate["id"]: candidate for candidate in queue["candidates"]}
    added = 0
    for record in records:
        value = record.get("priority", 0)
        if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError("Candidate priority must be a finite number, not text/null/bool")
        identity = identify(record)
        employer_scope = {key: record[key] for key in ("company", "company_name", "employer", "employer_id") if key in record}
        key = ([identity["confidence"], employer_scope, identity["url"]]
               if identity["confidence"] == "specific_url" else ["unresolved", record])
        candidate_id = "q_" + fingerprint(key)
        if candidate_id not in by_id:
            candidate = {"id": candidate_id, "identity": identity, "records": [], "status": "pending"}
            queue["candidates"].append(candidate)
            by_id[candidate_id] = candidate
            added += 1
        candidate = by_id[candidate_id]
        if record not in candidate["records"]:
            candidate["records"].append(record)
    return added


def active_claim(queue):
    return next((c for c in queue["claims"] if c["status"] == "active"), None)


def queue_stats(queue):
    candidates = queue["candidates"]
    claim = active_claim(queue)
    return {
        "total": len(candidates),
        "pending": sum(c["status"] == "pending" for c in candidates),
        "claimed": sum(c["status"] == "in_review" for c in candidates),
        "completed": sum(c["status"] == "completed" for c in candidates),
        "unresolved": sum(c["identity"]["confidence"] == "needs_identity" for c in candidates),
        "active_claim_id": claim["id"] if claim else None,
    }


def candidate_rank(candidate):
    return max((record.get("priority", 0), priority({
        "job_title": str(record.get("job_title", record.get("title", "")))
    })) for record in candidate["records"])


def claim_next(queue, batch):
    if active_claim(queue):
        raise ValueError("An active claim already exists; resume it or explicitly release it first")
    pending = [c for c in queue["candidates"] if c["status"] == "pending"]
    selected = sorted(pending, key=candidate_rank, reverse=True)[:batch]
    claim_id = None
    if selected:
        claim_id = "claim_" + uuid.uuid4().hex
        queue["claims"].append({"id": claim_id, "status": "active", "candidate_ids": [c["id"] for c in selected]})
        for candidate in selected:
            candidate.update(status="in_review", claim_id=claim_id)
    return {"claim_id": claim_id, "candidates": selected, **queue_stats(queue)}


def validate_result(result):
    outcomes = ("blocked", "rejected", "scored", "presented", "below_threshold", "closed",
                "too_old", "hard_gate", "needs_identity", "duplicate")
    if not isinstance(result.get("candidate_id"), str) or not result["candidate_id"]:
        raise ValueError("Every result requires a queue candidate_id")
    if result.get("outcome") not in outcomes:
        raise ValueError("Every result requires an explicit supported outcome: " + ", ".join(outcomes))
    evidence = result.get("evidence")
    if not isinstance(evidence, (str, list, dict)) or not evidence or (
            isinstance(evidence, str) and not evidence.strip()):
        raise ValueError("Every result requires nonempty evidence (text, list or object)")


def resume_claim(queue):
    claim = active_claim(queue)
    candidates = [c for c in queue["candidates"] if c["status"] == "in_review"] if claim else []
    return {"claim_id": claim["id"] if claim else None, "candidates": candidates, **queue_stats(queue)}


def release_claim(queue, claim_id, reason):
    claim = active_claim(queue)
    if not claim or claim["id"] != claim_id:
        raise ValueError("Release requires the exact active claim ID")
    if not reason.strip():
        raise ValueError("Release requires a nonempty reason; confirm the old worker has stopped first")
    released = 0
    for candidate in queue["candidates"]:
        if candidate["status"] == "in_review" and candidate.get("claim_id") == claim_id:
            candidate["status"] = "pending"
            candidate.pop("claim_id")
            released += 1
    claim.update(status="released", release_reason=reason)
    return {"released": released, **queue_stats(queue)}


def record_results(queue, claim_id, results):
    claim = next((c for c in queue["claims"] if c["id"] == claim_id), None)
    if not claim:
        raise ValueError("Unknown claim ID")
    if claim["status"] == "released":
        raise ValueError("Claim was explicitly released; stale results cannot complete it")
    by_id = {c["id"]: c for c in queue["candidates"]}
    recorded = 0
    for result in results:
        validate_result(result)
        candidate_id = result["candidate_id"]
        if candidate_id not in claim["candidate_ids"]:
            raise ValueError("Candidate is not part of this claim")
        candidate = by_id[candidate_id]
        entry = {"claim_id": claim_id, "result": result}
        history = candidate.setdefault("results", [])
        if entry in history:
            continue
        if candidate["status"] != "in_review" or candidate.get("claim_id") != claim_id:
            raise ValueError("Candidate is not in review under this claim")
        history.append(entry)
        candidate["status"] = "completed"
        recorded += 1
    if not any(by_id[cid]["status"] == "in_review" for cid in claim["candidate_ids"]):
        claim["status"] = "completed"
    return {"recorded": recorded, **queue_stats(queue)}


def batch_size(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("batch must be an integer from 1 to 12") from None
    if not 1 <= number <= 12:
        raise argparse.ArgumentTypeError("batch must be an integer from 1 to 12")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("plan", "import", "claim-next", "stats", "record-result", "resume", "release"):
        sub = commands.add_parser(command)
        sub.add_argument("--run-dir", type=Path, required=True)
        if command in ("import", "record-result"):
            sub.add_argument("--input", type=Path, required=True)
        if command in ("record-result", "release"):
            sub.add_argument("--claim-id", required=True)
        if command == "release":
            sub.add_argument("--reason", required=True)
        if command == "claim-next":
            sub.add_argument("--batch", type=batch_size, default=12)
    args = parser.parse_args()
    try:
        with run_lock(args.run_dir):
            output = execute(args)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(output))


def execute(args):
    if args.command == "plan":
        path = args.run_dir / "search_plan.json"
        plan = make_plan()
        atomic_json(path, plan)
        return {"plan_path": str(path), "family_count": len(plan["families"]),
                "query_count": sum(len(f["queries"]) for f in plan["families"])}
    path = args.run_dir / "review_queue.json"
    queue = json.loads(path.read_text()) if path.exists() else {"version": 1, "candidates": [], "claims": []}
    if args.command == "stats":
        return queue_stats(queue)
    if args.command == "resume":
        return resume_claim(queue)
    if args.command == "import":
        output = {"added": import_candidates(queue, read_records(args.input)), **queue_stats(queue)}
    elif args.command == "record-result":
        output = record_results(queue, args.claim_id, read_records(args.input))
    elif args.command == "release":
        output = release_claim(queue, args.claim_id, args.reason)
    else:
        output = claim_next(queue, args.batch)
    atomic_json(path, queue)
    return output


if __name__ == "__main__":
    main()
