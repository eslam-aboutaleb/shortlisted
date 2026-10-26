"""Run actual dataset evaluations and publish deterministic category denominators."""

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def summarize(xml: str) -> dict:
    categories: dict[str, dict[str, int]] = {}
    for case in ET.fromstring(xml).iter("testcase"):
        category = case.attrib["classname"].split("test_")[-1].split(".")[0]
        counts = categories.setdefault(category, {"passed": 0, "total": 0})
        counts["total"] += 1
        if not any(case.find(tag) is not None for tag in ("failure", "error", "skipped")):
            counts["passed"] += 1
    return {
        "threshold": 1.0,
        "categories": categories,
        "passed": bool(categories) and all(c["passed"] == c["total"] for c in categories.values()),
    }


def main() -> int:
    output = ROOT / "var/evaluations"
    output.mkdir(parents=True, exist_ok=True)
    junit = output / "offline.junit.xml"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "pyproject.toml",
            "../tests/evals",
            "-m",
            "eval_offline",
            f"--junitxml={junit}",
            "-q",
        ],
        cwd=ROOT / "backend",
        check=False,
    )
    report = summarize(junit.read_text())
    (output / "offline.json").write_text(json.dumps(report, indent=2) + "\n")
    markdown = "# Offline quality gate\n\nPinned threshold: 100% per category. No paid provider calls.\n\n| Category | Passed | Total |\n| --- | --- | --- |\n"
    markdown += "".join(
        f"| {name} | {counts['passed']} | {counts['total']} |\n"
        for name, counts in sorted(report["categories"].items())
    )
    (output / "offline.md").write_text(markdown)
    return result.returncode or (0 if report["passed"] else 1)


if __name__ == "__main__":
    raise SystemExit(main())
