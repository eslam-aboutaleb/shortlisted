"""A local fake ATS, so browser tests need no internet and no vendor sandbox.

The markup deliberately mirrors the patterns real application forms use -
multi-step, a required file input, an accessible label per control, a select, a
checkbox group, and one question the system must *not* guess - because a fake
that is easier than reality proves nothing.

Platform-like pages (spec §62) live in the `greenhouse/`, `lever/`,
`workday/` and `ashby/` packages next to this module and are served
under `/<platform>/apply` and `/<platform>/submitted`, so the adapter
tests and the browser suite drive the same markup the unit tests parse.

Two walls sit in front of the form, because an application flow that
never interrupts proves nothing about resuming one: `/otp` demands a
one-time code (spec §31) and `/account-required` demands an account
(spec §22). Both are real: a wrong code and an uncreated account each
keep the candidate on the wall.

Three pages exist for the *end* of the flow, where the difference
between "the vendor took it" and "we think the vendor took it" is the
whole contract (spec §44, §54):

* `/silent/apply` posts to `/silent/submit`, which answers with a page
  that carries no acknowledgement this system can read - the click
  succeeded and nothing is confirmed;
* `/broken/apply` answers 503 with the employer's own error page, and
  no control to click;
* `/recorded-submissions` returns every form a submit endpoint was
  actually sent, so a test can prove the values arrived rather than
  trusting that the resulting page looked finished.

A second family sits beside those, added for the field-coverage and
interrupt suite and deliberately sharing nothing with them:

* `/fields` and `/fields/2` - a two-step form whose second step is a
  real `multipart/form-data` upload alongside a radio group and a lone
  checkbox, so a file arrives at the vendor as bytes and not as the
  filename a urlencoded form would have sent;
* `/fields/unknown` - one required question the extractor cannot resolve,
  which is a form a run fills and hands over and never submits;
* `/signup` - an account the candidate creates by hand before the form
  is visible at all;
* `/fields/otp` - the field-coverage flow's own verification wall;
* `/invalid/apply` - a form the *vendor* refuses, with its own words and
  the form re-rendered, which a corrected value then gets past;
* `/refused/apply` - a final page whose only control is not a submit
  control, so the submission fails on the page rather than on a status;
* `/recorded-events` returns what those endpoints received: every post
  parsed, an uploaded document's bytes kept verbatim, the accounts that
  were created and the codes that were verified.

Run standalone with `make fake-ats`; Playwright starts it via the `webServer`
block in `playwright.config.ts`.
"""

from __future__ import annotations

import argparse
import contextlib
import html
import json
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: Field ids the browser suite and the field mapper agree on.
STEP_ONE_FIELDS = ("first_name", "last_name", "email", "phone")
STEP_TWO_FIELDS = ("resume", "years_python", "employment_type", "sponsorship")

#: The platform fixtures served alongside the two-step form (spec §62).
PLATFORMS = ("greenhouse", "lever", "workday", "ashby")

#: The password `/login` accepts. A login page has one password box, unlike the
#: account wall's two, which is why the two walls are separate fixtures.
FAKE_ACCOUNT_PASSWORD = "correct horse battery staple"

#: The only one-time code `/otp/verify` accepts. The wall is real: a wrong
#: code puts the candidate back on the verification page, so a test that
#: "resumes" with the wrong code proves nothing. `/fields/otp/verify` accepts
#: the same one, because one fixture site has one code.
FAKE_OTP = "482913"

#: The only applicant address `/invalid/check` accepts. Any other address comes
#: back as the vendor's own validation error, which is what makes that fixture
#: a real refusal rather than a page that merely looks unhappy.
ACCEPTED_APPLICANT_EMAIL = "candidate@example.com"

#: The address a run sends first, so that `/invalid/check` has something to
#: refuse. Syntactically valid, so the *browser* accepts it and only the vendor
#: rejects it - which is the failure this fixture exists to reproduce.
BLOCKED_APPLICANT_EMAIL = "candidate@blocked.example"

_PAGE_ONE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Fake ATS</title></head>
<body>
<main>
  <h1>Senior Backend Engineer</h1>
  <p id="company">Example Industries</p>
  <form id="application" method="post" action="/step/2">
    <fieldset>
      <legend>Step 1 of 2: Your details</legend>
      <label for="first_name">First name</label>
      <input id="first_name" name="first_name" type="text" required autocomplete="given-name">
      <label for="last_name">Last name</label>
      <input id="last_name" name="last_name" type="text" required autocomplete="family-name">
      <label for="email">Email address</label>
      <input id="email" name="email" type="email" required autocomplete="email">
      <label for="phone">Phone</label>
      <input id="phone" name="phone" type="tel">
    </fieldset>
    <button type="submit" id="next">Continue</button>
  </form>
</main>
</body>
</html>
"""

_PAGE_TWO = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Fake ATS</title></head>
<body>
<main>
  <h1>Senior Backend Engineer</h1>
  <form id="application" method="post" action="/submit">
    <fieldset>
      <legend>Step 2 of 2: Experience</legend>
      <label for="resume">Resume</label>
      <input id="resume" name="resume" type="file" accept=".pdf,.docx" required>

      <label for="years_python">How many years of Python?</label>
      <input id="years_python" name="years_python" type="number" min="0" max="50" required>

      <label for="employment_type">Employment type</label>
      <select id="employment_type" name="employment_type" required>
        <option value="">Select one</option>
        <option value="full_time">Full-time</option>
        <option value="part_time">Part-time</option>
        <option value="contract">Contract</option>
      </select>

      <input id="sponsorship" name="sponsorship" type="checkbox" value="yes">
      <label for="sponsorship">I require visa sponsorship</label>

      <!-- Deliberately unlabelled and untyped, and required: a field the
           extractor cannot resolve, which the vendor insists on. The system
           must escalate it to the user, never guess. -->
      <label for="referral">How did you hear about us?</label>
      <input id="referral" name="referral" type="text" data-mystery="true" required>

      <label for="cover_note">Describe your Python services experience</label>
      <textarea id="cover_note" name="cover_note" rows="4"></textarea>
    </fieldset>
    <button type="submit" id="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""

_PAGE_DONE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Application received</title></head>
<body>
<main>
  <h1>Application received</h1>
  <p id="reference">Reference: FAKE-2024-0001</p>
  <p id="summary">Thank you. Your application for Senior Backend Engineer has been submitted.</p>
</main>
</body>
</html>
"""

_OTP_BODY = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Verify</title></head>
<body>
<main>
  <h1>Enter your verification code</h1>
  <p>We sent a code to your email.</p>
  <p id="otp-error">{error}</p>
  <form method="post" action="/otp/verify">
    <label for="otp">Verification code</label>
    <input id="otp" name="otp" type="text" inputmode="numeric"
           autocomplete="one-time-code" required>
    <button type="submit" id="continue">Continue</button>
  </form>
</main>
</body>
</html>
"""


def _otp_page(error: str = "") -> str:
    """The OTP wall (spec §31). A rejected code re-renders it with the error."""
    return _OTP_BODY.format(error=error)


#: An account wall (spec §22): the vendor will not show the form to an
#: anonymous candidate. The system never fills this page itself - the
#: account is the candidate's to create, which is why the run pauses and asks
#: the candidate for it. `POST /account/created` is the only way past it, and
#: once it succeeds the wall is gone for good.
_PAGE_ACCOUNT = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Create your account</title></head>
<body>
<main>
  <h1>Create your account</h1>
  <p id="account-required">You need an account to apply for this role.</p>
  <form method="post" action="/account/created">
    <label for="account_username">Email address</label>
    <input id="account_username" name="username" type="email" autocomplete="username" required>
    <label for="account_password">Password</label>
    <input id="account_password" name="password" type="password"
           autocomplete="new-password" required>
    <label for="account_password_confirm">Confirm password</label>
    <input id="account_password_confirm" name="password_confirm" type="password" required>
    <button type="submit" id="create_account">Create account</button>
  </form>
</main>
</body>
</html>
"""

#: A plain login wall in front of the form: one username, one password, one
#: button. `POST /login` only lets the right password through, so a credential
#: that was stored wrongly is caught by the site rather than by the system.
_PAGE_LOGIN = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Sign in</title></head>
<body>
<main>
  <h1>Sign in to continue</h1>
  <p id="login-error">{error}</p>
  <form method="post" action="/login">
    <label for="username">Email address</label>
    <input id="username" name="username" type="email" autocomplete="username" required>
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required>
    <button type="submit" id="sign_in">Sign in</button>
  </form>
</main>
</body>
</html>
"""


def _login_page(error: str = "") -> str:
    """The login wall (spec §31)."""
    return _PAGE_LOGIN.replace("{error}", error)


#: A vendor that takes the form and then says nothing this system can read
#: (spec §54). The click succeeds, the POST is answered, and the page that
#: comes back carries no acknowledgement marker at all - not a heading, not a
#: body phrase, not a reference the candidate could quote. The words are chosen
#: to miss the adapter's confirmation markers on purpose: a fake that said
#: "thank you" would prove nothing about the uncertain branch.
_PAGE_SILENT_APPLY = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Silent Vendor</title></head>
<body>
<main>
  <h1>Platform Engineer</h1>
  <p id="company">Silent Industries</p>
  <form id="application" method="post" action="/silent/submit">
    <fieldset>
      <legend>Your details</legend>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" required autocomplete="name">
      <label for="email">Email address</label>
      <input id="email" name="email" type="email" required autocomplete="email">
    </fieldset>
    <button type="submit" id="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""

_PAGE_SILENT_RECEIVED = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Request logged</title></head>
<body>
<main>
  <h1>Request logged</h1>
  <p id="reference">Ticket 77-4412</p>
  <p>The values you sent were written to our recruiting system. Nothing else is
     required from this page.</p>
</main>
</body>
</html>
"""

#: A vendor whose own server failed (spec §44). The body is what an employer
#: returns when its applicant tracking system is down: a plain apology, no
#: form and no control to click. Whatever the run does with it, the evidence it
#: leaves behind has to be this page and not a bare error string.
_PAGE_SERVER_ERROR = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Service unavailable</title></head>
<body>
<main>
  <h1>We could not reach the employer</h1>
  <p id="error">The recruiting system is temporarily unavailable (HTTP 503).
     Nothing you sent was saved.</p>
</main>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# The field-coverage form (spec §62)
# ---------------------------------------------------------------------------
#
# `/` and `/step/2` above carry the two-step form the committed suites drive,
# and they are left exactly as they are. This family is the *other* shape a
# vendor's form has: a radio group, a control that is a real multipart upload
# rather than a filename in a query string, an account a candidate has to
# create before the form is visible at all, a server-side validation error
# that re-renders the form, and a final page whose only control is not a
# submit control. Each is a new path; none of them touches an existing one.

#: Step one's controls: text, a bounded number and a select. Every one of them
#: is a question this system is allowed to answer, which is what lets a run
#: walk this form and then *submit* it; the question it may not answer lives
#: on its own page below.
FIELDS_STEP_ONE_FIELDS = ("full_name", "years_python", "employment_type")

#: Step two's controls: a real file upload, a radio group, a lone checkbox and
#: a textarea. `contact_method` is the radio group's *name*, which is what the
#: extractor makes of a group: one field carrying several options, not several
#: fields.
FIELDS_STEP_TWO_FIELDS = ("resume", "contact_method", "relocation", "cover_note")

#: The unanswerable question's page. `notice_period` is `data-mystery`: the
#: extractor cannot resolve it, so a run must escalate it to the candidate
#: rather than invent a notice period nobody agreed to - and because it can
#: never be planned, a form carrying it is one the system fills and hands over,
#: never one it submits.
UNKNOWN_QUESTION_FIELDS = ("full_name", "notice_period")

_PAGE_FIELDS_ONE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Example Industries</title></head>
<body>
<main>
  <h1>Senior Backend Engineer</h1>
  <p id="company">Example Industries</p>
  <form id="application" method="post" action="/fields/2">
    <fieldset>
      <legend>Step 1 of 2: About you</legend>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" required autocomplete="name">

      <label for="years_python">How many years of Python?</label>
      <input id="years_python" name="years_python" type="number" min="0" max="50"
             step="1" required>

      <label for="employment_type">Employment type</label>
      <select id="employment_type" name="employment_type" required>
        <option value="">Select one</option>
        <option value="full_time">Full-time</option>
        <option value="part_time">Part-time</option>
        <option value="contract">Contract</option>
      </select>
    </fieldset>
    <button type="submit" id="next">Continue</button>
  </form>
</main>
</body>
</html>
"""

#: The one question the run may not answer, on a page of its own.
#:
#: `notice_period` is deliberately unguessable and required, exactly like the
#: referral question on `/step/2`: there is no CV fact that settles it, no
#: profile field behind it, and a plausible-looking month count invented here
#: would be a claim the candidate never made. The vendor insists on it, so the
#: run has to stop and ask - which is why this form is posted by hand rather
#: than submitted by the system.
_PAGE_UNKNOWN = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Example Industries</title></head>
<body>
<main>
  <h1>Senior Backend Engineer</h1>
  <p id="company">Example Industries</p>
  <form id="application" method="post" action="/fields/unknown/submit">
    <fieldset>
      <legend>One question for you</legend>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" required autocomplete="name">

      <label for="notice_period">Notice period at your current employer</label>
      <input id="notice_period" name="notice_period" type="text"
             data-mystery="true" required>
    </fieldset>
    <button type="submit" id="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""

#: The radio group, the upload and the checkbox, on one multipart form.
#:
#: `enctype` is the point: without it a browser submits a file control's
#: *filename* as a plain value and never sends the bytes, so a fixture that
#: omitted it could claim to prove an upload while proving nothing about the
#: file. With it, the vendor receives the document itself.
_PAGE_FIELDS_TWO = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Example Industries</title></head>
<body>
<main>
  <h1>Senior Backend Engineer</h1>
  <form id="application" method="post" action="/fields/submit" enctype="multipart/form-data">
    <fieldset>
      <legend>Step 2 of 2: Your application</legend>

      <label for="resume">Resume</label>
      <input id="resume" name="resume" type="file" accept=".pdf,.docx" required>

      <!-- A radio group is one question with several answers. The options are
           labelled the way a candidate reads them, and the enclosing legend -
           not the first option - is the question. -->
      <fieldset>
        <legend>Preferred contact method</legend>
        <input id="contact_by_email" name="contact_method" type="radio" value="email" required>
        <label for="contact_by_email">Email</label>
        <input id="contact_by_phone" name="contact_method" type="radio" value="phone" required>
        <label for="contact_by_phone">Phone</label>
      </fieldset>

      <input id="relocation" name="relocation" type="checkbox" value="yes">
      <label for="relocation">Are you willing to relocate?</label>

      <label for="cover_note">Describe your Python services experience</label>
      <textarea id="cover_note" name="cover_note" rows="4"></textarea>
    </fieldset>
    <button type="submit" id="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""

_PAGE_FIELDS_RECEIVED = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Application received</title></head>
<body>
<main>
  <h1>Application received</h1>
  <p id="reference">Reference: FIELDS-2026-0002</p>
  <p>We have everything we asked for and the hiring team has your CV.</p>
</main>
</body>
</html>
"""

#: The one-time-code wall in front of the field-coverage form. It is a page of
#: its own rather than the shared `/otp` fixture so that a test can prove the
#: code this wall *verified* from the vendor's own record, rather than only
#: from the fact that the page moved on.
_PAGE_FIELDS_OTP = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Verify - Example Industries</title></head>
<body>
<main>
  <h1>Confirm it is you</h1>
  <p>We sent a code to your email address.</p>
  <p id="otp-error">{error}</p>
  <form method="post" action="/fields/otp/verify">
    <label for="otp">Verification code</label>
    <input id="otp" name="otp" type="text" inputmode="numeric"
           autocomplete="one-time-code" required>
    <button type="submit" id="continue">Continue</button>
  </form>
</main>
</body>
</html>
"""


def _fields_otp_page(error: str = "") -> str:
    """The field-coverage form's own verification page."""
    return _PAGE_FIELDS_OTP.replace("{error}", error)


#: An account a candidate has to create before this vendor will show them a
#: form at all (spec §22). Distinct from the `/account-required` wall on
#: purpose: that one is the form itself behind a wall, this one is a separate
#: landing page whose only way past is `POST /signup/create`, after which the
#: account is gone as an obstacle and the field-coverage form is what is on
#: screen. Three controls, and a password that is the candidate's to choose.
_PAGE_SIGNUP = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Create your account</title></head>
<body>
<main>
  <h1>Create an account to apply</h1>
  <p id="signup-required">Example Industries shows its application form to
     registered candidates only.</p>
  <form method="post" action="/signup/create">
    <label for="signup_email">Email address</label>
    <input id="signup_email" name="username" type="email" autocomplete="username" required>
    <label for="signup_password">Password</label>
    <input id="signup_password" name="password" type="password"
           autocomplete="new-password" required>
    <label for="signup_password_confirm">Confirm password</label>
    <input id="signup_password_confirm" name="password_confirm" type="password" required>
    <button type="submit" id="create_account">Create account</button>
  </form>
</main>
</body>
</html>
"""

#: The only applicant address this vendor accepts. Every other address comes
#: back as a validation error with the form re-rendered, which is what a real
#: applicant tracking system does when the *server* - not the browser - refuses
#: a value. The heading deliberately matches no confirmation marker, so a
#: rejected submission can never be read as a successful one.
_PAGE_INVALID = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>There is a problem with your application</title></head>
<body>
<main>
  <h1>There is a problem with your application</h1>
  <p id="form-error">{error}</p>
  <form id="application" method="post" action="/invalid/check">
    <label for="applicant_name">Full name</label>
    <input id="applicant_name" name="applicant_name" type="text" required
           autocomplete="name" value="{value:applicant_name}">

    <label for="applicant_email">Email address</label>
    <input id="applicant_email" name="applicant_email" type="email" required
           autocomplete="email" value="{value:applicant_email}">

    <label for="notice_days">How many days of notice do you need?</label>
    <input id="notice_days" name="notice_days" type="number" min="0" max="180"
           step="1" required value="{value:notice_days}">

    <button type="submit" id="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""


def _invalid_page(
    error: str = "",
    fields: Mapping[str, str] | None = None,
) -> str:
    """The validation-error page: the vendor's own words, form re-rendered.

    The values the candidate already sent come back with the form, the
    way a real ATS re-renders a refused submission: the candidate
    corrects the one field the vendor refused, not the whole form
    again. Each value is escaped, because it is form input being
    spliced back into markup.
    """
    page = _PAGE_INVALID.replace("{error}", error)
    for name in ("applicant_name", "applicant_email", "notice_days"):
        value = html.escape((fields or {}).get(name, ""))
        page = page.replace(f"{{value:{name}}}", value)
    return page


_PAGE_INVALID_RECEIVED = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Application received</title></head>
<body>
<main>
  <h1>Application received</h1>
  <p id="reference">Reference: INVALID-2026-0003</p>
  <p>Your corrected application is with the hiring team.</p>
</main>
</body>
</html>
"""

#: A final page with nothing for a submitter to click (spec §44): the vendor
#: wired its own review control and never published a submit one. The document
#: control is real and gets filled, so the failure is not "the form was never
#: ready" - it is a complete application the vendor published no way to send.
#: It is the *button* that is missing, so the failure has to be discovered on
#: the page rather than assumed from a status.
_PAGE_REFUSED = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Almost there - Example Industries</title></head>
<body>
<main>
  <h1>One last look</h1>
  <p>Check your answers, then hand the application to the hiring team.</p>
  <form id="application" method="post" action="/refused/submit" enctype="multipart/form-data">
    <label for="refused_resume">Resume</label>
    <input id="refused_resume" name="resume" type="file" accept=".pdf,.docx" required>
    <label for="refused_note">Anything the hiring team should know?</label>
    <textarea id="refused_note" name="refused_note" rows="3"></textarea>
    <button type="submit" id="review">Review answers</button>
  </form>
</main>
</body>
</html>
"""

_PAGES: dict[str, tuple[str, str]] = {
    "/": ("text/html; charset=utf-8", _PAGE_ONE),
    "/step/2": ("text/html; charset=utf-8", _PAGE_TWO),
    "/otp": ("text/html; charset=utf-8", _otp_page()),
    "/account-required": ("text/html; charset=utf-8", _PAGE_ACCOUNT),
    "/login": ("text/html; charset=utf-8", _login_page()),
    "/done": ("text/html; charset=utf-8", _PAGE_DONE),
    "/silent/apply": ("text/html; charset=utf-8", _PAGE_SILENT_APPLY),
    # Reachable by GET as well as by the post that produces them, so a test can
    # read what the vendor answers without going through a form first.
    "/silent/received": ("text/html; charset=utf-8", _PAGE_SILENT_RECEIVED),
    "/error": ("text/html; charset=utf-8", _PAGE_SERVER_ERROR),
    # The field-coverage family, and the three walls in front of it.
    "/fields": ("text/html; charset=utf-8", _PAGE_FIELDS_ONE),
    "/fields/2": ("text/html; charset=utf-8", _PAGE_FIELDS_TWO),
    "/fields/unknown": ("text/html; charset=utf-8", _PAGE_UNKNOWN),
    "/fields/received": ("text/html; charset=utf-8", _PAGE_FIELDS_RECEIVED),
    "/fields/otp": ("text/html; charset=utf-8", _fields_otp_page()),
    "/signup": ("text/html; charset=utf-8", _PAGE_SIGNUP),
    "/invalid/apply": ("text/html; charset=utf-8", _invalid_page()),
    "/invalid/received": ("text/html; charset=utf-8", _PAGE_INVALID_RECEIVED),
    "/refused/apply": ("text/html; charset=utf-8", _PAGE_REFUSED),
}


def _fixture(platform: str, name: str) -> str:
    """Load one platform fixture page (spec §62)."""
    path = Path(__file__).parent / platform / f"{name}.html"
    return path.read_text(encoding="utf-8")


# The platform-like pages, served under `/<platform>/apply` and
# `/<platform>/submitted`.
for _platform in PLATFORMS:
    _PAGES[f"/{_platform}/apply"] = (
        "text/html; charset=utf-8",
        _fixture(_platform, "apply"),
    )
    _PAGES[f"/{_platform}/submitted"] = (
        "text/html; charset=utf-8",
        _fixture(_platform, "submitted"),
    )
del _platform


def _parse_multipart(
    content_type: str, body: bytes
) -> tuple[dict[str, str], dict[str, Any]]:
    """A multipart body as `(fields, files)`, with the uploaded bytes intact.

    `cgi.FieldStorage` is gone, and `email` is the parser the standard library
    still ships for exactly this shape: a body is parsed as a message whose own
    headers come from the request. Fields are decoded as text and a part with a
    filename is kept verbatim, base64-encoded so the record survives the JSON
    round trip a test reads it through - a fixture that replaced the bytes with
    a filename could not tell a real upload from a form that merely named a
    document.

    Never raises: a body it cannot read yields empty collections, because a
    vendor still owes the browser a response.
    """
    import base64
    from email import policy
    from email.parser import BytesParser

    fields: dict[str, str] = {}
    files: dict[str, Any] = {}
    try:
        envelope = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
        message = BytesParser(policy=policy.default).parsebytes(envelope + body)
        if not message.is_multipart():
            return fields, files
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            payload = part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if filename is None:
                fields[str(name)] = payload.decode("utf-8", errors="replace")
            else:
                files[str(name)] = {
                    "filename": str(filename),
                    "size": len(payload),
                    "content_b64": base64.b64encode(payload).decode("ascii"),
                }
    except Exception:
        return {}, {}
    return fields, files


class _Handler(BaseHTTPRequestHandler):
    server_version = "FakeATS/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet by default; the browser suite fails on its own assertions, not
        # on server log volume.
        if getattr(self.server, "verbose", False):
            super().log_message(fmt, *args)

    def _send(self, status: int, content_type: str, body: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _form(self) -> dict[str, str]:
        """The posted form fields, so the walls can actually check a value."""
        from urllib.parse import parse_qs

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        return {key: values[0] for key, values in parse_qs(raw).items()}

    def _accounts_exist(self) -> bool:
        """Whether this server has already been given an account.

        One candidate, one fake install: the state is server-wide, which is
        what makes "the wall is gone after the account was created" a real
        observation rather than a cookie the test forgot to send.
        """
        return bool(getattr(self.server, "accounts_created", False))

    def _signed_up(self) -> bool:
        """Whether this server has been given an account by the candidate.

        Its own flag, separate from `accounts_created`: the two walls are
        different fixtures for different flows, and one candidate finishing one
        of them must not silently open the other.
        """
        return bool(getattr(self.server, "signup_complete", False))

    def _raw_body(self) -> str:
        """The request body as text, undecodable bytes and all.

        A form carrying a file is multipart, which `parse_qs` cannot read as
        fields; the raw bytes are what a test needs to prove a value reached
        the vendor, so they are kept alongside the parsed attempt.
        """
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length).decode("utf-8", errors="replace")

    def _record_submission(self) -> None:
        """Keep what a `/submit` post actually carried.

        The confirmation page proves the vendor answered; this proves the
        *values* reached it, which is the only evidence that the click sent
        the filled form rather than an empty one. Never raises: an
        unparseable body must still get the vendor's own response.
        """
        from urllib.parse import parse_qsl

        raw = self._raw_body()
        try:
            fields = dict(parse_qsl(raw, keep_blank_values=True))
        except Exception:
            fields = {}
        self.server.submissions.append({"fields": fields, "raw": raw})  # type: ignore[attr-defined]

    def _raw_bytes(self) -> bytes:
        """The request body as bytes, exactly as it arrived.

        A multipart body carries the uploaded document itself, so decoding it
        as text would replace bytes with replacement characters and a test
        could never tell a real upload from a filename. Reads the body once:
        a second read would block on a socket nothing is going to write to.
        """
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length)

    def _record_request(self, endpoint: str) -> tuple[dict[str, str], dict[str, Any]]:
        """Keep what this endpoint actually received, and hand it back.

        Unlike `_record_submission` - which answers the committed `/submit`
        fixture and keeps its shape - this parses a multipart body properly,
        because a form that uploads a document sends one and `parse_qsl` reads
        the envelope as a query string. Fields and files are recorded
        separately, and a file keeps its bytes verbatim (base64, so the record
        survives the JSON round trip a test reads it through).
        """
        raw = self._raw_bytes()
        content_type = self.headers.get("Content-Type") or ""
        if content_type.split(";", 1)[0].strip().lower() == "multipart/form-data":
            fields, files = _parse_multipart(content_type, raw)
        else:
            from urllib.parse import parse_qsl

            try:
                fields = dict(parse_qsl(raw.decode("utf-8"), keep_blank_values=True))
            except Exception:
                fields = {}
            files = {}
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "path": endpoint,
                "fields": fields,
                "files": files,
                "size": len(raw),
            }
        )
        return fields, files

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/matrix/"):
            from tests.fake_ats.matrix import SCENARIOS, page

            parts = path.split("/")
            if len(parts) == 4 and parts[2] in PLATFORMS and parts[3] in SCENARIOS:
                self._send(200, "text/html; charset=utf-8", page(parts[2], parts[3]))
                return
        if path == "/account-required" and self._accounts_exist():
            self._send(200, *_PAGES["/step/2"])
            return
        if path == "/broken/apply":
            self._send(503, *_PAGES["/error"])
            return
        if path == "/signup" and self._signed_up():
            # The wall is gone once the account exists, so a GET after the
            # candidate's own click answers with the form behind it rather than
            # asking for a password they have already chosen.
            self._send(200, *_PAGES["/fields"])
            return
        if path == "/recorded-events":
            # The observability surface for the field-coverage fixtures: what
            # this server was actually sent, per endpoint, with a file part's
            # bytes kept verbatim. Separate from `/recorded-submissions` so the
            # committed suites' view of their own fixtures is untouched.
            self._send(
                200,
                "application/json; charset=utf-8",
                json.dumps(
                    {
                        "requests": list(getattr(self.server, "requests", [])),
                        "accounts": list(getattr(self.server, "accounts", [])),
                        "codes": list(getattr(self.server, "codes", [])),
                    }
                ),
            )
            return
        if path == "/recorded-submissions":
            # Not a vendor endpoint: the observability surface a test reads to
            # check that a click carried the filled values, rather than that a
            # page merely *looked* finished afterwards.
            self._send(
                200,
                "application/json; charset=utf-8",
                json.dumps(list(getattr(self.server, "submissions", []))),
            )
            return
        page = _PAGES.get(path)
        if page is None:
            self._send(404, "text/html; charset=utf-8", "<h1>Not found</h1>")
            return
        self._send(200, page[0], page[1])

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        vendor = path.strip("/").split("/")
        if len(vendor) == 2 and vendor[0] in PLATFORMS and vendor[1] == "submit":
            self._record_submission()
            self._send(200, *_PAGES[f"/{vendor[0]}/submitted"])
            return
        if path == "/step/2":
            self._form()
            self._send(200, *_PAGES["/step/2"])
            return
        if path == "/otp/verify":
            posted = self._form()
            if posted.get("otp", "").strip() == FAKE_OTP:
                self._send(200, *_PAGES["/step/2"])
            else:
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    _otp_page("That code was not accepted. Try again."),
                )
            return
        if path == "/login":
            posted = self._form()
            if posted.get("password", "") == FAKE_ACCOUNT_PASSWORD:
                self._send(200, *_PAGES["/step/2"])
            else:
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    _login_page("Wrong email or password."),
                )
            return
        if path == "/account/created":
            self._form()
            self.server.accounts_created = True  # type: ignore[attr-defined]
            self._send(200, *_PAGES["/step/2"])
            return
        if path == "/submit":
            self._record_submission()
            self._send(200, *_PAGES["/done"])
            return
        if path == "/silent/submit":
            self._record_submission()
            self._send(200, *_PAGES["/silent/received"])
            return
        if path == "/fields/2":
            # Advancing the first step of the field-coverage form. Recorded,
            # so a test can read what the vendor received before the candidate
            # ever reached the submit button.
            self._record_request(path)
            self._send(200, *_PAGES["/fields/2"])
            return
        if path == "/fields/submit":
            self._record_request(path)
            self._send(200, *_PAGES["/fields/received"])
            return
        if path == "/fields/unknown/submit":
            # The form carrying the unanswerable question is posted by the
            # candidate, not by a run, so what matters is only that the vendor
            # receives what they typed.
            self._record_request(path)
            self._send(200, *_PAGES["/fields/received"])
            return
        if path == "/fields/otp/verify":
            fields, _files = self._record_request(path)
            if fields.get("otp", "").strip() == FAKE_OTP:
                self.server.codes.append(FAKE_OTP)  # type: ignore[attr-defined]
                self._send(200, *_PAGES["/fields"])
            else:
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    _fields_otp_page("That code was not accepted. Try again."),
                )
            return
        if path == "/signup/create":
            fields, _files = self._record_request(path)
            # The username is recorded and the password is not, ever: the
            # fixture's own record of the account has to be safe to assert on,
            # which is the same rule the system follows with a credential.
            self.server.accounts.append(  # type: ignore[attr-defined]
                {"username": fields.get("username", "")}
            )
            self.server.signup_complete = True  # type: ignore[attr-defined]
            self._send(200, *_PAGES["/fields"])
            return
        if path == "/invalid/check":
            fields, _files = self._record_request(path)
            if fields.get("applicant_email") == ACCEPTED_APPLICANT_EMAIL:
                self._send(200, *_PAGES["/invalid/received"])
                return
            # The vendor's refusal: the form again, with its own words above
            # it and the values the candidate already sent still in it, so
            # only the refused field has to be corrected. Nothing here
            # matches a confirmation marker, so a rejected submission can
            # never be mistaken for one.
            self._send(
                200,
                "text/html; charset=utf-8",
                _invalid_page(
                    "We could not accept that address: Example Industries accepts "
                    "applications at candidate@example.com only.",
                    fields,
                ),
            )
            return
        self._send(404, "text/html; charset=utf-8", "<h1>Not found</h1>")


def port_of(base_url: str) -> int:
    """The loopback port a served fake ATS actually bound.

    `serve_fake_ats` picks its own port by default, so a caller that has to
    name that port somewhere else - the browser's egress allow-list, most
    often - reads it back off the URL rather than trusting a constant.
    """
    from urllib.parse import urlparse

    parsed = urlparse(base_url)
    if parsed.port is None:
        raise ValueError(f"{base_url!r} carries no port")
    return parsed.port


@contextlib.contextmanager
def serve_fake_ats(
    port: int = 0, *, verbose: bool = False, host: str = "127.0.0.1"
) -> Iterator[str]:
    """Run the fake ATS on a background thread for the duration of the block.

    `port=0` asks the OS for a free loopback port and the yielded URL carries
    the port that was really bound. The bind is the only point at which a port
    is claimed, and the claim lasts until teardown, which is what makes two
    test processes unable to take each other's port: there is no window
    between choosing a port and holding it, so nothing can be stolen in
    between. An explicit `port` is still honoured, for the callers that must
    publish a known one (`make fake-ats`, the e2e web server) - and a fixed
    port is exactly as collision-prone as any other.
    """
    import threading

    server = ThreadingHTTPServer((host, port), _Handler)
    server.verbose = verbose  # type: ignore[attr-defined]
    server.accounts_created = False  # type: ignore[attr-defined]
    #: Every form a submit endpoint was actually sent, in order. The
    #: confirmation page says the vendor answered; this says what it answered
    #: *to*, which is what makes a real submission distinguishable from a real
    #: click on a page that happened to look finished.
    server.submissions = []  # type: ignore[attr-defined]
    #: Every post the field-coverage endpoints received, parsed: fields by
    #: name, and a file part's bytes verbatim. A submission record above cannot
    #: carry a document - a multipart body is an envelope, not a query string -
    #: so this is where an upload is actually proved.
    server.requests = []  # type: ignore[attr-defined]
    #: Accounts the candidate created by hand on `/signup`. Usernames only.
    server.accounts = []  # type: ignore[attr-defined]
    #: One-time codes this server accepted on `/fields/otp/verify`.
    server.codes = []  # type: ignore[attr-defined]
    #: Whether the `/signup` account exists yet, which is what takes that wall
    #: down. Its own flag, kept apart from `accounts_created`.
    server.signup_complete = False  # type: ignore[attr-defined]
    bound_port = int(server.server_address[1])
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{bound_port}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local fake ATS server")
    parser.add_argument("--port", type=int, default=8931)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    with serve_fake_ats(args.port, verbose=args.verbose, host=args.host):
        print(f"fake ATS on http://127.0.0.1:{args.port}", flush=True)
        try:
            import time

            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print("stopped", flush=True)


if __name__ == "__main__":
    main()


__all__ = [
    "ACCEPTED_APPLICANT_EMAIL",
    "BLOCKED_APPLICANT_EMAIL",
    "FAKE_ACCOUNT_PASSWORD",
    "FAKE_OTP",
    "FIELDS_STEP_ONE_FIELDS",
    "FIELDS_STEP_TWO_FIELDS",
    "STEP_ONE_FIELDS",
    "STEP_TWO_FIELDS",
    "UNKNOWN_QUESTION_FIELDS",
    "main",
    "port_of",
    "serve_fake_ats",
]
