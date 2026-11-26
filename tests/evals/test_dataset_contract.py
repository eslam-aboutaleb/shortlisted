"""The dataset contract (spec §63, eng. spec §40-41).

A dataset that no test reads is not a deliverable, so this module
is the one that enforces it. It checks three things the individual
behaviour tests cannot check about themselves:

* **Coverage both ways.** Every behaviour in `REQUIRED_BEHAVIOURS`
  has a dataset file, and every JSON file in `datasets/` is a
  behaviour in that list. An orphan file and an uncovered behaviour
  both fail.
* **Loaded, not just present.** Every behaviour's test module is
  imported and must have loaded its dataset at import time, with
  the same example ids the file declares. Delete the load, empty
  the file, or delete the module and this fails - which is why an
  empty dataset is a red test, not a green one.
* **Synthetic data only** (eng. spec §67). The datasets must carry
  no real candidate: every email uses a reserved domain, no
  phone-shaped digit run appears, and no non-reserved URL host
  (a real LinkedIn profile is exactly the kind of leak this
  forbids).
"""

from __future__ import annotations

import importlib
import json
import re
from types import ModuleType

import pytest

from .support import (
    DATASET_MODULES,
    DATASETS_DIR,
    MIN_EXAMPLES,
    REQUIRED_BEHAVIOURS,
    RESERVED_EMAIL_DOMAINS,
    dataset_files_on_disk,
    load_dataset,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

#: An email address anywhere in the datasets. The domain group is
#: checked against `RESERVED_EMAIL_DOMAINS`.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")

#: A phone number. Three shapes, each needing nine digits or more,
#: so that a salary figure - which is always shorter than that, or
#: always carries a decimal point - is not mistaken for one.
_PHONE_RE = re.compile(
    r"(?<![\d.,])"
    r"(?:"
    r"\+\d[\d\s().-]{7,}\d"  # +1 555 010 9999
    r"|\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}"  # (555) 010-9999, 555-010-9999
    r"|\d{9,}"  # a bare long digit run
    r")"
    r"(?![\d.,])"
)

#: A URL host anywhere in the datasets.
_URL_RE = re.compile(r"https?://([A-Za-z0-9.-]+)")


def _import_behaviour_module(module_name: str) -> ModuleType:
    """Import the test module that is supposed to read a dataset."""
    return importlib.import_module(f"{__package__}.{module_name.removesuffix('.py')}")


_DATASET_TEXTS: tuple[tuple[str, str], ...] = tuple(
    (path.name, path.read_text(encoding="utf-8")) for path in dataset_files_on_disk()
)
_DATASET_IDS = [name for name, _text in _DATASET_TEXTS]


class TestCoverage:
    def test_the_datasets_directory_exists_and_is_not_empty(self) -> None:
        assert DATASETS_DIR.is_dir(), DATASETS_DIR
        assert dataset_files_on_disk(), "no dataset files were found"

    def test_every_behaviour_has_exactly_one_dataset_file(self) -> None:
        on_disk = {path.name for path in dataset_files_on_disk()}
        expected = {f"{behaviour}.json" for behaviour in REQUIRED_BEHAVIOURS}
        assert on_disk == expected, (
            "datasets/ is out of sync with REQUIRED_BEHAVIOURS; "
            f"missing={sorted(expected - on_disk)} unexpected={sorted(on_disk - expected)}"
        )

    def test_every_dataset_file_declares_its_behaviour(self) -> None:
        for path in dataset_files_on_disk():
            payload = json.loads(path.read_text(encoding="utf-8"))
            assert payload["behaviour"] == path.stem, path.name

    def test_every_behaviour_declares_the_module_that_reads_it(self) -> None:
        assert set(DATASET_MODULES) == set(REQUIRED_BEHAVIOURS)

    @pytest.mark.parametrize("behaviour", REQUIRED_BEHAVIOURS)
    def test_every_behaviour_has_a_dataset_with_enough_examples(
        self, behaviour: str
    ) -> None:
        dataset = load_dataset(behaviour)
        assert len(dataset.examples) >= MIN_EXAMPLES, (
            f"{behaviour}: {len(dataset.examples)} example(s), "
            f"a regression suite needs at least {MIN_EXAMPLES}"
        )

    @pytest.mark.parametrize("behaviour", REQUIRED_BEHAVIOURS)
    def test_example_ids_are_unique_within_a_dataset(self, behaviour: str) -> None:
        ids = [example.id for example in load_dataset(behaviour).examples]
        assert len(ids) == len(set(ids)), behaviour


class TestDatasetsAreActuallyRead:
    @pytest.mark.parametrize("behaviour", REQUIRED_BEHAVIOURS)
    def test_the_behaviour_test_module_loaded_its_dataset(self, behaviour: str) -> None:
        module_name = DATASET_MODULES[behaviour]
        module = _import_behaviour_module(module_name)
        assert getattr(module, "BEHAVIOUR", None) == behaviour, (
            f"{module_name} must declare BEHAVIOUR = {behaviour!r}"
        )
        assert getattr(module, "loaded_behaviour", None) == behaviour, (
            f"{module_name} must load its dataset at import time and publish "
            "'loaded_behaviour'; a dataset nothing loads is not a deliverable"
        )
        dataset = module.dataset
        assert dataset.behaviour == behaviour
        assert len(dataset.examples) >= MIN_EXAMPLES

    @pytest.mark.parametrize("behaviour", REQUIRED_BEHAVIOURS)
    def test_the_behaviour_test_uses_every_example_in_the_file(
        self, behaviour: str
    ) -> None:
        module = _import_behaviour_module(DATASET_MODULES[behaviour])
        from_file = [example.id for example in load_dataset(behaviour).examples]
        assert [example.id for example in module.dataset.examples] == from_file, (
            f"{behaviour}: the test module reads a different set of examples "
            "than the dataset file declares"
        )


class TestSyntheticDataOnly:
    """eng. spec §67: eval datasets never contain real CV data."""

    @pytest.mark.parametrize(("filename", "text"), _DATASET_TEXTS, ids=_DATASET_IDS)
    def test_no_real_contact_details(self, filename: str, text: str) -> None:
        for domain in _EMAIL_RE.findall(text):
            assert domain.casefold() in RESERVED_EMAIL_DOMAINS, (
                f"{filename}: {domain!r} is not a reserved example domain; "
                "eval datasets must never carry a real contact address"
            )
        for candidate in _PHONE_RE.findall(text):
            pytest.fail(
                f"{filename}: {candidate!r} looks like a phone number; "
                "eval datasets must never carry real contact details"
            )

    @pytest.mark.parametrize(("filename", "text"), _DATASET_TEXTS, ids=_DATASET_IDS)
    def test_no_real_urls(self, filename: str, text: str) -> None:
        for host in _URL_RE.findall(text):
            assert host.casefold() in RESERVED_EMAIL_DOMAINS, (
                f"{filename}: {host!r} is not a reserved example host; "
                "a real profile URL would identify a real candidate"
            )
