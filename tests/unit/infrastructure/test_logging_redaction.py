"""Secret redaction in logs (spec §31).

`Redactor` is the last thing between a credential and a log file, an LLM prompt
or a screenshot, so what is pinned here is that a known secret does not survive.
The module docstring asserts `tests/unit/infrastructure/test_logging_redaction.py`
exists and that a known secret never survives; this is that file.

Two independent rules, because they fail differently:

* **shape** - a string that *looks* like a provider key is redacted even without
  a field name, because a secret pasted into a message body has no field name;
* **name** - a field whose key says it is sensitive has its whole value dropped
  whatever the value looks like, because a short opaque value under `token`
  matches no shape.

The ordering matters and is asserted: the specific patterns run first so their
`name=[REDACTED]` markers are not themselves rewritten.
"""

from __future__ import annotations

import pytest

from app.infrastructure.observability.logging_setup import (
    REDACTION_PLACEHOLDER,
    SENSITIVE_FIELDS,
    Redactor,
    configure_logging,
)

pytestmark = pytest.mark.unit

#: A real-shaped key, not a random string: the point is that its *shape* is what
#: triggers redaction.
FAKE_OPENAI_KEY = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
FAKE_GITHUB_TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
FAKE_AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
FAKE_JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N"


@pytest.fixture
def redactor() -> Redactor:
    return Redactor()


class TestShapeBasedRedaction:
    def test_an_openai_style_key_is_redacted(self, redactor: Redactor) -> None:
        """A key pasted into a message body has no field name, so the shape is
        the only thing that can catch it."""
        text = f"calling the provider with {FAKE_OPENAI_KEY} now"

        assert FAKE_OPENAI_KEY not in redactor.text(text)
        assert REDACTION_PLACEHOLDER in redactor.text(text)

    def test_a_github_token_is_redacted(self, redactor: Redactor) -> None:
        assert FAKE_GITHUB_TOKEN not in redactor.text(f"token {FAKE_GITHUB_TOKEN}")

    def test_an_aws_access_key_id_is_redacted(self, redactor: Redactor) -> None:
        assert FAKE_AWS_KEY not in redactor.text(f"aws key {FAKE_AWS_KEY}")

    def test_a_jwt_is_redacted(self, redactor: Redactor) -> None:
        assert FAKE_JWT not in redactor.text(f"auth {FAKE_JWT}")

    def test_an_email_address_is_redacted(self, redactor: Redactor) -> None:
        """An email in a log line is PII the candidate never asked to publish."""
        assert "eslam@example.test" not in redactor.text("sent to eslam@example.test")

    def test_a_bearer_header_is_redacted(self, redactor: Redactor) -> None:
        text = redactor.text("Authorization: Bearer abcdef123456")

        assert "abcdef123456" not in text

    def test_a_password_assignment_is_redacted(self, redactor: Redactor) -> None:
        assert "hunter2hunter2" not in redactor.text("password=hunter2hunter2")

    def test_ordinary_text_survives_untouched(self, redactor: Redactor) -> None:
        """Redaction that eats everything is as broken as none at all."""
        text = "candidate applied to Backend Engineer at Acme Corp"

        assert redactor.text(text) == text

    def test_an_empty_string_is_returned_as_is(self, redactor: Redactor) -> None:
        assert redactor.text("") == ""


class TestFieldNameBasedRedaction:
    def test_a_sensitive_field_is_dropped_whatever_its_value(
        self, redactor: Redactor
    ) -> None:
        """A short opaque value under `token` matches no shape, so the name is
        the only thing that can catch it."""
        assert redactor.value("token", "abc123") == REDACTION_PLACEHOLDER
        assert redactor.value("master_key", "abc123") == REDACTION_PLACEHOLDER
        assert redactor.value("session_id", "abc123") == REDACTION_PLACEHOLDER

    def test_the_field_name_match_is_case_insensitive(self, redactor: Redactor) -> None:
        assert redactor.value("Authorization", "Bearer x") == REDACTION_PLACEHOLDER

    def test_a_harmless_field_keeps_its_value(self, redactor: Redactor) -> None:
        assert redactor.value("job_id", "job-1") == "job-1"

    def test_a_string_under_a_harmless_name_is_still_shape_checked(
        self, redactor: Redactor
    ) -> None:
        assert FAKE_OPENAI_KEY not in redactor.value("note", FAKE_OPENAI_KEY)

    def test_a_number_passes_through(self, redactor: Redactor) -> None:
        assert redactor.value("attempt", 3) == 3

    def test_none_passes_through(self, redactor: Redactor) -> None:
        assert redactor.value("note", None) is None

    def test_a_nested_mapping_is_redacted(self, redactor: Redactor) -> None:
        result = redactor.value(
            "payload", {"api_key": "sk-abcdefghijklmnopqrstuv", "job_id": "job-1"}
        )

        assert result["api_key"] == REDACTION_PLACEHOLDER
        assert result["job_id"] == "job-1"

    def test_a_list_is_redacted_element_by_element(self, redactor: Redactor) -> None:
        result = redactor.value("notes", [FAKE_OPENAI_KEY, "plain text"])

        assert FAKE_OPENAI_KEY not in str(result)
        assert "plain text" in str(result)

    def test_a_mapping_is_redacted_key_by_key(self, redactor: Redactor) -> None:
        result = redactor.mapping({"email": "eslam@example.test", "job_id": "job-1"})

        assert result["email"] == REDACTION_PLACEHOLDER
        assert result["job_id"] == "job-1"


class TestMessages:
    def test_a_message_object_is_redacted(self, redactor: Redactor) -> None:
        """`LLMMessage` is a dataclass, so it has no `model_dump`; the redactor
        falls back to stringifying it. What matters is the security property, not
        the shape: the key must not survive."""
        from app.domain.ports import LLMMessage

        messages = redactor.messages(
            [LLMMessage(role="user", content=f"my key is {FAKE_OPENAI_KEY}")]
        )

        assert FAKE_OPENAI_KEY not in str(messages[0])

    def test_a_message_dict_is_redacted(self, redactor: Redactor) -> None:
        messages = redactor.messages(
            [{"role": "user", "content": f"key {FAKE_OPENAI_KEY}"}]
        )

        assert FAKE_OPENAI_KEY not in messages[0]["content"]

    def test_a_bare_string_message_is_redacted(self, redactor: Redactor) -> None:
        messages = redactor.messages([f"key {FAKE_OPENAI_KEY}"])

        assert FAKE_OPENAI_KEY not in str(messages[0])

    def test_the_role_is_preserved(self, redactor: Redactor) -> None:
        messages = redactor.messages([{"role": "system", "content": "be helpful"}])

        assert messages[0]["role"] == "system"


class TestExtraPatterns:
    def test_an_extra_pattern_is_applied(self) -> None:
        redactor = Redactor(extra_patterns=[r"CANDIDATE-\d{4}"])

        result = redactor.text("ref CANDIDATE-1234")
        assert "CANDIDATE-1234" not in result
        assert REDACTION_PLACEHOLDER in result

    def test_an_extra_pattern_does_not_disable_the_defaults(self) -> None:
        redactor = Redactor(extra_patterns=[r"CANDIDATE-\d{4}"])

        assert FAKE_OPENAI_KEY not in redactor.text(FAKE_OPENAI_KEY)

    def test_an_extra_pattern_that_matches_nothing_leaves_text_alone(self) -> None:
        redactor = Redactor(extra_patterns=[r"NEVERMATCHES-\d+"])

        assert redactor.text("ordinary text") == "ordinary text"


class TestOrdering:
    def test_a_redaction_marker_is_not_itself_rewritten(
        self, redactor: Redactor
    ) -> None:
        """The specific patterns run first, so the `name=` marker they leave
        behind survives the later name-shaped patterns."""
        result = redactor.text(f"password={FAKE_OPENAI_KEY}")

        assert result.count(REDACTION_PLACEHOLDER) == 1

    def test_the_sensitive_field_set_covers_the_obvious_names(self) -> None:
        for name in ("api_key", "token", "password", "master_key", "authorization"):
            assert name in SENSITIVE_FIELDS


class TestConfigureLogging:
    def test_configuring_twice_is_harmless(self) -> None:
        """The app factory may build more than once in one process (tests, a
        reload); installing the pipeline again must not duplicate output."""
        configure_logging(level="INFO", fmt="json")
        configure_logging(level="INFO", fmt="json")

    def test_the_console_format_is_accepted(self) -> None:
        configure_logging(level="DEBUG", fmt="console")
