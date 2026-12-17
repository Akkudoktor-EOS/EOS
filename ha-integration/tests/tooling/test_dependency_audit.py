"""Known dependency advisories await a reviewer; scanner errors never do."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from tools import dependency_audit
from tools.dependency_audit import main, protected

ROOT = Path(__file__).resolve().parents[2]
ORJSON = {"dependencies": [
    {"name": "pytest", "version": "9.2.0", "vulns": []},
    {"name": "orjson", "version": "3.13.0", "vulns": [
        {"id": "PYSEC-2026-4404", "fix_versions": [], "aliases": ["GHSA-gxwc-9pfr-x84p"], "description": "x"},
        {"id": "PYSEC-2026-4403", "fix_versions": ["3.13.1"], "description": "y"}]}], "fixes": []}
NPM_CLEAN = {"auditReportVersion": 2, "vulnerabilities": {}, "metadata": {}}
NPM_FINDING = {"auditReportVersion": 2, "vulnerabilities": {
    "vite": {"name": "vite", "range": "<8.4.1", "fixAvailable": True,
             "via": [{"source": 1, "url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc", "severity": "high", "range": "<8.4.1"}]},
    "rollup": {"name": "rollup", "range": "*", "fixAvailable": False,
               "via": ["vite", {"source": 2, "url": "https://github.com/advisories/GHSA-dddd-eeee-ffff", "severity": "low", "range": "*"}]}}}


def run(tmp_path, pip=(ORJSON, "failure"), npm=(NPM_CLEAN, "success")):
    files = {}
    for name, (data, _) in {"pip": pip, "npm": npm}.items():
        files[name] = tmp_path / f"{name}.json"
        if data is not None:
            files[name].write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    summary, output = tmp_path / "summary.md", tmp_path / "output"
    out = StringIO()
    with redirect_stdout(out):
        code = main(["classify", "--pip-audit-outcome", pip[1], "--pip-audit", str(files["pip"]),
                     "--npm-audit-outcome", npm[1], "--npm-audit", str(files["npm"]),
                     "--summary", str(summary), "--github-output", str(output)])
    read = lambda path: path.read_text(encoding="utf-8") if path.exists() else ""
    return code, out.getvalue(), read(summary), read(output)


def test_known_advisories_of_a_complete_audit_await_acceptance_with_a_report(tmp_path):
    code, log, summary, output = run(tmp_path)
    assert code == 0
    assert "accept=true" in output and "advisories=PYSEC-2026-4403,PYSEC-2026-4404" in output
    assert log.count("::warning") == 2
    assert "::warning title=pip-audit advisory PYSEC-2026-4404::orjson 3.13.0; fixed versions: none" in log
    assert "| pip-audit | orjson | 3.13.0 | PYSEC-2026-4403 | 3.13.1 |" in summary
    # Advisory texts are not copied into logs.
    assert "description" not in log + summary


def test_npm_advisories_from_the_failing_severity_on_await_acceptance(tmp_path):
    code, log, summary, output = run(tmp_path, pip=(ORJSON | {"dependencies": []}, "success"),
                                     npm=(NPM_FINDING, "failure"))
    assert code == 0 and "accept=true" in output and "advisories=GHSA-aaaa-bbbb-cccc\n" in output
    assert "| npm audit | vite | <8.4.1 | GHSA-aaaa-bbbb-cccc | available |" in summary
    assert "GHSA-dddd-eeee-ffff" not in log + summary


def test_passing_audits_need_no_acceptance(tmp_path):
    code, log, summary, output = run(tmp_path, pip=({"dependencies": []}, "success"))
    assert (code, log, summary) == (0, "", "") and "accept=false" in output


@pytest.mark.parametrize("pip,npm", [
    ((None, "failure"), (NPM_CLEAN, "success")),                                     # no report
    (("not json", "failure"), (NPM_CLEAN, "success")),                              # broken report
    (({"dependencies": []}, "failure"), (NPM_CLEAN, "success")),                    # failed without advisory
    (({"dependencies": [{"name": "x", "version": "1", "skip_reason": "not on PyPI"}]}, "failure"),
     (NPM_CLEAN, "success")),                                                       # not audited
    ((ORJSON, "failure"), ({"error": {"code": "ENOAUDIT"}}, "failure")),            # npm error
    ((ORJSON, "failure"), (NPM_CLEAN, "skipped")),                                  # audit did not run
    (({"dependencies": [{"name": "x::set-output", "version": "1", "vulns": [{"id": "A"}]}]}, "failure"),
     (NPM_CLEAN, "success")),                                                       # workflow command injection
], ids=["missing", "broken", "empty", "skipped-dependency", "npm-error", "not-run", "injection"])
def test_scanner_errors_and_incomplete_reports_are_never_accepted(tmp_path, pip, npm):
    code, log, summary, output = run(tmp_path, pip=pip, npm=npm)
    assert code == 1 and "::error title=Dependency audit::" in log
    assert "accept=" not in output and summary == ""


@pytest.mark.parametrize("data,expected", [
    ({"can_admins_bypass": False, "protection_rules": [
        {"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": {"login": "owner"}}]}]}, True),
    ({"can_admins_bypass": True, "protection_rules": [
        {"type": "required_reviewers", "reviewers": [{"type": "User"}]}]}, False),
    ({"can_admins_bypass": False, "protection_rules": [{"type": "required_reviewers", "reviewers": []}]}, False),
    ({"can_admins_bypass": False, "protection_rules": [{"type": "wait_timer", "wait_timer": 5}]}, False),
    ({"can_admins_bypass": False, "protection_rules": []}, False),
    (None, False),
], ids=["reviewers", "admin-bypass", "no-reviewer", "timer-only", "no-rules", "missing"])
def test_only_a_reviewer_protected_environment_can_accept_advisories(data, expected):
    assert protected(data) is expected
    out = StringIO()
    with patch.object(dependency_audit, "environment", return_value=data), redirect_stdout(out):
        code = main(["require-reviewers", "--repository", "owner/repo", "--environment", "dependency-findings"])
    assert code == (0 if expected else 1)
    assert ("::error" in out.getvalue()) is not expected


def test_a_daily_scan_of_main_refreshes_code_scanning_without_other_jobs():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    # PyYAML reads the "on" key as True.
    assert workflow[True]["schedule"] == [{"cron": "23 4 * * *"}]
    jobs = workflow["jobs"]
    assert "if" not in jobs["security"]
    for key in ("tests", "frontend", "integration", "release_metadata", "dependency_findings", "required"):
        assert "github.event_name != 'schedule'" in jobs[key]["if"], key
    # Neither the cleanup nor a release ever starts from the schedule.
    for key in ("reuse", "clean_changelog", "publish"):
        assert "github.event_name == 'workflow_dispatch'" in jobs[key]["if"] or "github.event_name == 'push'" in jobs[key]["if"], key


def test_the_workflow_waits_for_a_reviewer_and_requires_the_decision():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    security = jobs["security"]
    steps = {step.get("id"): step for step in security["steps"]}
    assert steps["audit"]["continue-on-error"] and steps["npm_audit"]["continue-on-error"]
    assert '--json > "$RUNNER_TEMP/npm-audit.json"' in steps["npm_audit"]["run"]
    assert "dependency_audit.py classify" in steps["dependency_findings"]["run"]
    enforce = security["steps"][-1]["run"]
    # Every other scanner stays mandatory; the audits only once the classification accepted them.
    for name in ("BANDIT", "SEMGREP_TOOLS", "SEMGREP_RULES", "SEMGREP", "SECRETS", "REPORTS", "UPLOAD", "FINDINGS"):
        assert f'test "${name}" = success' in enforce
    assert 'if [ "$ACCEPT" != true ]; then\n  test "$AUDIT" = success\n  test "$NPM_AUDIT" = success\nfi' in enforce
    accept = jobs["dependency_findings"]
    assert accept["environment"] == "dependency-findings" and accept["needs"] == "security"
    assert "needs.security.outputs.accept_dependency_findings == 'true'" in accept["if"]
    assert accept["permissions"] == {"contents": "read", "actions": "read"}
    assert accept["steps"][0]["with"]["persist-credentials"] is False
    assert "require-reviewers" in accept["steps"][-1]["run"]
    required = jobs["required"]
    assert "dependency_findings" in required["needs"]
    check = required["steps"][0]["run"]
    assert 'if [ "$ACCEPT" = true ]; then\n  test "$FINDINGS" = success\nelse\n  test "$FINDINGS" = skipped\nfi' in check
    cleanup = jobs["clean_changelog"]
    assert "dependency_findings" in cleanup["needs"]
    assert "needs.dependency_findings.result == 'success' || needs.dependency_findings.result == 'skipped'" in cleanup["if"]
    reports = next(step for step in security["steps"] if step.get("id") == "reports")["run"]
    assert '--npm-audit "$RUNNER_TEMP/npm-audit.json"' in reports
    # Only the release and the advisory acceptance wait for a reviewer.
    assert {key for key, job in jobs.items() if "environment" in job} == {"publish", "dependency_findings"}
