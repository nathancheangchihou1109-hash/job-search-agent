# Field Mapping / Form Quirks Reference

Lessons learned from live application trials, so the agent doesn't
rediscover the same quirks from scratch on every new form. Add to this
file every time a new quirk is hit on a future application.

## Immigration-document fields (Workday-style portals)

Some work-authorization sections ask for document dates: visa issue date,
visa end date, original US entry date, authorization expiry. These are on
the withheld list (brief section 9). Leave them empty and hand the form back.

**Key lesson:** different documents hold different dates, and forms are
vague about which one they mean. Never guess or infer any of these dates.

## State/Province dropdowns

Some Workday-style dropdowns are unreliable via standard form interaction
and may need a direct JS click on the option element rather than a
standard select action. If a dropdown doesn't respond normally, try
selecting the option directly rather than repeatedly retrying the same
interaction. Confirm with the user which value the site actually accepts —
e.g. one university's portal accepted "CA" (abbreviation), not the full "California"
name, but the accepted format isn't consistent across every employer's
portal, so don't assume the same format is safe elsewhere without
checking.

## "How did you hear about us" fields

Some forms don't have a "LinkedIn" option even when that's the accurate
answer. Default fallback: choose "Other" and type "LinkedIn" in the
free-text field if one is offered, rather than picking an inaccurate
preset option.

## Salary/compensation numeric fields

Compensation is not a deciding factor for the user. The user applies regardless of
pay, including unpaid roles, when the fit is right.

When a form REQUIRES a single number:

1. Use the range stated in that job description, take its midpoint, and add
   "open to further discussion" if the form allows free text.
2. If the posting states no range, leave blank where allowed.
3. If blank is not allowed and the posting gives no range, write
   "Open to discussion."

Never invent a figure that is not anchored to the posting. There is
deliberately no stored salary range in candidate_profile.json, so there is
no midpoint to fall back on.

## Voluntary self-identification sections

Values already exist in candidate_profile.json
(`voluntary_self_identification`) and can be auto-filled directly.
Exception: if a specific form's answer options don't clearly map to
The user's stored values, leave blank / select "Prefer not to say" rather
than guessing a mapping.

## Oracle Recruiting Cloud portals (2026-11-02)

- The first page is an "apply with email" gate: a required terms/privacy
  checkbox, then an emailed verification code. The user does this step.
- The user's Oracle candidate profile can auto-attach an old resume
  (a stale PDF with an outdated GPA).
  Always check the attachments list, remove it, and attach the right PDF.
- Answering Yes to sponsorship can open a new required "visa type" box.
  Fill it from brief section 3.
- Degree entries take one major each. A double major needs two entries.
- The whole form is one page; the only button at the bottom is SUBMIT,
  next to the e-signature field the user fills.

## General submission rule

Never click final certification, e-signature, or Submit without the user's
explicit, in-the-moment go-ahead — regardless of how complete the rest of
the form is. This applies on every application, not just ones flagged as
unusual.
