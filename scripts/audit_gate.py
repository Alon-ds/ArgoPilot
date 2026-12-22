#!/usr/bin/env python3
"""Fail a CI job only when a dependency audit reports a *critical* finding.

Usage:
    uv audit --locked --output-format json | python scripts/audit_gate.py uv
    npm audit --json                       | python scripts/audit_gate.py npm
    python scripts/audit_gate.py uv --report report.json

`uv audit` has no severity switch and its report carries no severity, so each
advisory is looked up in OSV (the same service uv uses). A finding is critical
when its GHSA label is CRITICAL or a numeric CVSS score is 9.0 or higher.
Everything else is printed and the job stays green. Exit 0 = no critical, 1 =
at least one critical, 2 = the report could not be read.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request

CRITICAL_SCORE = 9.0
OSV_URL = "https://api.osv.dev/v1/vulns/"


def fetch_osv(vuln_id: str) -> dict | None:
    try:
        with urllib.request.urlopen(OSV_URL + vuln_id, timeout=15) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def classify(record: dict | None) -> tuple[str, float | None]:
    """Return (label, score). label is lowercase or "unknown"."""
    if not record:
        return "unknown", None
    label = str((record.get("database_specific") or {}).get("severity", "unknown")).lower()
    score = None
    for item in record.get("severity") or []:
        try:
            score = max(score or 0.0, float(item["score"]))
        except (KeyError, TypeError, ValueError):
            continue  # a CVSS vector string, not a number
    return label, score


def is_critical(label: str, score: float | None) -> bool:
    return label == "critical" or (score is not None and score >= CRITICAL_SCORE)


def uv_findings(report: dict, lookup=None) -> list[dict]:
    lookup = lookup or fetch_osv
    findings = []
    for vuln in report.get("vulnerabilities", []):
        ids = [vuln["id"], *vuln.get("aliases", [])]
        label, score = "unknown", None
        for vuln_id in ids:  # the first id that carries a severity wins
            label, score = classify(lookup(vuln_id))
            if label != "unknown" or score is not None:
                break
        dependency = vuln.get("dependency", {})
        findings.append({
            "package": f"{dependency.get('name')}=={dependency.get('version')}",
            "id": vuln["id"],
            "label": label,
            "score": score,
            "critical": is_critical(label, score),
        })
    return findings


def npm_findings(report: dict) -> list[dict]:
    return [
        {
            "package": name,
            "id": ", ".join(
                str(via.get("url") or via.get("source")) if isinstance(via, dict) else str(via)
                for via in item.get("via", [])
            ),
            "label": str(item.get("severity", "unknown")).lower(),
            "score": None,
            "critical": str(item.get("severity", "")).lower() == "critical",
        }
        for name, item in report.get("vulnerabilities", {}).items()
    ]


def run(kind: str, report: dict, lookup=None, out=None) -> int:
    out = out or sys.stdout
    findings = npm_findings(report) if kind == "npm" else uv_findings(report, lookup)
    for finding in findings:
        mark = "CRITICAL" if finding["critical"] else finding["label"]
        score = f" (score {finding['score']})" if finding["score"] is not None else ""
        print(f"{mark:>9}  {finding['package']}  {finding['id']}{score}", file=out)
    unknown = [f for f in findings if f["label"] == "unknown" and not f["critical"]]
    if unknown:
        print(f"warning: {len(unknown)} finding(s) have no severity and do not fail the gate",
              file=out)
    critical = [f for f in findings if f["critical"]]
    print(f"{len(findings)} finding(s), {len(critical)} critical", file=out)
    return 1 if critical else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=["uv", "npm"])
    parser.add_argument("--report", help="JSON report file; stdin when omitted")
    args = parser.parse_args(argv)
    try:
        if args.report:
            with open(args.report, encoding="utf-8") as handle:
                report = json.load(handle)
        else:
            report = json.load(sys.stdin)
    except (OSError, ValueError) as exc:
        print(f"cannot read the audit report: {exc}", file=sys.stderr)
        return 2
    return run(args.kind, report)


if __name__ == "__main__":
    sys.exit(main())
