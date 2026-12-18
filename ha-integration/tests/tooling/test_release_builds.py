"""CI-generated versions, immutable source snapshots and safe publication retries."""
import json
from pathlib import Path

import pytest

from tools import release

from helpers.release import BASE, DRAFT, EMPTY, NOTES, plan, Repository, SOURCE

from helpers.common import ROOT


def test_draft_has_no_manual_release_version(project):
    version,notes=release.release_metadata(project)
    assert version is None
    assert 'automatic releases' in notes


@pytest.mark.parametrize('sections,expected',[
    ({**EMPTY,'Features':['- New feature.']},'0.20.0'),
    ({**EMPTY,'Bugfixes':['- Correction.']},'0.19.1'),
    ({**EMPTY,'Security':['- Security fix.']},'0.19.1'),
    ({**NOTES,'Breaking Changes':['- Incompatible API.']},'1.0.0'),
])
def test_version_increment_uses_only_new_category_entries(sections, expected):
    assert release.next_version('0.19.0',sections)==expected


def test_two_branch_builds_have_distinct_beta_versions_and_do_not_replace_latest_stable(project):
    github=Repository()
    for build in ('123','124'):
        build_plan=plan(project,github,build=build)
        assert build_plan['version']=='0.20.0b'+build
        result=release.publish_build(github,build_plan)
        assert result['prerelease'] is True
        assert result['make_latest']=='false'
    assert github.request('/releases/latest')['tag_name']=='v0.19.0'
    assert not any(path.endswith('/heads/main') for path,_ in github.writes)


@pytest.mark.parametrize('channel', ['stable', 'beta'])
def test_generated_tag_has_matching_manifest_date_history_and_checked_source_parent(project, channel):
    github=Repository();build_plan=plan(project,github,channel)
    version = '0.20.0' if channel == 'stable' else '0.20.0b123'
    result=release.publish_build(github,build_plan)
    target=github.tags['v'+version]
    assert target!=SOURCE
    assert github.commits[target]['parents']==[{'sha':SOURCE}]
    manifest=json.loads(github.files[target,release.MANIFEST])
    assert manifest=={'version':version,'requirements':['example==1']}
    assert '## '+version+' - 2026-11-17' in github.files[target,'CHANGELOG.md']
    assert '## 0.19.0' in github.files[target,'CHANGELOG.md']
    assert '## New Version' not in github.files[target,'CHANGELOG.md']
    assert result['prerelease'] is (channel == 'beta')
    assert result['make_latest'] == ('true' if channel == 'stable' else 'false')
    assert (project/'CHANGELOG.md').read_text(encoding='utf-8')==DRAFT
    assert json.loads((project/release.MANIFEST).read_text())['version']=='0.0.0'


@pytest.mark.parametrize('channel',['stable','beta'])
def test_retry_reuses_version_release_and_metadata_commit_even_on_a_different_day(project,channel):
    github=Repository();first=plan(project,github,channel)
    release.publish_build(github,first)
    count=len(github.writes)
    second=release.build_plan(project,github,SOURCE,channel,'123',first['origin']['branch'],today='2026-11-18')
    assert second['version']==first['version']
    assert second['origin']['date']=='2026-11-17'
    release.publish_build(github,second)
    assert len(github.writes)==count


def test_next_release_does_not_repeat_old_draft_bullets_or_feature_increment(project):
    github=Repository();release.publish_build(github,plan(project,github,'stable'))
    following='d'*40
    updated={**NOTES,'Bugfixes':['- Fix the next problem.']}
    text='# Changelog\n\n## New Version\n\n'+release.render_notes(updated)
    (project/'CHANGELOG.md').write_text(text,encoding='utf-8')
    github.files[following,'CHANGELOG.md']=text
    github.commits[following]={'sha':following,'tree':{'sha':'1'*40},'parents':[{'sha':SOURCE}]}
    build_plan=plan(project,github,'stable',source=following)
    assert build_plan['version']=='0.20.1'
    assert 'automatic releases' not in build_plan['notes']
    assert 'Fix the next problem' in build_plan['notes']
    assert '## 0.20.0' in build_plan['changelog']


def test_unreleased_tag_collision_is_skipped_without_retargeting_it(project):
    github=Repository();other='e'*40
    github.tags['v0.20.0']=other
    github.commits[other]={'sha':other,'parents':[]}
    assert plan(project,github,'stable')['version']=='0.21.0'
    assert github.tags['v0.20.0']==other


def test_working_copy_notes_cannot_be_published_under_an_older_source_sha(project):
    github=Repository();build_plan=plan(project,github)
    github.files[SOURCE,'CHANGELOG.md'] += '\nChanged source\n'
    with pytest.raises(ValueError,match='checked source'):
        release.publish_build(github,build_plan)
    assert not github.writes


def test_protected_main_and_fork_publication_are_not_bypassed_by_workflow():
    workflow=(ROOT/'.github/workflows/ci.yml').read_text()
    assert "github.event_name == 'push'" in workflow
    assert "github.repository == 'szech77/HA_EOS_Akkodoktor_Energiezentrale'" in workflow
    assert 'pull_request_target' not in workflow
    assert 'persist-credentials: false' in workflow
    github=release.GitHub('owner/repo','',read_only=True)
    with pytest.raises(ValueError,match='must not modify'):
        github.request('/releases','POST',{})


def test_missing_notes_divergent_sources_and_stable_branch_misuse_fail_closed(project):
    github=Repository();github.comparison='diverged'
    with pytest.raises(ValueError,match='latest stable source'):
        plan(project,github)
    with pytest.raises(ValueError,match='only originate from main'):
        release.build_plan(project,github,SOURCE,'stable',branch='feature/releases')
    (project/'CHANGELOG.md').write_text('# Changelog\n\n## New Version\n\n'+release.render_notes(EMPTY),encoding='utf-8')
    github.comparison='ahead'
    with pytest.raises(ValueError,match='no changes'):
        plan(project,github)


def test_squash_merged_stable_snapshot_allows_following_branch_release(project):
    github = Repository()
    release.publish_build(github, plan(project, github, 'stable'))
    following = 'd'*40
    text = '# Changelog\n\n## New Version\n\n'+release.render_notes(
        {**NOTES, 'Bugfixes':['- Fix the next problem.']})
    (project/'CHANGELOG.md').write_text(text, encoding='utf-8')
    github.files[following, 'CHANGELOG.md'] = text
    github.commits[following] = {'sha':following, 'tree':{'sha':'2'*40}, 'parents':[]}
    github.comparison = 'diverged'
    github.comparison_commits = [
        {'sha':'c'*40, 'commit':{'tree':github.commits[SOURCE]['tree']}},
        {'sha':following, 'commit':{'tree':github.commits[following]['tree']}},
    ]
    build_plan = plan(project, github, source=following)
    assert build_plan['version'] == '0.20.1b123'
    assert 'automatic releases' not in build_plan['notes']
    assert 'Fix the next problem' in build_plan['notes']
    assert '## New Version' not in build_plan['changelog']
    assert '## 0.20.0 - 2026-11-17' in build_plan['changelog']


@pytest.mark.parametrize('status,trees', [
    ('diverged', ['2'*40]),  # Stable changes are absent from every branch snapshot.
    ('diverged', [None]),  # Missing tree data must not count as equivalence.
    ('behind', ['1'*40]),  # An older branch still needs the stable source.
    ('unknown', ['1'*40]),
])
def test_non_equivalent_branch_snapshots_remain_blocked(project, status, trees):
    github = Repository()
    github.comparison = status
    github.comparison_commits = [{'commit':{'tree':{'sha':tree}}} for tree in trees]
    with pytest.raises(ValueError, match='latest stable source'):
        plan(project, github)
    assert not github.writes


def test_equivalent_snapshot_is_found_after_first_comparison_page(project):
    github = Repository()
    github.comparison = 'diverged'
    github.comparison_commits = [{'commit':{'tree':{'sha':'2'*40}}} for _ in range(100)]
    github.comparison_commits.append({'commit':{'tree':github.commits[BASE]['tree']}})
    assert plan(project, github)['version'] == '0.20.0b123'
    github.comparison_commits.pop()
    with pytest.raises(ValueError, match='latest stable source'):
        plan(project, github)


def test_first_publication_preserves_version_floor_from_archived_history(project):
    github=Repository();github.releases=[];github.tags={}
    assert plan(project,github,'stable')['version']=='0.20.0'


def test_partial_publication_resumes_existing_tag_without_creating_another_commit(project):
    github=Repository();first=plan(project,github)
    release.publish_build(github,first)
    github.releases.pop()  # A release API failure after creating the tag.
    count=len(github.commits)
    second=plan(project,github)
    release.publish_build(github,second)
    assert len(github.commits)==count
    assert github.releases[-1]['tag_name']=='v0.20.0b123'


def test_published_notes_and_source_parent_cannot_be_replaced(project):
    github=Repository();first=plan(project,github)
    release.publish_build(github,first)
    github.releases[-1]['body']='Different published notes'
    with pytest.raises(ValueError,match='not overwritten'):
        release.publish_build(github,plan(project,github))
    target=github.tags['v0.20.0b123']
    github.commits[target]['parents']=[{'sha':BASE}]
    with pytest.raises(ValueError,match='directly follow'):
        plan(project,github)


@pytest.mark.parametrize('text',[
    '## New Version\n### Features\n- Feature\n',
    DRAFT+'\n## New Version\n'+release.render_notes(NOTES),
    DRAFT.replace('### Security','### Features'),
])
def test_malformed_draft_is_rejected(text):
    with pytest.raises(ValueError,match='New Version'):
        release.draft_sections(text)


WORKFLOW = 'steps:\n  - uses: actions/checkout@{sha} # v{version}\n'


def dependencies(root, github, old, new, path='requirements-test.txt'):
    github.files[(BASE, path)] = old
    target = root/path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(new, encoding='utf-8')


def only_released_draft(root):
    (root/'CHANGELOG.md').write_text('# Changelog\n\n## New Version\n\n'+release.render_notes(EMPTY)
                                     +'\n## 0.19.0 - 2026-11-16\n\n'+release.render_notes(EMPTY), encoding='utf-8')


def test_dependency_patch_update_without_entry_gets_an_automatic_bugfix_note(project):
    github = Repository()
    only_released_draft(project)
    with pytest.raises(ValueError, match='no changes'):
        plan(project, github)
    # The Dependabot case: only the pin changes, nobody wrote a changelog entry.
    dependencies(project, github, 'homeassistant==2026.11.1\npytest==9.2.0\n', 'homeassistant==2026.11.2\npytest==9.2.0\n')
    result = plan(project, github, 'stable')
    assert result['version'] == '0.19.1'
    assert ('- Abhängigkeit `homeassistant` von 2026.11.1 auf 2026.11.2 aktualisiert '
            '(`requirements-test.txt`); automatisch erfasst.') in result['notes']


def test_own_entry_wins_and_minor_updates_and_actions_are_covered_once(project):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, 'bandit==1.9.4\npip-audit==2.10.1\n', 'bandit==1.10.0\npip-audit==2.10.1\n', 'requirements-dev.txt')
    old, new = WORKFLOW.format(sha='1'*40, version='7.0.1'), WORKFLOW.format(sha='2'*40, version='7.0.2')
    for name in ('ci.yml', 'other.yml'):
        dependencies(project, github, old, new, '.github/workflows/'+name)
    notes = plan(project, github)['notes']
    assert '`bandit` von 1.9.4 auf 1.10.0' in notes
    assert notes.count('GitHub Action `actions/checkout` von 7.0.1 auf 7.0.2 aktualisiert (CI)') == 1
    # A written entry naming the dependency replaces the generated one.
    text = (project/'CHANGELOG.md').read_text(encoding='utf-8').replace(
        '### Bugfixes\n\n- Keine.', '### Bugfixes\n\n- Bandit 1.10.0 meldet zusätzlich unsichere Temporärdateien.', 1)
    (project/'CHANGELOG.md').write_text(text, encoding='utf-8')
    notes = plan(project, github, build='124')['notes']
    assert 'Bandit 1.10.0 meldet' in notes and '`bandit` von' not in notes


@pytest.mark.parametrize('suffix', ['yml', 'yaml'])
def test_sha_only_dependabot_action_update_gets_a_patch_without_a_written_entry(project, suffix):
    github = Repository()
    only_released_draft(project)
    old = '86d4564712fa02543c808e3a693dd04f9d3f8361'
    new = '07f46fd2e19967768b5fd3000f91f857452b767c'
    for name in ('ci', 'other'):
        dependencies(project, github, f'steps:\n  - uses: home-assistant/actions/hassfest@{old}\n',
                     f'steps:\n  - uses: home-assistant/actions/hassfest@{new}\n',
                     f'.github/workflows/{name}.{suffix}')
    result = plan(project, github, 'stable')
    assert result['version'] == '0.19.1'
    entry = f'- GitHub Action `home-assistant/actions/hassfest` von Commit `{old}` auf Commit `{new}` aktualisiert (CI); automatisch erfasst.'
    assert result['notes'].count(entry) == 1
    assert not github.writes  # The PR check calculates notes; it never edits the PR or publishes.
    original = (project/'CHANGELOG.md').read_text(encoding='utf-8')
    github.files[(SOURCE, 'CHANGELOG.md')] = original
    published = plan(project, github, 'stable')
    release.publish_build(github, published)
    assert entry in github.releases[-1]['body']
    assert (project/'CHANGELOG.md').read_text(encoding='utf-8') == original
    assert published['origin']['source_changelog_sha256'] == release.hashlib.sha256(original.encode()).hexdigest()


@pytest.mark.parametrize('old_comment,new_comment', [('', ' # 2026.11.0'),
                                                       (' # master', ' # master'),
                                                       (' # v7.0.1', ' # v7.0.1')])
def test_action_commit_updates_are_not_lost_when_a_version_comment_is_absent_or_unchanged(project, old_comment, new_comment):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, 'steps:\n  - uses: owner/action@'+'1'*40+old_comment+'\n',
                 'steps:\n  - uses: owner/action@'+'2'*40+new_comment+'\n', '.github/workflows/ci.yml')
    assert 'von Commit `'+ '1'*40+'` auf Commit `'+ '2'*40+'`' in plan(project, github)['notes']


def test_action_pin_parsing_ignores_comments_floating_refs_and_short_hashes():
    text = '\n'.join(['# - uses: owner/disabled@'+'1'*40,
                       '- uses: owner/floating@master', '- uses: owner/short@1234567',
                       '- uses: owner/too_long@'+'1'*41,
                       '- uses: "owner/action@'+'A'*40+'" # v7.0.1',
                       '- uses: \'owner/action@'+'b'*40+'\''])
    assert release._actions(text) == {'owner/action': (('a'*40, '7.0.1'), ('b'*40, ''))}


def test_an_action_comment_edit_without_a_commit_change_is_not_a_dependency_update():
    path = '.github/workflows/ci.yml'
    pin = '- uses: owner/action@'+'1'*40
    assert release.dependency_changes({path: pin+' # v1.2.3\n'}, {path: pin+'\n'}) == []


@pytest.mark.parametrize('new_version', ['7.0.2', '8.0.0'])
def test_repeated_commit_updates_merge_version_information_without_hiding_majors(project, new_version):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, '- uses: actions/checkout@'+'1'*40+'\n',
                 '- uses: actions/checkout@'+'2'*40+'\n', '.github/workflows/a.yml')
    dependencies(project, github, WORKFLOW.format(sha='1'*40, version='7.0.1'),
                 WORKFLOW.format(sha='2'*40, version=new_version), '.github/workflows/b.yml')
    if new_version.startswith('8'):
        with pytest.raises(ValueError, match='actions/checkout.*needs its own changelog entry'):
            plan(project, github)
    else:
        notes = plan(project, github)['notes']
        assert notes.count('GitHub Action `actions/checkout`') == 1
        assert notes.count('1'*40) == 1 and notes.count('2'*40) == 1


def test_versioned_action_major_changes_still_require_an_own_entry(project):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, WORKFLOW.format(sha='1'*40, version='7.0.1'),
                 WORKFLOW.format(sha='2'*40, version='8.0.0'), '.github/workflows/ci.yml')
    with pytest.raises(ValueError, match='actions/checkout.*needs its own changelog entry'):
        plan(project, github)


def test_a_reviewed_entry_overrides_the_automatic_commit_note(project):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, '- uses: owner/action@'+'1'*40+'\n',
                 '- uses: owner/action@'+'2'*40+'\n', '.github/workflows/ci.yml')
    text = (project/'CHANGELOG.md').read_text(encoding='utf-8').replace(
        '### Bugfixes\n\n- Keine.', '### Bugfixes\n\n- owner/action: reviewed compatibility adjustment.', 1)
    (project/'CHANGELOG.md').write_text(text, encoding='utf-8')
    notes = plan(project, github)['notes']
    assert 'reviewed compatibility adjustment' in notes and 'von Commit' not in notes


@pytest.mark.parametrize('old,new', [('homeassistant==2026.11.2', 'homeassistant==2026.12.0'),
                                     ('pytest==9.2.0', 'pytest==10.0.0'), ('pytest==9.2.0', 'pytest==main')])
def test_major_or_unreadable_dependency_updates_need_an_own_entry(project, old, new):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, old+'\n', new+'\n')
    with pytest.raises(ValueError, match='needs its own changelog entry'):
        plan(project, github)
    name = old.split('==')[0]
    text = (project/'CHANGELOG.md').read_text(encoding='utf-8').replace(
        '### Bugfixes\n\n- Keine.', f'### Bugfixes\n\n- {name} auf die neue Hauptversion umgestellt.', 1)
    (project/'CHANGELOG.md').write_text(text, encoding='utf-8')
    assert 'neue Hauptversion' in plan(project, github)['notes']


def test_added_removed_or_unchanged_dependencies_create_no_entry():
    previous = {'requirements-test.txt': 'pytest==9.2.0\nold==1.0\n', '.github/workflows/ci.yml': WORKFLOW.format(sha='1'*40, version='7.0.1')}
    current = {'requirements-test.txt': 'pytest==9.2.0\nnew==2.0\n', '.github/workflows/ci.yml': WORKFLOW.format(sha='1'*40, version='7.0.1')}
    assert release.dependency_changes(current, previous) == []


def test_dependency_notes_keep_the_checked_changelog_for_publication(project):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, 'pytest==9.2.0\n', 'pytest==9.2.1\n')
    workflow = '.github/workflows/ci.yml'
    dependencies(project, github, WORKFLOW.format(sha='1'*40, version='7.0.1'), WORKFLOW.format(sha='1'*40, version='7.0.1'), workflow)
    text = (project/'CHANGELOG.md').read_text(encoding='utf-8')
    github.files[(SOURCE, 'CHANGELOG.md')] = text
    result = plan(project, github)
    # The provenance must hash the source changelog, not a dependency file read for the comparison.
    assert result['origin']['source_changelog_sha256'] == release.hashlib.sha256(text.encode()).hexdigest()
    release.publish_build(github, result)
    assert github.tags['v'+result['version']]


def package(**versions):
    return json.dumps({'dependencies':{'vue':versions.get('vue', '3.5.45')},
                       'devDependencies':{'vite':versions.get('vite', '8.3.6'), 'local':'file:../tool'}})


def test_frontend_package_updates_get_automatic_notes_and_majors_need_an_entry(project):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github, package(), package(vue='3.5.46'), release.FRONTEND_PACKAGE)
    assert '`vue` von 3.5.45 auf 3.5.46 aktualisiert (`frontend/package.json`)' in plan(project, github)['notes']
    dependencies(project, github, package(), package(vite='9.0.0'), release.FRONTEND_PACKAGE)
    with pytest.raises(ValueError, match='vite 8.3.6 -> 9.0.0 needs its own changelog entry'):
        plan(project, github, build='124')


def test_npm_ranges_and_invalid_package_files_are_not_treated_as_pins():
    assert release._npm('{"dependencies":{"a":"^1.0.0","b":"1.2.3","c":"file:../c"}}') == {'b':'1.2.3'}
    assert release._npm(json.dumps({'devDependencies': {
        'ranged': 'npm:typescript@^7.0.2', 'tagged': 'npm:typescript@latest',
        'scoped_range': 'npm:@typescript/typescript6@~6.0.2',
        'missing_version': 'npm:@typescript/typescript6', 'invalid': 'npm:typescript@7.0.2/extra',
    }})) == {}
    assert release._npm('not json') == {}


@pytest.mark.parametrize('name,target,old,new', [
    ('typescript', '@typescript/typescript6', '6.0.2', '6.0.3'),
    ('@typescript/native', 'typescript', '7.0.2', '7.1.0'),
])
def test_exact_npm_alias_updates_get_automatic_release_notes(project, name, target, old, new):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github,
                 json.dumps({'devDependencies': {name: f'npm:{target}@{old}'}}),
                 json.dumps({'devDependencies': {name: f'npm:{target}@{new}'}}),
                 release.FRONTEND_PACKAGE)
    result = plan(project, github, 'stable')
    assert result['version'] == '0.19.1'
    assert f'`{name}` von {old} auf {new} aktualisiert (`frontend/package.json`)' in result['notes']


@pytest.mark.parametrize('name,old,new', [
    ('typescript', '5.9.3', 'npm:@typescript/typescript6@6.0.2'),
    ('@typescript/native', 'npm:typescript@7.0.2', 'npm:typescript@8.0.0'),
])
def test_npm_alias_major_updates_need_an_own_entry(project, name, old, new):
    github = Repository()
    only_released_draft(project)
    dependencies(project, github,
                 json.dumps({'devDependencies': {name: old}}),
                 json.dumps({'devDependencies': {name: new}}), release.FRONTEND_PACKAGE)
    with pytest.raises(ValueError, match='needs its own changelog entry'):
        plan(project, github)
    text = (project/'CHANGELOG.md').read_text(encoding='utf-8').replace(
        '### Bugfixes\n\n- Keine.', f'### Bugfixes\n\n- {name} auf die neue Hauptversion umgestellt.', 1)
    (project/'CHANGELOG.md').write_text(text, encoding='utf-8')
    assert 'neue Hauptversion' in plan(project, github)['notes']


def built(root, files={'eos-vue.js':'globalThis.EosForecast={};'}):
    folder = root/release.BUNDLE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder/name).write_text(content, encoding='utf-8')


def test_publishing_requires_the_built_frontend_bundle(project):
    with pytest.raises(ValueError, match='npm run build'):
        release.bundle_files(project)
    built(project, {'notes.txt':'ignored'})
    with pytest.raises(ValueError, match='npm run build'):
        release.bundle_files(project)
    built(project)
    assert release.bundle_files(project) == {release.BUNDLE_ENTRY:'globalThis.EosForecast={};'}


def test_the_release_commit_ships_the_built_bundle_with_its_provenance(project):
    github = Repository()
    built(project)
    bundle = release.bundle_files(project)
    result = plan(project, github)
    release.publish_build(github, result, bundle)
    target = github.tags['v'+result['version']]
    assert github.files[target, release.BUNDLE_ENTRY] == 'globalThis.EosForecast={};'
    origin = json.loads(github.files[target, release.ORIGIN])
    assert origin['bundle_sha256'] == release._bundle_digest(bundle)
    # A retry of the same run resumes the published release instead of building a second one.
    writes = len(github.writes)
    release.publish_build(github, plan(project, github), bundle)
    assert not any(path in ('/git/trees', '/git/commits') for path, _ in github.writes[writes:])


def test_bundle_files_cannot_overwrite_other_release_paths(project):
    github = Repository()
    with pytest.raises(ValueError, match='inside the built frontend folder'):
        release.publish_build(github, plan(project, github), {release.MANIFEST:'{}'})
    assert not github.writes
