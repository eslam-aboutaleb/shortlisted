"""The deterministic fuzzy tier of the answer path (plan 26).

This tier is what stands between a question and the answer bank, so the
property that matters is discrimination: a question the candidate has
already answered must match, and a question that merely shares a word
with it must not. Both directions are pinned here with the score each
one produced, because a tier whose scores nobody has looked at is a
tier nobody can audit - and a wrong reuse reaches an employer looking
like the candidate's own words.
"""

from __future__ import annotations

import pytest

from app.domain.application_answer.matching import (
    FUZZY_EXACT_MIN,
    FUZZY_NEAR_MIN,
    FieldKindPreference,
    FuzzyTier,
    TokenSortScorer,
)
from app.domain.common.errors import PermanentError
from app.domain.ports import FieldKind

pytestmark = pytest.mark.unit

#: The label a banked answer was recorded under, and the questions asked
#: against it. `_NEAR` is the same question with words dropped, `_SHARES_A_WORD`
#: is a different question about the same technology, and `_UNRELATED` shares
#: nothing at all.
_LABEL = "How many years of Python?"
_NEAR = "Years of Python?"
_SHARES_A_WORD = "Which Python version do you use?"
_UNRELATED = "What is your notice period?"


@pytest.fixture
def scorer() -> TokenSortScorer:
    return TokenSortScorer()


@pytest.fixture
def tier() -> FuzzyTier:
    return FuzzyTier()


class TestTokenSortScorer:
    def test_word_order_does_not_decide_the_score(
        self, scorer: TokenSortScorer
    ) -> None:
        """Sorting the tokens is the whole point: "years of Python" and
        "Python years of" are one question, and a scorer that ranked them
        differently would let phrasing alone decide whether an answer is
        reused or regenerated."""
        assert scorer.score("years of Python", "Python years of") == pytest.approx(
            100.0
        )

    def test_a_question_and_its_typo_are_the_same_question(
        self, scorer: TokenSortScorer
    ) -> None:
        score = scorer.score(
            "Why do you want to work in software development?",
            "Why do you want to work in software developement?",
        )
        assert score == pytest.approx(98.95, abs=0.01)
        assert score >= FUZZY_EXACT_MIN

    def test_a_near_question_matches_and_an_unrelated_one_does_not(
        self, scorer: TokenSortScorer
    ) -> None:
        """The discrimination the tier exists for, in both directions.

        A question with the words dropped is the same question and scores
        in the near band; a question that shares only the word "Python" is
        a different question and scores far below it.
        """
        near = scorer.score(_NEAR, _LABEL)
        unrelated = scorer.score(_UNRELATED, _LABEL)
        shares_a_word = scorer.score(_SHARES_A_WORD, _LABEL)
        assert near == pytest.approx(76.92, abs=0.01)
        assert near >= FUZZY_NEAR_MIN
        assert shares_a_word == pytest.approx(43.64, abs=0.01)
        assert unrelated == pytest.approx(36.0, abs=0.01)
        assert shares_a_word < FUZZY_NEAR_MIN
        assert unrelated < FUZZY_NEAR_MIN

    def test_java_is_not_javascript(self, scorer: TokenSortScorer) -> None:
        """The whole-word boundary, the same one plan 25 fixed in the
        keyword rules: "java" is a token of neither the label nor the
        question, and the characters that do overlap are not enough to
        reach the near band."""
        score = scorer.score("java", "JavaScript")
        assert score == pytest.approx(57.14, abs=0.01)
        assert score < FUZZY_NEAR_MIN

    def test_a_blank_side_scores_zero(self, scorer: TokenSortScorer) -> None:
        assert scorer.score("", _LABEL) == 0.0
        assert scorer.score(_LABEL, "") == 0.0

    def test_the_same_pair_always_scores_the_same(
        self, scorer: TokenSortScorer
    ) -> None:
        assert scorer.score(_NEAR, _LABEL) == scorer.score(_NEAR, _LABEL)

    def test_best_score_takes_the_highest_scoring_label(
        self, scorer: TokenSortScorer
    ) -> None:
        assert scorer.best_score(_NEAR, ["Years of Go?", _LABEL, "Years of Rust?"]) == (
            pytest.approx(76.92, abs=0.01)
        )

    def test_best_score_with_one_label_is_that_labels_score(
        self, scorer: TokenSortScorer
    ) -> None:
        assert scorer.best_score(_NEAR, [_LABEL]) == scorer.score(_NEAR, _LABEL)

    def test_best_score_with_no_labels_is_zero(self, scorer: TokenSortScorer) -> None:
        assert scorer.best_score(_NEAR, []) == 0.0


class TestFieldKindPreference:
    def test_free_text_and_choice_kinds_are_preferred(self) -> None:
        preference = FieldKindPreference()
        assert preference.for_kind(FieldKind.TEXTAREA) == 6.0
        assert preference.for_kind(FieldKind.SELECT) == 5.0
        assert preference.for_kind(FieldKind.TEXT) == 4.0

    def test_structured_kinds_and_unknown_earn_nothing(self) -> None:
        preference = FieldKindPreference()
        for kind in (
            FieldKind.EMAIL,
            FieldKind.PHONE,
            FieldKind.URL,
            FieldKind.DATE,
            FieldKind.FILE,
            FieldKind.UNKNOWN,
        ):
            assert preference.for_kind(kind) == 0.0, kind

    def test_an_unlisted_kind_earns_nothing(self) -> None:
        preference = FieldKindPreference(bonuses={FieldKind.TEXTAREA: 10.0})
        assert preference.for_kind(FieldKind.TEXTAREA) == 10.0
        assert preference.for_kind(FieldKind.TEXT) == 0.0


class TestFuzzyTier:
    def test_an_exact_match_needs_no_adaptation(self, tier: FuzzyTier) -> None:
        result = tier.evaluate(92.54)
        assert result is not None
        assert result.score == pytest.approx(92.54, abs=0.01)
        assert result.raw_score == pytest.approx(92.54, abs=0.01)
        assert result.adapted is False

    def test_a_near_match_is_flagged_for_adaptation(self, tier: FuzzyTier) -> None:
        result = tier.evaluate(76.92)
        assert result is not None
        assert result.score == pytest.approx(76.92, abs=0.01)
        assert result.adapted is True

    def test_below_the_near_band_is_no_match(self, tier: FuzzyTier) -> None:
        assert tier.evaluate(74.99) is None
        assert tier.evaluate(0.0) is None
        assert tier.evaluate(scorer_score(_SHARES_A_WORD, _LABEL)) is None

    def test_a_field_kind_bonus_can_lift_a_near_miss(self, tier: FuzzyTier) -> None:
        """A same-shape record is evidence about the question too, and the
        tier says so: a score the near band would refuse becomes a match,
        still flagged for adaptation because the questions are not the same."""
        below = scorer_score("Python years of experience", _LABEL)
        assert below == pytest.approx(68.0, abs=0.01)
        assert tier.evaluate(below) is None
        lifted = tier.evaluate(below, bonus=10.0)
        assert lifted is not None
        assert lifted.score == pytest.approx(78.0, abs=0.01)
        assert lifted.raw_score == pytest.approx(68.0, abs=0.01)
        assert lifted.adapted is True

    def test_a_bonus_cannot_talk_a_near_match_into_an_exact_one(
        self, tier: FuzzyTier
    ) -> None:
        """Adaptation is decided on the raw similarity, never on the
        bonus: the bonus is evidence about the shape of the record, not
        about how alike the two questions are."""
        result = tier.evaluate(88.0, bonus=6.0)
        assert result is not None
        assert result.score == pytest.approx(94.0, abs=0.01)
        assert result.raw_score == pytest.approx(88.0, abs=0.01)
        assert result.adapted is True

    def test_the_score_is_capped(self, tier: FuzzyTier) -> None:
        assert tier.evaluate(99.0, bonus=6.0).score == pytest.approx(100.0)

    def test_a_flagged_match_stays_flagged(self, tier: FuzzyTier) -> None:
        result = tier.evaluate(100.0, adapted=True)
        assert result is not None
        assert result.adapted is True

    def test_the_thresholds_are_configurable(self) -> None:
        strict = FuzzyTier(near_min=95.0, exact_min=98.0)
        assert strict.evaluate(76.92) is None
        loose = FuzzyTier(near_min=60.0, exact_min=70.0)
        assert loose.evaluate(76.92).adapted is False

    def test_thresholds_outside_the_score_range_are_refused(self) -> None:
        with pytest.raises(PermanentError):
            FuzzyTier(near_min=101.0)
        with pytest.raises(PermanentError):
            FuzzyTier(exact_min=-1.0)
        with pytest.raises(PermanentError):
            FuzzyTier(near_min=95.0, exact_min=90.0)


def scorer_score(left: str, right: str) -> float:
    """The raw token-sort score of one pair, for the cases above it."""
    return TokenSortScorer().score(left, right)
