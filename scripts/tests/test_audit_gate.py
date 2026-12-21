"""The gate is exercised with report fixtures, never with vulnerable packages."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_gate  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"

OSV = {
    "GHSA-crit-0000-0001": {"database_specific": {"severity": "CRITICAL"}},
    "GHSA-high-0000-0002": {"database_specific": {"severity": "HIGH"}},
    "GHSA-mod-0000-0003": {"database_specific": {"severity": "MODERATE"}},
}


def lookup(vuln_id):
    return OSV.get(vuln_id)


def gate(kind, name):
    out = io.StringIO()
    report = json.loads((FIXTURES / name).read_text())
    return audit_gate.run(kind, report, lookup=lookup, out=out), out.getvalue()


class UvGate(unittest.TestCase):
    def test_critical_finding_fails(self):
        code, output = gate("uv", "uv-critical.json")
        self.assertEqual(code, 1)
        self.assertIn("CRITICAL  examplepkg==1.0.0", output)
        self.assertIn("1 critical", output)

    def test_worst_finding_high_passes_and_is_printed(self):
        code, output = gate("uv", "uv-high.json")
        self.assertEqual(code, 0)
        self.assertIn("high  otherpkg==2.0.0", output)
        self.assertIn("0 critical", output)

    def test_real_lockfile_report_with_no_findings_passes(self):
        report = {"summary": {"vulnerabilities": 0}, "vulnerabilities": []}
        out = io.StringIO()
        self.assertEqual(audit_gate.run("uv", report, lookup=lookup, out=out), 0)

    def test_numeric_cvss_score_of_nine_is_critical(self):
        record = {"database_specific": {"severity": "HIGH"}, "severity": [{"score": "9.1"}]}
        self.assertEqual(audit_gate.classify(record), ("high", 9.1))
        self.assertTrue(audit_gate.is_critical(*audit_gate.classify(record)))
        self.assertFalse(audit_gate.is_critical("high", 8.9))

    def test_cvss_vector_strings_are_not_scores(self):
        record = {"database_specific": {"severity": "MODERATE"},
                  "severity": [{"score": "CVSS:4.0/AV:L"}]}
        self.assertEqual(audit_gate.classify(record), ("moderate", None))

    def test_unknown_id_is_looked_up_through_its_aliases(self):
        report = {"vulnerabilities": [{
            "id": "PYSEC-1", "aliases": ["GHSA-crit-0000-0001"],
            "dependency": {"name": "x", "version": "1"}}]}
        self.assertEqual(audit_gate.run("uv", report, lookup=lookup, out=io.StringIO()), 1)

    def test_finding_without_severity_warns_but_does_not_fail(self):
        report = {"vulnerabilities": [{
            "id": "PYSEC-2", "aliases": [], "dependency": {"name": "x", "version": "1"}}]}
        out = io.StringIO()
        self.assertEqual(audit_gate.run("uv", report, lookup=lookup, out=out), 0)
        self.assertIn("no severity", out.getvalue())

    def test_unreachable_osv_is_not_a_crash(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertIsNone(audit_gate.fetch_osv("GHSA-x"))


class NpmGate(unittest.TestCase):
    def test_critical_finding_fails(self):
        code, output = gate("npm", "npm-critical.json")
        self.assertEqual(code, 1)
        self.assertIn("CRITICAL  fixture-crit", output)

    def test_worst_finding_high_passes(self):
        code, _ = gate("npm", "npm-high.json")
        self.assertEqual(code, 0)

    def test_clean_report_passes(self):
        self.assertEqual(
            audit_gate.run("npm", {"vulnerabilities": {}}, out=io.StringIO()), 0)


class Cli(unittest.TestCase):
    def run_main(self, *argv):
        with mock.patch.object(audit_gate, "fetch_osv", side_effect=lookup), \
                mock.patch("sys.stdout", new=io.StringIO()):
            return audit_gate.main(list(argv))

    def test_exit_codes_from_report_files(self):
        self.assertEqual(self.run_main("uv", "--report", str(FIXTURES / "uv-critical.json")), 1)
        self.assertEqual(self.run_main("uv", "--report", str(FIXTURES / "uv-high.json")), 0)
        self.assertEqual(self.run_main("npm", "--report", str(FIXTURES / "npm-critical.json")), 1)
        self.assertEqual(self.run_main("npm", "--report", str(FIXTURES / "npm-high.json")), 0)

    def test_reads_stdin_and_reports_unreadable_input(self):
        with mock.patch("sys.stdin", io.StringIO('{"vulnerabilities": []}')):
            self.assertEqual(self.run_main("uv"), 0)
        with mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(self.run_main("uv", "--report", "/nonexistent.json"), 2)
            with mock.patch("sys.stdin", io.StringIO("not json")):
                self.assertEqual(self.run_main("uv"), 2)


if __name__ == "__main__":
    unittest.main()
