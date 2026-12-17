"""Every guard of the release pipeline stops before a write instead of publishing a guess."""
import io
import json
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from tools import release

from helpers.release import BASE, branch_after_stable, DRAFT, EMPTY, NOTES, plan, Repository, SOURCE


def test_a_category_without_bullets_is_not_a_valid_draft():
    with pytest.raises(ValueError, match='bullet entries'):
        release.draft_sections(DRAFT.replace('### Bugfixes\n\n- Keine.', '### Bugfixes\n\nFixed things.', 1))


@pytest.mark.parametrize('source,channel,beta,branch,message', [
    ('a' * 39, 'stable', None, 'main', 'full source SHA'),
    (SOURCE, 'nightly', None, 'main', 'full source SHA'),
    (SOURCE, 'beta', None, 'feature/x', 'numeric GitHub run ID'),
    (SOURCE, 'beta', '0', 'feature/x', 'numeric GitHub run ID'),
    (SOURCE, 'stable', None, 'feature/x', 'only originate from main'),
    (SOURCE, 'beta', '1', '', 'Invalid branch label'),
    (SOURCE, 'beta', '1', 'feature/\nx', 'Invalid branch label'),
], ids=['short_sha', 'channel', 'beta_without_run', 'beta_run_zero', 'stable_branch', 'empty_branch', 'control_char'])
def test_invalid_release_inputs_are_rejected_before_any_request(project, source, channel, beta, branch, message):
    github = Repository()
    with pytest.raises(ValueError, match=message):
        release.build_plan(project, github, source, channel, beta, branch)
    assert not github.writes


def test_a_changelog_without_draft_cannot_be_released_automatically(project):
    (project / 'CHANGELOG.md').write_text('# Changelog\n\n## 0.19.0 - 2026-11-16\n\n' + release.render_notes(EMPTY),
                                          encoding='utf-8')
    with pytest.raises(ValueError, match='require a New Version'):
        plan(project, Repository())


def test_a_beta_run_number_belongs_to_exactly_one_source(project):
    github = Repository()
    release.publish_build(github, plan(project, github, 'beta', '77'))
    other = 'c' * 40
    github.files[other, 'CHANGELOG.md'] = DRAFT
    github.files[other, release.MANIFEST] = github.files[SOURCE, release.MANIFEST]
    github.commits[other] = {'sha': other, 'tree': {'sha': '3' * 40}, 'parents': [{'sha': SOURCE}]}
    with pytest.raises(ValueError, match='already belongs to a different source'):
        plan(project, github, 'beta', '77', source=other)


def test_tampered_release_notes_are_not_resumed(project):
    github = Repository()
    published = release.publish_build(github, plan(project, github, 'beta', '78'))
    assert published
    target = github.tags[next(tag for tag in github.tags if tag.endswith('b78'))]
    github.files[target, 'CHANGELOG.md'] = github.files[target, 'CHANGELOG.md'].replace('automatic', 'manual')
    with pytest.raises(ValueError, match='do not match their provenance'):
        plan(project, github, 'beta', '78')


def test_a_published_version_is_never_reused_for_other_inputs(project):
    github = Repository()
    first = plan(project, github, 'beta', '79')
    release.publish_build(github, first)
    changed = {**first, 'origin': {**first['origin'], 'notes_sha256': '0' * 64}}
    with pytest.raises(ValueError, match='different release inputs'):
        release.publish_build(github, changed)


def test_a_concurrent_publication_of_the_same_version_is_detected(project):
    class Racing(Repository):
        def request(self, path, method='GET', data=None):
            if path == '/git/refs' and method == 'POST':
                # Another run reserved the tag for different inputs in the meantime.
                self.tags[data['ref'].removeprefix('refs/tags/')] = BASE
                raise HTTPError(path, 422, 'Reference already exists', {}, None)
            return super().request(path, method, data)
    github = Racing()
    with pytest.raises(ValueError):
        release.publish_build(github, plan(project, github, 'beta', '80'))
    assert not any(path == '/releases' for path, _ in github.writes)


def test_other_tag_write_failures_are_not_hidden(project):
    class Failing(Repository):
        def request(self, path, method='GET', data=None):
            if path == '/git/refs' and method == 'POST':
                raise HTTPError(path, 500, 'Server error', {}, None)
            return super().request(path, method, data)
    github = Failing()
    with pytest.raises(HTTPError):
        release.publish_build(github, plan(project, github, 'beta', '81'))


@pytest.mark.parametrize('latest', [
    {'tag_name': 'v0.19', 'prerelease': False, 'draft': False},
    {'tag_name': 'v0.19.0', 'prerelease': True, 'draft': False},
    {'tag_name': 'v0.19.0', 'prerelease': False, 'draft': True},
], ids=['version', 'prerelease', 'draft'])
def test_an_invalid_latest_stable_release_stops_planning(latest):
    class Latest(Repository):
        def request(self, path, method='GET', data=None):
            return latest if path == '/releases/latest' else super().request(path, method, data)
    github = Latest()
    with pytest.raises(ValueError, match='invalid metadata'):
        release.stable_baseline(github)


def test_a_stable_release_without_its_source_changelog_stops_planning():
    github = Repository()
    del github.files[BASE, 'CHANGELOG.md']
    with pytest.raises(ValueError, match='source changelog is missing'):
        release.stable_baseline(github)


def test_release_provenance_must_match_its_tag_and_directly_follow_its_source():
    github = Repository()
    github.files[BASE, release.ORIGIN] = json.dumps({'version': '0.18.0', 'source_commit': SOURCE})
    with pytest.raises(ValueError, match='Invalid release provenance'):
        release.source_origin(github, 'v0.19.0', BASE)
    github.files[BASE, release.ORIGIN] = json.dumps({'version': '0.19.0', 'source_commit': SOURCE})
    with pytest.raises(ValueError, match='directly follow'):
        release.source_origin(github, 'v0.19.0', BASE)


def test_only_versioned_files_are_release_inputs():
    class Directory(Repository):
        def request(self, path, method='GET', data=None):
            if path.startswith('/contents/'):
                return {'type': 'dir', 'encoding': None}
            return super().request(path, method, data)
    with pytest.raises(ValueError, match='versioned release input file'):
        release.file_at(Directory(), SOURCE, 'CHANGELOG.md')


@pytest.mark.parametrize('status', ['behind', None], ids=['behind', 'missing'])
def test_a_branch_without_the_stable_source_is_neither_cleaned_nor_released(project, status):
    github, source, _ = branch_after_stable(project)
    github.comparison = status
    with pytest.raises(ValueError, match='latest stable source'):
        release.clean_branch_changelog(github, source, 'feature/releases')
    assert not github.writes
    assert release.includes_stable_source(github, BASE, source) is False


def test_cleanup_needs_a_full_sha_and_a_draft(project):
    github, source, _ = branch_after_stable(project)
    with pytest.raises(ValueError, match='full source SHA'):
        release.clean_branch_changelog(github, source[:12], 'feature/releases')
    github.files[source, 'CHANGELOG.md'] = '# Changelog\n'
    with pytest.raises(ValueError, match='requires New Version'):
        release.clean_branch_changelog(github, source, 'feature/releases')
    with pytest.raises(ValueError, match='requires New Version'):
        release.cleaned_changelog('# Changelog\n', {'notes': EMPTY, 'history': ''})
    assert not github.writes


@pytest.mark.parametrize('commit,jobs', [('a' * 39, ['Tests']), (SOURCE, [])], ids=['sha', 'jobs'])
def test_reusing_checks_needs_a_full_sha_and_job_names(commit, jobs):
    with pytest.raises(ValueError, match='full commit SHA and job names'):
        release.reusable_checks(Repository(), commit, jobs)


def test_before_the_first_stable_release_there_is_nothing_to_clean(project):
    class Unreleased(Repository):
        def request(self, path, method='GET', data=None):
            return None if path == '/releases/latest' else super().request(path, method, data)
    before = (project / 'CHANGELOG.md').read_bytes()
    assert release.clean_local_changelog(project, Unreleased(), lambda *args: 0) is False
    assert release.clean_branch_changelog(Unreleased(), SOURCE, 'feature/releases') is None
    assert (project / 'CHANGELOG.md').read_bytes() == before


@pytest.mark.parametrize('version', ['1.0', 'v1.0.0', '1.0.0-beta'])
def test_the_manifest_needs_a_release_version(project, version):
    (project / release.MANIFEST).write_text(json.dumps({'version': version}), encoding='utf-8')
    with pytest.raises(ValueError, match='major.minor.patch'):
        release.release_metadata(project)


def test_local_tag_checks_need_a_full_sha_and_a_free_version(project):
    with pytest.raises(ValueError, match='full commit SHA'):
        release.check_local_tag(project, '0.20.0', 'abc')
    tagged = type('Result', (), {'returncode': 0, 'stdout': 'f' * 40 + '\n'})
    with patch('tools.release.subprocess.run', return_value=tagged):
        with pytest.raises(ValueError, match='already tagged'):
            release.check_local_tag(project, '0.20.0', SOURCE)
        # The tag of exactly this commit is fine.
        tagged.stdout = SOURCE + '\n'
        release.check_local_tag(project, '0.20.0', SOURCE)
    broken = type('Result', (), {'returncode': 2, 'stdout': ''})
    with patch('tools.release.subprocess.run', return_value=broken), pytest.raises(ValueError, match='inspect local'):
        release.check_local_tag(project, '0.20.0', SOURCE)


def test_the_github_client_needs_credentials_and_follows_only_commit_tags():
    with pytest.raises(ValueError, match='token are required'):
        release.GitHub('', 'token')
    client = release.GitHub('owner/repository', 'token')
    answers = {'/git/ref/tags/v1.0.0': {'object': {'type': 'tag', 'sha': 'tag1'}},
               '/git/tags/tag1': {'object': {'type': 'commit', 'sha': SOURCE}},
               '/git/ref/tags/v2.0.0': {'object': {'type': 'tree', 'sha': 'tree'}}}
    with patch.object(client, 'request', side_effect=lambda path: answers.get(path)):
        assert client.tag_commit('v1.0.0') == SOURCE
        assert client.tag_commit('v9.9.9') is None
        with pytest.raises(ValueError, match='does not point to a commit'):
            client.tag_commit('v2.0.0')


def test_the_github_client_maps_only_a_missing_read_to_none():
    client = release.GitHub('owner/repository', 'token')

    def opener(status, method='GET'):
        error = HTTPError('url', status, 'error', {}, io.BytesIO(b'{}'))
        return type('Opener', (), {'open': lambda self, request, timeout=None: (_ for _ in ()).throw(error)})()
    with patch.object(client, 'opener', opener(404), create=True):
        assert client.request('/missing') is None
        with pytest.raises(HTTPError):
            client.request('/missing', 'POST', {})
    with patch.object(client, 'opener', opener(500), create=True), pytest.raises(HTTPError):
        client.request('/broken')


def test_a_release_target_needs_a_valid_version_and_its_own_commit():
    github = Repository()
    with pytest.raises(ValueError, match='Invalid release version'):
        release.check_target(github, '0.20', SOURCE)
    with pytest.raises(ValueError, match='full commit SHA'):
        release.check_target(github, '0.20.0', 'abc')
    with pytest.raises(ValueError, match='different commit'):
        release.check_target(github, '0.19.0', SOURCE)
    release.check_target(github, '0.19.0', BASE)


@pytest.mark.parametrize('existing', [
    {'tag_name': 'v0.19.0', 'draft': True, 'prerelease': False, 'body': 'old notes'},
    {'tag_name': 'v0.19.0', 'draft': False, 'prerelease': True, 'body': 'old notes'},
], ids=['draft', 'prerelease'])
def test_an_existing_draft_or_prerelease_is_never_published_over(existing):
    github = Repository()
    github.releases = [existing]
    with pytest.raises(ValueError, match='manual review'):
        release.publish_release(github, '0.19.0', 'old notes', BASE)
    assert not github.writes
