"""A local fake ATS, so browser tests need no internet and no vendor sandbox.

The markup deliberately mirrors the patterns real application forms use -
multi-step, a required file input, an accessible label per control, a select, a
checkbox group, and one question the system must *not* guess - because a fake
that is easier than reality proves nothing.

Platform-like pages (spec §62) live in the `greenhouse/`, `lever/`,
`workday/` and `ashby/` packages next to this module and are served
under `/<platform>/apply` and `/<platform>/submitted`, so the adapter
tests and the browser suite drive the same markup the unit tests parse.

Run standalone with `make fake-ats`; Playwright starts it via the `webServer`
block in `playwright.config.ts`.
"""

from __future__ import annotations

import argparse
import contextlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: Field ids the browser suite and the field mapper agree on.
STEP_ONE_FIELDS = ("first_name", "last_name", "email", "phone")
STEP_TWO_FIELDS = ("resume", "years_python", "employment_type", "sponsorship")

#: The platform fixtures served alongside the two-step form (spec §62).
PLATFORMS = ("greenhouse", "lever", "workday", "ashby")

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

      <label for="years_python">How many years of Python experience do you have?</label>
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

      <!-- Deliberately unlabelled and untyped: a field the extractor cannot
           resolve. The system must escalate this to the user, never guess. -->
      <label for="referral">How did you hear about us?</label>
      <input id="referral" name="referral" type="text" data-mystery="true">

      <label for="cover_note">Anything else we should know?</label>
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

_PAGE_OTP = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Verify</title></head>
<body>
<main>
  <h1>Enter your verification code</h1>
  <p>We sent a code to your email.</p>
  <label for="otp">Verification code</label>
  <input id="otp" name="otp" type="text" inputmode="numeric" autocomplete="one-time-code">
  <button type="button" id="verify">Verify</button>
</main>
</body>
</html>
"""

_PAGES: dict[str, tuple[str, str]] = {
    "/": ("text/html; charset=utf-8", _PAGE_ONE),
    "/step/2": ("text/html; charset=utf-8", _PAGE_TWO),
    "/otp": ("text/html; charset=utf-8", _PAGE_OTP),
    "/done": ("text/html; charset=utf-8", _PAGE_DONE),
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

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = self.path.split("?", 1)[0]
        page = _PAGES.get(path)
        if page is None:
            self._send(404, "text/html; charset=utf-8", "<h1>Not found</h1>")
            return
        self._send(200, page[0], page[1])

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = self.path.split("?", 1)[0]
        if path == "/step/2":
            self._send(200, *_PAGES["/step/2"])
            return
        if path == "/submit":
            length = int(self.headers.get("Content-Length") or 0)
            # Drain the body so the client sees a clean response.
            self.rfile.read(length)
            self._send(200, *_PAGES["/done"])
            return
        self._send(404, "text/html; charset=utf-8", "<h1>Not found</h1>")


@contextlib.contextmanager
def serve_fake_ats(port: int = 8931, *, verbose: bool = False) -> Iterator[str]:
    """Run the fake ATS on a background thread for the duration of the block."""
    import threading

    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.verbose = verbose  # type: ignore[attr-defined]
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{port}"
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


__all__ = ["main", "serve_fake_ats"]
