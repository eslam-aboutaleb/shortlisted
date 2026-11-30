"""Synthetic provider-shaped pages. These certify fixtures, never live portals."""

import html

SCENARIOS = (
    "simple",
    "multi-step",
    "file-upload",
    "dynamic-fields",
    "missing-required",
    "login",
    "otp",
    "captcha",
    "ambiguous-submit",
    "success",
)


def page(provider: str, scenario: str) -> str:
    if scenario == "login":
        body = '<label for="password">Account password</label><input id="password" type="password">'
    elif scenario == "otp":
        body = (
            '<label for="otp">Verification code</label>'
            '<input id="otp" autocomplete="one-time-code">'
        )
    elif scenario == "captcha":
        # A visible challenge is a widget a person has to solve: an anchored
        # reCAPTCHA frame that is neither the invisible variant nor the bframe
        # challenge frame. A bare <div id="captcha"> is the invisible badge,
        # which the detector rightly treats as no stop at all.
        body = (
            '<div class="g-recaptcha" data-sitekey="test-site-key" data-size="normal">'
            '<iframe src="https://www.google.com/recaptcha/api2/anchor?k=test-site-key"'
            ' width="304" height="78" title="reCAPTCHA"></iframe>'
            "</div>"
        )
    elif scenario == "ambiguous-submit":
        body = (
            '<form action="/silent/submit" method="post">'
            '<button type="submit">Submit Application</button></form>'
        )
    elif scenario == "success":
        body = (
            f'<form action="/{provider}/submit" method="post"><label for="name">Name'
            f'</label><input id="name" name="name">'
            f'<button type="submit">Submit Application</button></form>'
        )
    elif scenario == "file-upload":
        body = (
            '<form method="post" enctype="multipart/form-data" action="/fields/submit">'
            '<label for="resume">Resume</label>'
            '<input id="resume" name="resume" type="file" required>'
            '<button type="submit">Continue</button></form>'
        )
    elif scenario == "multi-step":
        body = (
            '<form action="/fields/2"><label for="first_name">First name</label>'
            '<input id="first_name" name="first_name" required><button type="submit">Next'
            "</button></form>"
        )
    else:
        prefix = html.escape(provider)
        body = (
            f'<form><label for="{prefix}_legal">Name</label>'
            f'<input id="{prefix}_legal" name="legal_name" required>'
            f'<label for="{prefix}_preferred">Name</label>'
            f'<input id="{prefix}_preferred" name="preferred_name">'
            f'<label for="consent">Required consent</label>'
            f'<input id="consent" name="consent" type="checkbox" required></form>'
        )
        if scenario == "dynamic-fields":
            body += (
                "<script>const label=document.createElement('label');"
                "label.htmlFor='dynamic';label.textContent='Portfolio';"
                "const input=document.createElement('input');"
                "input.id='dynamic';input.name='portfolio';"
                "document.querySelector('form').append(label,input);</script>"
            )
    return (
        f'<!doctype html><html lang="en"><head><title>{html.escape(provider)} fixture'
        f'</title></head><body><main data-provider="{html.escape(provider)}">'
        f"<h1>Fixture application</h1>{body}</main></body></html>"
    )
