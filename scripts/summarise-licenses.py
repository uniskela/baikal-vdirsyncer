#!/usr/bin/env python3
"""Summarise licences from a Trivy findings JSON document.

Trivy licence scan results live under Results[].Licenses[].Name when the
license scanner is enabled. Package entries may also carry a Licenses list.
Older extraction that read Packages[].License produced only UNKNOWN.
"""

from __future__ import annotations

import json
import pathlib
import sys


def licence_counts(findings: dict) -> dict[str, int]:
    """Return licence name → count from Trivy findings."""
    counts: dict[str, int] = {}
    results = findings.get("Results") or []

    for result in results:
        for licence in result.get("Licenses") or []:
            name = licence.get("Name") or "UNKNOWN"
            counts[name] = counts.get(name, 0) + 1

    if counts:
        return counts

    # Fallback when the license-class Results array is absent.
    for result in results:
        for package in result.get("Packages") or []:
            raw = package.get("Licenses")
            if raw is None:
                raw = package.get("License")
            if raw is None:
                continue
            names = [raw] if isinstance(raw, str) else list(raw)
            for name in names:
                label = name or "UNKNOWN"
                counts[label] = counts.get(label, 0) + 1
    return counts


def summarise(findings: dict) -> dict:
    counts = licence_counts(findings)
    return {"licenses": sorted(counts), "counts": counts}


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            "usage: summarise-licenses.py <findings.json> <licenses.json>",
            file=sys.stderr,
        )
        return 2
    findings_path = pathlib.Path(argv[1])
    output_path = pathlib.Path(argv[2])
    findings = json.loads(findings_path.read_text(encoding="utf-8"))
    output_path.write_text(
        json.dumps(summarise(findings), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
