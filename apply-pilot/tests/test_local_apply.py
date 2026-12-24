"""Offline tests for tools/local_apply.py: no browser, no Ollama, no real dashboard writes."""
import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import compare_ratings  # noqa: E402
import local_apply as la  # noqa: E402

CONTACT = {"name": "Test Person", "first_name": "Test", "last_name": "Person", "email": "job@example.com",
           "phone": "+1 555-000-0000", "street": "1 Main St", "address_city": "Northport", "state": "CA",
           "zip": "93003", "linkedin": "linkedin.com/in/test"}


def field(label, kind="text", options=None, required=True):
    return {"idx": "0", "label": label, "kind": kind, "options": options or [], "required": required,
            "numeric": False, "value": ""}


class ButtonTests(unittest.TestCase):
    def test_submit_variants_are_final(self):
        for label in ("Submit application", "Submit", "SUBMIT", "Send application", "Finish", "Certify and submit",
                      "E-Sign", "Sign and submit", "Complete application", "Done", "Apply"):
            self.assertTrue(la.is_final_button(label), label)

    def test_progress_buttons_are_not_final(self):
        for label in ("Next", "Continue", "Review", "Save and Continue", "Review your application"):
            self.assertFalse(la.is_final_button(label), label)

    def test_apply_on_posting_page_is_allowed(self):
        self.assertFalse(la.is_final_button("Apply for this job", on_form=False))
        self.assertTrue(la.is_final_button("Submit application", on_form=False))

    def test_safe_click_never_clicks_submit(self):
        button = MagicMock()
        with self.assertRaises(la.FinalButton):
            la.safe_click(button, "Submit application")
        with self.assertRaises(la.FinalButton):   # even on a sign-up page
            la.safe_click(button, "Submit application", signup_page=True)
        button.click.assert_not_called()

    def test_signup_button_only_on_signup_page(self):
        button = MagicMock()
        la.safe_click(button, "Create Account", signup_page=True)
        button.click.assert_called_once()

    def test_press_progress_stops_at_final(self):
        root = MagicMock()
        root.evaluate.return_value = [{"idx": "0", "label": "Back"}, {"idx": "1", "label": "Submit application"}]
        self.assertEqual(la.press_progress(MagicMock(), root), "final")
        root.locator.return_value.click.assert_not_called()


class FixedAnswerTests(unittest.TestCase):
    def test_withheld_never_filled(self):
        for label in ("Passport number", "SEVIS ID", "I-94 number", "Date of birth", "Social Security Number"):
            self.assertEqual(la.fixed_answer(field(label), CONTACT)[0], "leave", label)

    def test_consent_box_left(self):
        verdict, _ = la.fixed_answer(field("I agree to the terms and privacy policy", "checkbox"), CONTACT)
        self.assertEqual(verdict, "leave")

    def test_signature_and_cover_letter_left(self):
        self.assertEqual(la.fixed_answer(field("Signature"), CONTACT)[0], "leave")
        self.assertEqual(la.fixed_answer(field("Cover Letter", "file"), CONTACT)[0], "leave")

    def test_contact_fields(self):
        self.assertEqual(la.fixed_answer(field("First Name"), CONTACT), ("answer", "Test"))
        self.assertEqual(la.fixed_answer(field("Email address"), CONTACT), ("answer", "job@example.com"))
        self.assertEqual(la.fixed_answer(field("State", "select", ["CA", "NY"]), CONTACT), ("answer", "CA"))
        # "Personal statement" is not the state field.
        self.assertNotEqual(la.fixed_answer(field("Personal statement", "textarea"), CONTACT), ("answer", "CA"))

    def test_work_authorization_verbatim(self):
        yes_no = ["Yes", "No"]
        self.assertEqual(la.fixed_answer(field("Will you now or in the future require sponsorship?", "radio", yes_no),
                                         CONTACT), ("answer", "Yes"))
        self.assertEqual(la.fixed_answer(field("Are you legally authorized to work in the US?", "radio", yes_no),
                                         CONTACT), ("answer", "Yes"))
        # Both in one question doesn't map cleanly: the user decides.
        self.assertEqual(la.fixed_answer(field("Are you authorized to work without sponsorship?", "radio", yes_no),
                                         CONTACT)[0], "leave")

    def test_self_id(self):
        gender = field("Gender", "select", ["Male", "Female", "I don't wish to answer"])
        self.assertEqual(la.fixed_answer(gender, CONTACT), ("answer", "I don't wish to answer"))
        vet = field("Veteran status", "select", ["I am a protected veteran", "I am not a protected veteran"])
        self.assertEqual(la.fixed_answer(vet, CONTACT), ("leave", "no option matches '<EDIT: veteran status answer>'"))

    def test_resume_upload(self):
        self.assertEqual(la.fixed_answer(field("Resume/CV", "file"), CONTACT), ("answer", "__RESUME__"))

    def test_unknown_goes_to_model(self):
        self.assertEqual(la.fixed_answer(field("Why do you want this job?", "textarea"), CONTACT), (None, ""))


class ModelTests(unittest.TestCase):
    def test_prompt_has_no_private_data(self):
        f = field("Tell us about a research project", "textarea")
        captured = {}

        def fake_ask(cfg, prompt, schema, max_tokens):
            captured["prompt"] = prompt
            return {"answer": "I designed a factorial study.", "confident": True}

        la.model_answer({}, f, "Research Assistant", "State University", ask=fake_ask)
        prompt = captured["prompt"]
        for private in ("1 Main St", "555-000", "jane.doe", "JOB_SITE_PASSWORD", "passport", "SEVIS"):
            self.assertNotIn(private.lower(), prompt.lower(), private)

    def test_unconfident_or_bad_option_is_none(self):
        f = field("Pick one", "select", ["A", "B"])
        self.assertIsNone(la.model_answer({}, f, "t", "c", ask=lambda *a, **k: {"answer": "", "confident": False}))
        self.assertIsNone(la.model_answer({}, f, "t", "c", ask=lambda *a, **k: {"answer": "Zebra", "confident": True}))
        self.assertEqual(la.model_answer({}, f, "t", "c", ask=lambda *a, **k: {"answer": "B", "confident": True}), "B")


class PasswordTests(unittest.TestCase):
    def test_password_meets_rules(self):
        pw = la.new_password()
        self.assertEqual(len(pw), 20)
        self.assertTrue(any(c.isupper() for c in pw) and any(c.islower() for c in pw))
        self.assertTrue(any(c.isdigit() for c in pw) and any(c in la.PASSWORD_SYMBOLS for c in pw))

    def test_made_once_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("ANTHROPIC_API_KEY=x\n")
            self.assertTrue(la.make_password(env))
            first = la.read_env(env)["JOB_SITE_PASSWORD"]
            self.assertFalse(la.make_password(env))
            self.assertEqual(la.read_env(env)["JOB_SITE_PASSWORD"], first)
            self.assertEqual(la.read_env(env)["ANTHROPIC_API_KEY"], "x")

    def test_accounts_file_has_no_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "accounts.csv"
            la.note_account("example.myworkdayjobs.com", path)
            self.assertNotIn("password", path.read_text().lower().replace("site,date_created", ""))


class VerificationTests(unittest.TestCase):
    def test_link_preferred(self):
        how, value = la.extract_verification("Click below", ["https://x.com/unsubscribe",
                                                               "https://wd5.myworkday.com/verify?token=abc"])
        self.assertEqual((how, value), ("link", "https://wd5.myworkday.com/verify?token=abc"))

    def test_code(self):
        self.assertEqual(la.extract_verification("Your verification code is 482913.", []), ("code", "482913"))

    def test_nothing(self):
        self.assertEqual(la.extract_verification("Thanks for applying!", [])[0], None)

    def test_site_words(self):
        words = la.site_words("https://acme.wd5.myworkdayjobs.com/en-US/careers", "Acme Health")
        self.assertIn("myworkdayjobs", words)
        self.assertIn("acme", words)


class PageTests(unittest.TestCase):
    def test_page_kinds(self):
        self.assertEqual(la.page_kind("Please complete the CAPTCHA", 0), "captcha")
        self.assertEqual(la.page_kind("Create Account  Email  Password  Verify Password", 2), "signup")
        self.assertEqual(la.page_kind("Sign In  Email  Password  Forgot password?", 1), "signin")
        self.assertEqual(la.page_kind("We've sent a verification code to your email", 0), "verify")
        self.assertEqual(la.page_kind("First name  Last name  Resume", 0), "form")

    def test_platforms(self):
        self.assertEqual(la.platform_of("https://boards.greenhouse.io/acme/jobs/1"), "Greenhouse")
        self.assertEqual(la.platform_of("https://acme.wd1.myworkdayjobs.com/x"), "Workday")


class ShortlistTests(unittest.TestCase):
    def make_files(self, tmp):
        dash = Path(tmp)
        (dash / "jd_cache").mkdir()
        compare = [
            # url id, claude, v3, claude_score, v3_skills, text
            ("1", "yes", "maybe", "90", "70", "Research assistant. R and SPSS."),
            ("2", "yes", "no", "85", "50", "We cannot sponsor visas."),
            ("3", "no", "maybe", "", "68", "Requires 3+ years of experience in analytics."),
            ("4", "no", "yes", "", "66", "Unpaid internship for students."),
            ("5", "yes", "maybe", "80", "60", "Analyst role. Founded with 35 years of experience serving clients."),
            ("6", "no", "maybe", "", "65", "Data analyst. Excel."),
        ]
        rows = []
        for jid, claude, v3, cs, vs, text in compare:
            url = f"https://www.linkedin.com/jobs/view/{jid}/"
            rows.append({c: "" for c in compare_ratings.COMPARE_COLS} |
                        {"job_url": url, "job_title": f"Job {jid}", "company": f"Co {jid}", "claude": claude,
                         "v3": v3, "claude_score": cs, "v3_skills": vs})
            (dash / "jd_cache" / f"{jid}.json").write_text('{"text": "%s"}' % text)
        with open(dash / "compare_2026-12-08.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=compare_ratings.COMPARE_COLS)
            w.writeheader()
            w.writerows(rows)
        with open(dash / "shadow_v3_2026-12-08.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["job_url", "v3_interest"])
            w.writeheader()
            w.writerows({"job_url": r["job_url"], "v3_interest": "55"} for r in rows)
        pool = dash / "job_pool.csv"
        pool.write_text("date_found,company,job_title,role_family,level,location,remote_policy,source,job_url,"
                        "posted_date,priority,status,resume_variant,skip_reason,blocker,next_action,notes,fit_score,"
                        "feasibility\n")
        return dash, pool

    def test_filters_and_union(self):
        with tempfile.TemporaryDirectory() as tmp:
            dash, pool = self.make_files(tmp)
            shortlist, removed = compare_ratings.build_shortlist("2026-12-08", 20, dash, pool)
            ids = {e["job_url"].rstrip("/").rsplit("/", 1)[-1] for e in shortlist}
            self.assertEqual(ids, {"1", "5", "6"})
            reasons = " ".join(why for _, why in removed)
            self.assertIn("sponsor", reasons)
            self.assertIn("3+ years", reasons)
            self.assertIn("unpaid", reasons)
            self.assertEqual(shortlist[0]["picked_by"], "both")

    def test_save_adds_pending_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            dash, pool = self.make_files(tmp)
            shortlist, _ = compare_ratings.build_shortlist("2026-12-08", 20, dash, pool)
            _, added = compare_ratings.save_shortlist("2026-12-08", shortlist, dash, pool)
            _, again = compare_ratings.save_shortlist("2026-12-08", shortlist, dash, pool)
            self.assertEqual((added, again), (3, 0))
            with open(pool) as f:
                self.assertTrue(all(r["status"] == "Pending" for r in csv.DictReader(f)))
            self.assertFalse((dash / "application_log.csv").exists())


class RecordTests(unittest.TestCase):
    def test_never_records_submitted(self):
        with patch.object(la.subprocess, "run") as run:
            la.record_status({"job_url": "https://www.linkedin.com/jobs/view/1/"}, "ready_to_submit", "Greenhouse",
                             [], Path("x.pdf"))
        args = run.call_args[0][0]
        self.assertIn("Filled - awaiting user's submit", args)
        self.assertNotIn("Submitted", args)


if __name__ == "__main__":
    unittest.main()
