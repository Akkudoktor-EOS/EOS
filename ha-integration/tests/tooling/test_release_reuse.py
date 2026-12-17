"""A draft cleanup commit reuses its parent's checks; a local cleanup avoids the bot commit."""
from pathlib import Path
from urllib.error import HTTPError

import pytest
import yaml

from tools import release

from helpers.release import branch_after_stable, DRAFT, EMPTY, NOTES, plan, Repository

from helpers.common import ROOT

JOBS = ['Tests Home Assistant 2026.12', 'Panel and frontend', 'Home Assistant and HACS metadata']


def cleaned(project):
    """A stable release, a branch draft with a released bullet and the bot's cleanup commit."""
    github, source, _ = branch_after_stable(project)
    target = release.clean_branch_changelog(github, source, 'feature/releases')
    github.comparison_ahead = 1
    github.runs = {source: [{'id': 7, 'head_sha': source, 'event': 'push', 'path': '.github/workflows/ci.yml'}]}
    github.jobs = {7: [{'name': name, 'conclusion': 'success'} for name in JOBS]}
    return github, source, target


class Reuse(Repository):
    def request(self, path, method='GET', data=None):
        if path.startswith('/actions/runs?head_sha='):
            sha = path.split('=')[1].split('&')[0]
            return {'workflow_runs': self.runs.get(sha, [])}
        if path.startswith('/actions/runs/') and '/jobs' in path:
            return {'jobs': self.jobs.get(int(path.split('/')[3]), [])}
        result = super().request(path, method, data)
        if path.startswith('/compare/') and isinstance(result, dict):
            result['ahead_by'] = getattr(self, 'comparison_ahead', 1)
        return result


@pytest.fixture
def repository(monkeypatch):
    monkeypatch.setattr('helpers.release.Repository', Reuse)


def test_a_draft_only_cleanup_reuses_the_successful_parent_checks(project, repository):
    github, source, target = cleaned(project)
    assert release.reusable_checks(github, target, JOBS) == source


@pytest.mark.parametrize('change', ['failed_job', 'missing_job', 'pull_request_run', 'other_workflow',
                                    'two_commits', 'code_changed', 'bullet_added', 'history_changed', 'api_error'])
def test_anything_but_a_verified_cleanup_of_a_checked_parent_runs_all_checks(project, repository, change):
    github, source, target = cleaned(project)
    text = github.files[target, 'CHANGELOG.md']
    if change == 'failed_job':
        github.jobs[7][0]['conclusion'] = 'failure'
    elif change == 'missing_job':
        github.jobs[7].pop()
    elif change == 'pull_request_run':
        github.runs[source][0]['event'] = 'pull_request'
    elif change == 'other_workflow':
        github.runs[source][0]['path'] = '.github/workflows/codeql.yml'
    elif change == 'two_commits':
        github.comparison_ahead = 2
    elif change == 'code_changed':
        github.comparison_files.append(release.MANIFEST)
    elif change == 'bullet_added':
        github.files[target, 'CHANGELOG.md'] = text.replace('### Bugfixes\n\n', '### Bugfixes\n\n- Sneaked in.\n', 1)
    elif change == 'history_changed':
        github.files[target, 'CHANGELOG.md'] = text.replace('## 0.19.0', '## 0.19.0 edited', 1)
    elif change == 'api_error':
        def broken(*_args, **_kwargs):
            raise HTTPError('/actions', 503, 'Unavailable', {}, None)
        github.request = broken
    assert release.reusable_checks(github, target, JOBS) is None


def test_a_merge_commit_never_reuses_checks(project, repository):
    github, source, target = cleaned(project)
    github.commits[target]['parents'].append({'sha': 'c' * 40})
    assert release.reusable_checks(github, target, JOBS) is None


def test_only_removed_draft_bullets_count_as_a_draft_only_change():
    two = DRAFT.replace('- Adds automatic releases.', '- Adds automatic releases.\n- Another.')
    assert release.draft_only_removed(two, DRAFT)
    assert not release.draft_only_removed(DRAFT, two)
    assert not release.draft_only_removed(DRAFT, DRAFT.replace('# Changelog', '# Changes'))
    assert not release.draft_only_removed(DRAFT, '# Changelog\n')
    # Released sections placed before the unchanged history are part of a cleanup.
    released = DRAFT.replace('## 0.19.0', '## 0.20.0 - 2026-11-17\n\n'+release.render_notes(NOTES)+'\n## 0.19.0', 1)
    assert release.draft_only_removed(DRAFT, released)
    assert not release.draft_only_removed(released, DRAFT)
    assert not release.draft_only_removed(DRAFT, DRAFT.replace('## 0.19.0 - 2026-11-16', '## 0.19.0 - 2026-11-15'))


class Local:
    """The latest stable release as the public API reports it."""

    def __init__(self, github):
        self.github = github

    def request(self, path, method='GET', data=None):
        assert method == 'GET'
        return self.github.request(path, method, data)

    def tag_commit(self, tag):
        return self.github.tag_commit(tag)


def released_branch(project):
    github = Repository()
    release.publish_build(github, plan(project, github, 'stable'))
    text = DRAFT.replace(release.render_notes(NOTES), release.render_notes({**NOTES, 'Bugfixes': ['- A new fix.']}))
    (project / 'CHANGELOG.md').write_bytes(text.replace('\n', '\r\n').encode('utf-8'))
    return Local(github), text


def test_the_local_cleanup_removes_released_bullets_like_the_ci(project):
    github, text = released_branch(project)
    calls = []
    assert release.clean_local_changelog(project, github, lambda *args: calls.append(args) or 0)
    raw = (project / 'CHANGELOG.md').read_bytes().decode('utf-8')
    assert '\r\n' in raw and '\n' not in raw.replace('\r\n', '')
    result = raw.replace('\r\n', '\n')
    assert release.draft_sections(result) == {**EMPTY, 'Bugfixes': ['- A new fix.']}
    assert release.version_history(result) == release.stable_baseline(github)['history']
    assert release.version_history(result).endswith(release.version_history(text))
    assert calls[0][:2] == ('merge-base', '--is-ancestor') and calls[0][3] == 'HEAD'
    # A second run finds nothing left to remove.
    assert not release.clean_local_changelog(project, github, lambda *args: 0)


def test_the_local_cleanup_needs_the_stable_source_in_the_branch(project):
    github, text = released_branch(project)
    with pytest.raises(ValueError, match='latest stable source'):
        release.clean_local_changelog(project, github, lambda *args: 1)
    assert (project / 'CHANGELOG.md').read_bytes().decode('utf-8').replace('\r\n', '\n') == text


def test_the_dispatch_run_skips_only_tests_frontend_and_integration_after_a_verified_reuse():
    workflow = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
    jobs = workflow['jobs']
    reuse = jobs['reuse']
    assert reuse['if'] == "github.event_name == 'workflow_dispatch'"
    assert reuse['permissions'] == {'contents': 'read', 'actions': 'read'}
    command = reuse['steps'][-1]['run']
    assert 'reuse-checks' in command and all(f'--job "{name}"' in command for name in JOBS)
    assert {jobs['tests']['name'], jobs['frontend']['name'], jobs['integration']['name']} == set(JOBS)
    for key in ('tests', 'frontend', 'integration'):
        assert jobs[key]['needs'] == 'reuse'
        assert "needs.reuse.outputs.reuse != 'true'" in jobs[key]['if']
        assert "needs.reuse.result != 'failure'" in jobs[key]['if']
    # Security scans and uploads every head; release metadata is always checked again.
    assert 'needs' not in jobs['security'] and 'if' not in jobs['security']
    assert 'needs' not in jobs['release_metadata']
    enforce = jobs['required']['steps'][0]['run']
    assert 'reuse' in jobs['required']['needs']
    for name in ('TESTS', 'FRONTEND', 'INTEGRATION'):
        assert f'test "${name}" = skipped' in enforce and f'test "${name}" = success' in enforce
    assert {'tests', 'frontend', 'integration'} <= set(jobs['required']['needs'])
    assert 'test "$SECURITY" = success' in enforce and 'test "$REUSE" = success' in enforce


def test_jobs_behind_the_reuse_job_never_inherit_its_skip():
    """GitHub skips a job without a status function when any ancestor was skipped."""
    workflow = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
    jobs = workflow['jobs']

    def ancestors(key):
        found = set()
        for name in [jobs[key].get('needs', [])] if isinstance(jobs[key].get('needs', []), str) else jobs[key].get('needs', []):
            found |= {name} | ancestors(name)
        return found

    for key, job in jobs.items():
        if key != 'reuse' and 'reuse' in ancestors(key):
            condition = str(job.get('if', ''))
            assert any(name in condition for name in ('always()', '!cancelled()', 'success()', 'failure()')), key
    cleanup = jobs['clean_changelog']['if']
    for name in ('tests', 'security', 'integration'):
        assert f"needs.{name}.result == 'success'" in cleanup
