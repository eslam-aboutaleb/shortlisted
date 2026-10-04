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

Run standalone with `make fake-ats`; Playwright starts it via the `webServer`
block in `playwright.config.ts`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from collections.abc import Iterator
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
#: "resumes" with the wrong code proves nothing.
FAKE_OTP = "482913"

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
#: account is the candidate's to create, which is why the run pauses with a
#: plan. `POST /account/created` is the only way past it, and once it
#: succeeds the wall is gone for good.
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

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/account-required" and self._accounts_exist():
            self._send(200, *_PAGES["/step/2"])
            return
        if path == "/broken/apply":
            self._send(503, *_PAGES["/error"])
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
def serve_fake_ats(port: int = 0, *, verbose: bool = False) -> Iterator[str]:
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

    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.verbose = verbose  # type: ignore[attr-defined]
    server.accounts_created = False  # type: ignore[attr-defined]
    #: Every form a submit endpoint was actually sent, in order. The
    #: confirmation page says the vendor answered; this says what it answered
    #: *to*, which is what makes a real submission distinguishable from a real
    #: click on a page that happened to look finished.
    server.submissions = []  # type: ignore[attr-defined]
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
    args = parser.parse_args()
    with serve_fake_ats(args.port, verbose=args.verbose):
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
    "FAKE_ACCOUNT_PASSWORD",
    "FAKE_OTP",
    "STEP_ONE_FIELDS",
    "STEP_TWO_FIELDS",
    "main",
    "port_of",
    "serve_fake_ats",
]
