"""Classify dependency audit results and guard their manual acceptance.

A failed pip-audit or npm audit stays a hard failure unless its report is complete and
the failure is explained by known advisories only. Those advisories are reported as
warnings and in the run summary; the CI then waits for a required reviewer of the
protected environment to accept them for this run. A scanner error, an incomplete
report or a dependency that could not be audited is never accepted.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

# npm audit fails from this severity on (--audit-level=moderate).
NPM_SEVERITIES = ("moderate", "high", "critical")
TEXT = re.compile(r"[A-Za-z0-9@/_.:+<>=~^*|, -]{1,200}")
ADVISORY = re.compile(r"[A-Za-z0-9_.:-]{1,100}")


def text(value, pattern=TEXT):
    """Report values end up in workflow commands: reject anything that could inject one."""
    if not isinstance(value, str) or not pattern.fullmatch(value) or "::" in value:
        raise ValueError("Invalid value in dependency audit report")
    return value


def pip_advisories(data):
    if not isinstance(data, dict) or not isinstance(data.get("dependencies"), list):
        raise ValueError("Invalid pip-audit report")
    found = []
    for dependency in data["dependencies"]:
        if not isinstance(dependency, dict):
            raise ValueError("Invalid pip-audit report")
        if dependency.get("skip_reason"):
            raise ValueError("A dependency could not be audited")
        vulns = dependency.get("vulns", [])
        if not isinstance(vulns, list):
            raise ValueError("Invalid pip-audit report")
        for vulnerability in vulns:
            if not isinstance(vulnerability, dict):
                raise ValueError("Invalid pip-audit report")
            fixes = vulnerability.get("fix_versions") or []
            if not isinstance(fixes, list):
                raise ValueError("Invalid pip-audit report")
            found.append({"audit": "pip-audit", "package": text(dependency.get("name")),
                          "version": text(dependency.get("version")),
                          "id": text(vulnerability.get("id"), ADVISORY),
                          "fix": ", ".join(text(fix) for fix in fixes) or "none"})
    return found


def npm_advisories(data):
    if (not isinstance(data, dict) or data.get("auditReportVersion") != 2
            or not isinstance(data.get("vulnerabilities"), dict)):
        raise ValueError("Invalid npm audit report")
    found = []
    for package, entry in data["vulnerabilities"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("via"), list):
            raise ValueError("Invalid npm audit report")
        for via in entry["via"]:
            # A string names the vulnerable dependency; its advisory is listed there.
            if not isinstance(via, dict) or via.get("severity") not in NPM_SEVERITIES:
                continue
            url = via.get("url")
            identifier = url.rstrip("/").rsplit("/", 1)[-1] if isinstance(url, str) and url else str(via.get("source"))
            fix = entry.get("fixAvailable")
            found.append({"audit": "npm audit", "package": text(package),
                          "version": text(via.get("range") or entry.get("range")),
                          "id": text(identifier, ADVISORY),
                          "fix": "available" if fix else "none"})
    return found


def classify(name, outcome, path, parser):
    """Advisories of a failed audit, or an error when the failure is not explained by them."""
    if outcome == "success":
        return []
    if outcome != "failure":
        raise ValueError(f"{name} did not run ({outcome})")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"{name} failed without a readable report") from None
    found = parser(data)
    if not found:
        raise ValueError(f"{name} failed without reporting an advisory")
    return found


def unique(advisories):
    seen, result = set(), []
    for item in advisories:
        key = (item["audit"], item["package"], item["id"])
        if key not in seen:
            seen.add(key)
            result.append(item)
    return sorted(result, key=lambda item: (item["audit"], item["package"], item["id"]))


def summary(advisories):
    lines = ["## Dependency advisories awaiting acceptance", "",
             "The audits completed and found only the known advisories below. "
             "A required reviewer of the `dependency-findings` environment can accept them "
             "for this run under **Review deployments**; **Reject** fails the required checks.", "",
             "| Audit | Package | Version | Advisory | Fixed versions |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {item['audit']} | {item['package']} | {item['version']} | {item['id']} | {item['fix']} |"
              for item in advisories]
    return "\n".join(lines) + "\n"


def command_classify(args):
    try:
        advisories = unique(classify("pip-audit", args.pip_audit_outcome, args.pip_audit, pip_advisories)
                            + classify("npm audit", args.npm_audit_outcome, args.npm_audit, npm_advisories))
    except ValueError as error:
        print(f"::error title=Dependency audit::{error}")
        return 1
    accept = bool(advisories)
    for item in advisories:
        print(f"::warning title={item['audit']} advisory {item['id']}::"
              f"{item['package']} {item['version']}; fixed versions: {item['fix']}")
    if args.summary and accept:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(summary(advisories))
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write(f"accept={'true' if accept else 'false'}\n")
            handle.write("advisories=" + ",".join(item["id"] for item in advisories) + "\n")
    return 0


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def environment(repository, name, token):
    request = Request(f"https://api.github.com/repos/{repository}/environments/{name}",
                      headers={**({"Authorization": "Bearer " + token} if token else {}),
                               "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise


def protected(data):
    """Only reviewers can accept: no admin bypass and at least one required reviewer."""
    if not isinstance(data, dict) or data.get("can_admins_bypass") is not False:
        return False
    rules = data.get("protection_rules")
    return isinstance(rules, list) and any(
        isinstance(rule, dict) and rule.get("type") == "required_reviewers" and rule.get("reviewers")
        for rule in rules)


def command_require_reviewers(args):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository) or not re.fullmatch(r"[a-z0-9-]+", args.environment):
        print("::error title=Dependency findings::Invalid repository or environment")
        return 1
    if not protected(environment(args.repository, args.environment, os.environ.get("GH_TOKEN", ""))):
        # GitHub creates a missing environment without rules and starts the job at once.
        print(f"::error title=Dependency findings::Environment {args.environment} needs required reviewers "
              "and no administrator bypass; the advisories were not accepted")
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    classify_parser = commands.add_parser("classify")
    classify_parser.add_argument("--pip-audit-outcome", required=True)
    classify_parser.add_argument("--pip-audit", required=True)
    classify_parser.add_argument("--npm-audit-outcome", required=True)
    classify_parser.add_argument("--npm-audit", required=True)
    classify_parser.add_argument("--summary")
    classify_parser.add_argument("--github-output")
    guard = commands.add_parser("require-reviewers")
    guard.add_argument("--repository", required=True)
    guard.add_argument("--environment", required=True)
    args = parser.parse_args(argv)
    return command_classify(args) if args.command == "classify" else command_require_reviewers(args)


if __name__ == "__main__":
    sys.exit(main())
