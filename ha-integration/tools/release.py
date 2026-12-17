"""Validate release metadata and publish a GitHub release after integration validation."""
import argparse
import base64
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo


SECTIONS = ("Features", "Bugfixes", "Breaking Changes", "Security")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
BUILD_VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:b[1-9][0-9]*)?\Z')
MANIFEST = 'custom_components/eos_energiezentrale/manifest.json'
ORIGIN = '.release-source.json'
# The original repository; its stable releases define which draft bullets are released.
DEFAULT_REPOSITORY = 'szech77/HA_EOS_Akkodoktor_Energiezentrale'
# Pinned dependencies whose patch/minor or unversioned commit updates get release notes.
REQUIREMENTS = ('requirements-dev.txt', 'requirements-test.txt')
FRONTEND_PACKAGE = 'frontend/package.json'
# Built panel assets (npm run build in frontend/); not in the source tree, added to the release commit.
BUNDLE_DIR = 'custom_components/eos_energiezentrale/panel/web/vue'
BUNDLE_ENTRY = BUNDLE_DIR + '/eos-vue.js'
BUNDLE_SUFFIXES = ('.js', '.css')
WORKFLOWS = '.github/workflows'
PIN = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)', re.MULTILINE)
ACTION = re.compile(r'''^[ \t]*(?:-[ \t]+)?uses:[ \t]*["']?([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([0-9a-fA-F]{40})["']?[ \t]*(?:#[ \t]*(.*))?$''', re.MULTILINE)


def draft_sections(text):
    """Only the first New Version section is editable release input."""
    headings = list(re.finditer(r'^## (.+)$', text, re.MULTILINE))
    drafts = [item for item in headings if item[1].strip() == 'New Version']
    if not drafts:
        return None
    if len(drafts) != 1 or headings[0] != drafts[0]:
        raise ValueError('New Version must occur once, before the released history')
    body = text[drafts[0].end():headings[1].start() if len(headings) > 1 else len(text)]
    categories = list(re.finditer(r'^### (.+)\s*$', body, re.MULTILINE))
    if len(categories) != len(SECTIONS) or {item[1].strip() for item in categories} != set(SECTIONS):
        raise ValueError('New Version needs all four unique changelog categories')
    result = {}
    for index, item in enumerate(categories):
        content = body[item.end():categories[index+1].start() if index+1 < len(categories) else len(body)].strip()
        if not content or not content.startswith('- '):
            raise ValueError('Changelog categories need bullet entries or - Keine.')
        entries = [entry.strip() for entry in re.split(r'(?m)(?=^- )', content) if entry.strip()]
        result[item[1].strip()] = [entry for entry in entries if entry not in ('- Keine.', '- None.')]
    return result


def render_notes(sections):
    return '\n\n'.join('### '+key+'\n\n'+('\n'.join(sections[key]) or '- Keine.') for key in SECTIONS)+'\n'


def added_notes(current, previous):
    """Already released draft bullets must not cause another feature bump."""
    result = {}
    for key in SECTIONS:
        old = Counter((previous or {}).get(key, []))
        result[key] = []
        for entry in current[key]:
            if old[entry]:
                old[entry] -= 1
            else:
                result[key].append(entry)
    return result


def _pins(text):
    return {name.lower().replace('_', '-'): version for name, version in PIN.findall(text or '')}


def _npm(text):
    """Exact npm versions, including aliases; ranges are not pins and are ignored."""
    try:
        package = json.loads(text or '{}')
    except ValueError:
        return {}
    result = {}
    for group in ('dependencies', 'devDependencies'):
        for name, version in (package.get(group) or {}).items():
            if isinstance(version, str) and version.startswith('npm:'):
                alias = re.fullmatch(r'npm:(?:@[^/@\s]+/)?[^/@\s]+@([0-9][0-9A-Za-z.+-]*)', version)
                version = alias[1] if alias else None
            if isinstance(version, str) and re.fullmatch(r'[0-9][0-9A-Za-z.+-]*', version):
                result[name] = version
    return result


def _actions(text):
    result = {}
    for name, commit, comment in ACTION.findall(text or ''):
        version = re.match(r'v?([0-9][^\s]*)', comment)
        result.setdefault(name, set()).add((commit.lower(), version[1] if version else ''))
    return {name: tuple(sorted(pins)) for name, pins in result.items()}


def _major(version):
    """Release line of a version: the major number, or year and month for calendar versions."""
    parts = re.findall(r'\d+', version)
    if not parts:
        return None
    return tuple(parts[:2]) if int(parts[0]) >= 1000 else (parts[0],)


def dependency_changes(current, previous):
    """Changed pinned dependencies between two snapshots {path: text}: (kind, name, old, new, path)."""
    changes = []
    for path in sorted(set(current) & set(previous)):
        parse = _actions if path.startswith(WORKFLOWS) else _npm if path == FRONTEND_PACKAGE else _pins
        kind = 'action' if path.startswith(WORKFLOWS) else 'package'
        old, new = parse(previous[path]), parse(current[path])
        for name in sorted(set(old) & set(new)):
            if kind == 'action' and {pin[0] for pin in old[name]} == {pin[0] for pin in new[name]}:
                continue  # A comment edit is not a different checked-out action.
            if old[name] != new[name]:
                changes.append((kind, name, old[name], new[name], path))
    # One action used in several workflows is one update.
    unique = {}
    for change in changes:
        kind, name, old, new, path = change
        if kind == 'action':
            key = (kind, name, *(tuple(sorted({pin[0] for pin in pins})) for pins in (old, new)))
            previous_change = unique.get(key)
            if previous_change:
                old = tuple(sorted(set(old) | set(previous_change[2])))
                new = tuple(sorted(set(new) | set(previous_change[3])))
                path = previous_change[4]
            unique[key] = kind, name, old, new, path
        else:
            unique.setdefault(change[:4], change)
    return list(unique.values())


def dependency_notes(changes, sections):
    """Notes for patch/minor versions and SHA-only action updates without an own entry.

    A major update (or an unreadable version) without an entry that names the dependency
    stops the release: it needs a reviewed description, not a generated one."""
    written = '\n'.join(entry for entries in sections.values() for entry in entries).lower()
    notes = []
    for kind, name, old, new, path in changes:
        if name.lower() in written:
            continue
        if kind == 'action':
            versions = [version for _, version in (*old, *new) if version]
            majors = {_major(version) for version in versions}
            if None in majors or len(majors) > 1:
                raise ValueError(f'Major dependency update {name} needs its own changelog entry')
            old_versions, new_versions = ({version for _, version in pins} for pins in (old, new))
            if '' not in old_versions | new_versions and old_versions != new_versions:
                before, after = (', '.join(sorted(values)) for values in (old_versions, new_versions))
                detail = f'von {before} auf {after}'
            else:
                before, after = (', '.join(f'`{commit}`' for commit in sorted({pin[0] for pin in pins})) for pins in (old, new))
                detail = f'von Commit {before} auf Commit {after}'
            notes.append(f'- GitHub Action `{name}` {detail} aktualisiert (CI); automatisch erfasst.')
            continue
        if _major(old) is None or _major(old) != _major(new):
            raise ValueError(f'Major dependency update {name} {old} -> {new} needs its own changelog entry')
        notes.append(f'- Abhängigkeit `{name}` von {old} auf {new} aktualisiert (`{path}`); automatisch erfasst.')
    return notes


def dependency_files(read):
    """Dependency snapshot {path: text}; ``read(path)`` returns a file's text or None."""
    files = {path: read(path) for path in (*REQUIREMENTS, FRONTEND_PACKAGE, *read(WORKFLOWS + '/'))}
    return {path: content for path, content in files.items() if content is not None}


def next_version(base, sections):
    major, minor, patch = map(int, base.split('.'))
    if sections['Breaking Changes']:
        return f'{major+1}.0.0'
    if sections['Features']:
        return f'{major}.{minor+1}.0'
    return f'{major}.{minor}.{patch+1}'


def version_history(text):
    first = re.search(r'^## \d+\.\d+\.\d+', text, re.MULTILINE)
    return text[first.start():].strip() if first else ''


def file_at(github, ref, path):
    data = github.request('/contents/'+quote(path, safe='/')+'?ref='+quote(ref, safe=''))
    if data is None:
        return None
    if data.get('encoding') != 'base64' or data.get('type') != 'file':
        raise ValueError('GitHub did not return a versioned release input file')
    return base64.b64decode(''.join(data['content'].splitlines()), validate=True).decode('utf-8').replace('\r\n','\n')


def source_origin(github, tag, target):
    content = file_at(github, target, ORIGIN)
    if content is None:
        return {'source_commit': target}  # Releases created before CI versioning.
    origin = json.loads(content)
    if (origin.get('version') != tag.removeprefix('v')
            or not re.fullmatch(r'[0-9a-f]{40}', origin.get('source_commit', ''))):
        raise ValueError('Invalid release provenance')
    commit = github.request('/git/commits/'+target)
    if [parent['sha'] for parent in commit['parents']] != [origin['source_commit']]:
        raise ValueError('Release metadata commit must directly follow its checked source')
    return origin


def stable_baseline(github):
    """Retain released bullets even after a source draft has been cleaned."""
    latest = github.request('/releases/latest')
    if latest is None:
        return None
    tag = latest['tag_name']
    version = tag.removeprefix('v')
    if not VERSION.fullmatch(version) or latest.get('prerelease') or latest.get('draft'):
        raise ValueError('Latest stable release has invalid metadata')
    target = github.tag_commit(tag)
    source = source_origin(github, tag, target)['source_commit']
    previous_text = file_at(github, source, 'CHANGELOG.md')
    if previous_text is None:
        raise ValueError('Previous release source changelog is missing')
    released_text = file_at(github, target, 'CHANGELOG.md') or previous_text
    snapshots = [draft_sections(previous_text) or {}]
    headings = list(re.finditer(r'^## \d+\.\d+\.\d+(?: - \d{4}-\d{2}-\d{2})?\s*$',
                                released_text, re.MULTILINE))
    for index, heading in enumerate(headings):
        end = headings[index+1].start() if index+1 < len(headings) else len(released_text)
        snapshots.append(draft_sections('## New Version\n'+released_text[heading.end():end]))
    known = {key:Counter() for key in SECTIONS}
    for snapshot in snapshots:
        for key in SECTIONS:
            known[key] |= Counter(snapshot.get(key, []))
    return {'version':version, 'source':source, 'history':version_history(released_text),
            'notes':{key:list(value.elements()) for key,value in known.items()}}


def includes_stable_source(github, latest_source, source):
    """Accept ancestry or an identical full tree before a squash/rebase merge."""
    path = '/compare/'+latest_source+'...'+source
    comparison = github.request(path+'?per_page=100&page=1')
    if not comparison:
        return False
    if comparison.get('status') in ('ahead', 'identical'):
        return True
    if comparison.get('status') != 'diverged':
        return False
    stable = github.request('/git/commits/'+latest_source)
    tree = (stable or {}).get('tree', {}).get('sha', '')
    if not re.fullmatch(r'[0-9a-f]{40}', tree):
        return False
    page = 1
    while comparison:
        # Compare returns only commits reachable from source but not latest_source.
        # A matching full tree proves the branch contains the stable snapshot even
        # when GitHub assigned a different SHA while merging it into main.
        commits = comparison.get('commits', [])
        if any(item.get('commit', {}).get('tree', {}).get('sha') == tree for item in commits):
            return True
        if len(commits) < 100:
            return False
        page += 1
        comparison = github.request(path+'?per_page=100&page='+str(page))
    return False


def cleaned_changelog(text, baseline):
    """The changelog without draft bullets of the latest stable release and with the complete
    numbered history of its release tag, or None if unchanged.

    The tag's history is authoritative: it is what every release shipped. Numbered sections
    are never written by hand (see AGENTS.md), so the source history is only an older copy."""
    current = draft_sections(text or '')
    if current is None:
        raise ValueError('Changelog cleanup requires New Version')
    remaining = added_notes(current, baseline['notes'])
    history = (baseline.get('history') or '').strip() or version_history(text)
    headings = list(re.finditer(r'^## (.+)$', text, re.MULTILINE))
    result = text[:headings[0].end()]+'\n\n'+render_notes(remaining)+('\n'+history+'\n' if history else '')
    return None if result == text else result


def draft_only_removed(old, new):
    """True when ``new`` differs from ``old`` only by draft bullets removed from New Version
    and by released sections placed before the otherwise unchanged numbered history."""
    before, after = draft_sections(old or ''), draft_sections(new or '')
    if before is None or after is None:
        return False
    head = lambda text: text[:re.search(r'^## ', text, re.MULTILINE).start()]
    old_history, new_history = version_history(old), version_history(new)
    extended = new_history == old_history or bool(old_history) and new_history.endswith('\n'+old_history)
    return head(old) == head(new) and extended and not any(added_notes(after, before).values())


def reusable_checks(github, commit, jobs):
    """The checked parent whose results also hold for ``commit``, or None.

    A draft cleanup commit changes only the released bullets of New Version. Its code
    is that of its single parent, so the parent's successful test, security and
    integration jobs of a push or dispatch run (both check exactly that commit) apply.
    Anything else, including an unexpected API answer, returns None: run everything.
    """
    if not re.fullmatch(r'[0-9a-f]{40}', commit or '') or not jobs:
        raise ValueError('Reusing checks needs a full commit SHA and job names')
    try:
        parents = [row['sha'] for row in (github.request('/git/commits/'+commit) or {}).get('parents', [])]
        if len(parents) != 1:
            return None
        parent = parents[0]
        comparison = github.request('/compare/'+parent+'...'+commit) or {}
        if (comparison.get('status') != 'ahead' or comparison.get('ahead_by') != 1
                or [row.get('filename') for row in comparison.get('files', [])] != ['CHANGELOG.md']):
            return None
        if not draft_only_removed(file_at(github, parent, 'CHANGELOG.md'), file_at(github, commit, 'CHANGELOG.md')):
            return None
        runs = github.request('/actions/runs?head_sha='+parent+'&per_page=50') or {}
        for run in runs.get('workflow_runs', []):
            if (run.get('head_sha') != parent or run.get('event') not in ('push', 'workflow_dispatch')
                    or run.get('path') != WORKFLOWS+'/ci.yml'):
                continue
            listed = github.request('/actions/runs/'+str(int(run['id']))+'/jobs?per_page=100') or {}
            results = {row.get('name'): row.get('conclusion') for row in listed.get('jobs', [])}
            if all(results.get(name) == 'success' for name in jobs):
                return parent
    except (HTTPError, OSError, KeyError, TypeError, ValueError):
        return None
    return None


def clean_local_changelog(root, github, git=None):
    """Clean the local draft before the first push, as the CI would; True if changed."""
    baseline = stable_baseline(github)
    if baseline is None:
        return False
    run = git or (lambda *args: subprocess.run(['git', *args], cwd=root, capture_output=True, text=True,
                                               check=False).returncode)  # nosec B603 B607
    if run('merge-base', '--is-ancestor', baseline['source'], 'HEAD') != 0:
        raise ValueError('Update the branch with the latest stable source (git fetch, merge origin/main) first')
    path = Path(root)/'CHANGELOG.md'
    raw = path.read_bytes().decode('utf-8')
    cleaned = cleaned_changelog(raw.replace('\r\n', '\n'), baseline)
    if cleaned is None:
        return False
    # Keep the file's line endings so only the removed bullets show in the diff.
    path.write_bytes(cleaned.replace('\n', '\r\n' if '\r\n' in raw else '\n').encode('utf-8'))
    return True


def clean_branch_changelog(github, source, branch):
    """Remove stable bullets with a fast-forward commit and recheck its head."""
    if not re.fullmatch(r'[0-9a-f]{40}', source or ''):
        raise ValueError('Changelog cleanup needs a full source SHA')
    if not re.fullmatch(r'(?:feature|bug|bugfix)/[^\s\x00-\x1f]+', branch or ''):
        raise ValueError('Changelog cleanup is restricted to working branches')
    text = file_at(github, source, 'CHANGELOG.md')
    if draft_sections(text or '') is None:
        raise ValueError('Changelog cleanup requires New Version')
    baseline = stable_baseline(github)
    if baseline is None:
        return None
    if not includes_stable_source(github, baseline['source'], source):
        raise ValueError('Update the branch with the latest stable source before cleanup')
    cleaned = cleaned_changelog(text, baseline)
    if cleaned is None:
        return None
    ref = 'heads/'+quote(branch, safe='')
    head = github.request('/git/ref/'+ref)['object']['sha']
    original = github.request('/git/commits/'+source)
    if head != source:
        # Retry dispatch after a successful ref update followed by an API failure.
        commit = github.request('/git/commits/'+head)
        comparison = github.request('/compare/'+source+'...'+head)
        if ([parent['sha'] for parent in commit['parents']] != [source]
                or [item['filename'] for item in comparison.get('files', [])] != ['CHANGELOG.md']
                or file_at(github, head, 'CHANGELOG.md') != cleaned):
            raise ValueError('Branch advanced; cleanup must not overwrite newer commits')
        target = head
    else:
        tree = github.request('/git/trees', 'POST', {'base_tree':original['tree']['sha'], 'tree':[
            {'path':'CHANGELOG.md', 'mode':'100644', 'type':'blob', 'content':cleaned}]})
        commit = github.request('/git/commits', 'POST', {
            'message':'Sync changelog with the released history', 'tree':tree['sha'], 'parents':[source]})
        target = commit['sha']
        # GitHub rejects a concurrent, diverging branch update. Never force-push.
        github.request('/git/refs/'+ref, 'PATCH', {'sha':target, 'force':False})
    # GITHUB_TOKEN pushes do not trigger push workflows; dispatch checks explicitly.
    # Dispatch runs do not publish or clean again, so this creates no release loop.
    github.request('/actions/workflows/ci.yml/dispatches', 'POST', {'ref':branch})
    return target


def build_plan(root, github, source, channel, beta_number=None, branch='main', today=None):
    if not re.fullmatch(r'[0-9a-f]{40}', source or '') or channel not in ('stable', 'beta'):
        raise ValueError('Release needs a full source SHA and a stable/beta channel')
    if not isinstance(branch, str) or not branch or len(branch) > 255 or any(ord(char) < 32 for char in branch):
        raise ValueError('Invalid branch label')
    if channel == 'stable' and branch != 'main':
        raise ValueError('Stable releases may only originate from main')
    if channel == 'beta' and not re.fullmatch(r'[1-9][0-9]{0,24}', beta_number or ''):
        raise ValueError('Beta builds need the unique numeric GitHub run ID')
    text = (root/'CHANGELOG.md').read_text(encoding='utf-8')
    current = draft_sections(text)
    if current is None:
        raise ValueError('Automatic releases require a New Version changelog section')
    baseline = stable_baseline(github)
    previous, base, history = None, '0.0.0', version_history(text)
    if baseline is not None:
        base, previous, history = baseline['version'], baseline['notes'], baseline['history']
        if not includes_stable_source(github, baseline['source'], source):
            raise ValueError('Update the branch with the latest stable source before releasing')
    refs = github.request('/git/matching-refs/tags/v') or []
    versions = {item['ref'].removeprefix('refs/tags/v'):item['object']['sha'] for item in refs
                if item['ref'].startswith('refs/tags/v') and BUILD_VERSION.fullmatch(item['ref'][11:])}
    # Resume a complete or partially published run, including retries on a later day.
    for version, target in versions.items():
        candidate = (channel == 'beta' and version.endswith('b'+str(beta_number)) or
                     channel == 'stable' and VERSION.fullmatch(version) and
                     tuple(map(int, version.split('.'))) >= tuple(map(int, base.split('.'))))
        if not candidate:
            continue
        resolved_target = github.tag_commit('v'+version)
        origin = source_origin(github, 'v'+version, resolved_target)
        if origin.get('source_commit') == source and origin.get('channel') == channel:
            release_text = file_at(github, resolved_target, 'CHANGELOG.md')
            notes = notes_for_version(release_text, version)
            if hashlib.sha256(notes.encode()).hexdigest() != origin.get('notes_sha256'):
                raise ValueError('Release notes do not match their provenance')
            return {'version':version, 'notes':notes, 'origin':origin, 'target':resolved_target}
        if channel == 'beta':
            raise ValueError('This beta run number already belongs to a different source')
    sections = added_notes(current, previous)
    if baseline is not None:
        # Dependency updates since the last stable source, e.g. from Dependabot.
        def local(path):
            if path.endswith('/'):
                folder = root/path
                return [f'{path}{item.name}' for item in sorted(folder.iterdir())
                        if item.is_file() and item.suffix in ('.yml', '.yaml')] if folder.is_dir() else []
            target = root/path
            return target.read_text(encoding='utf-8') if target.is_file() else None
        def stable(path):
            return [] if path.endswith('/') else file_at(github, baseline['source'], path)
        current_files = dependency_files(local)
        # No assignment expression here: it would rebind this function's ``text`` (the changelog).
        previous_files = {path: stable(path) for path in current_files}
        previous_files = {path: content for path, content in previous_files.items() if content is not None}
        sections['Bugfixes'] += dependency_notes(dependency_changes(current_files, previous_files), sections)
    if not any(sections.values()):
        raise ValueError('New Version contains no changes beyond the last stable release')
    archived = re.findall(r'^## (\d+\.\d+\.\d+) - \d{4}-\d{2}-\d{2}\s*$', history, re.MULTILINE)
    floor = max([tuple(map(int, value.split('.'))) for value in [base, *archived]] +
                [tuple(map(int, value.split('.'))) for value in versions if VERSION.fullmatch(value)])
    version = next_version('.'.join(map(str, floor)), sections)
    if channel == 'beta':
        version += 'b'+beta_number
    notes = render_notes(sections)
    date = today or datetime.now(ZoneInfo('Europe/Berlin')).date().isoformat()
    origin = {'version':version, 'source_commit':source, 'channel':channel, 'branch':branch,
              'date':date, 'notes_sha256':hashlib.sha256(notes.encode()).hexdigest(),
              'source_changelog_sha256':hashlib.sha256(text.encode()).hexdigest()}
    changelog = '# Changelog\n\n## '+version+' - '+date+'\n\n'+notes+'\n'+history+'\n'
    return {'version':version, 'notes':notes, 'origin':origin, 'changelog':changelog, 'target':None}


def bundle_files(root):
    """Built frontend files {path: text} for the release commit; publishing needs the build."""
    folder = root / BUNDLE_DIR
    files = {f'{BUNDLE_DIR}/{path.relative_to(folder).as_posix()}': path.read_text(encoding='utf-8')
             for path in sorted(folder.rglob('*')) if path.is_file() and path.suffix in BUNDLE_SUFFIXES} if folder.is_dir() else {}
    if BUNDLE_ENTRY not in files:
        raise ValueError('Build the frontend (npm run build in frontend/) before publishing')
    return files


def _bundle_digest(files):
    digest = hashlib.sha256()
    for path, content in sorted(files.items()):
        digest.update(path.encode() + b'\0' + content.encode() + b'\0')
    return digest.hexdigest()


def publish_build(github, plan, bundle=None):
    """Create the release commit: generated metadata plus the built frontend bundle."""
    version, origin = plan['version'], plan['origin']
    tag = 'v'+version
    target = github.tag_commit(tag)
    if target is not None:
        if source_origin(github, tag, target) != origin:
            raise ValueError('Published version belongs to different release inputs')
    else:
        source = origin['source_commit']
        source_changelog = file_at(github,source,'CHANGELOG.md')
        if source_changelog is None or hashlib.sha256(source_changelog.encode()).hexdigest() != origin['source_changelog_sha256']:
            raise ValueError('Release notes must belong to the checked source commit')
        if bundle:
            if any(not path.startswith(BUNDLE_DIR + '/') for path in bundle):
                raise ValueError('Release bundle files must stay inside the built frontend folder')
            # Provenance of the shipped build; a resumed run compares the stored origin.
            origin = {**origin, 'bundle_sha256':_bundle_digest(bundle)}
        original = github.request('/git/commits/'+source)
        manifest = json.loads(file_at(github, source, MANIFEST))
        manifest['version'] = version
        files = {MANIFEST:json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',
                 'CHANGELOG.md':plan['changelog'], ORIGIN:json.dumps(origin,sort_keys=True,indent=2)+'\n',
                 **(bundle or {})}
        tree = github.request('/git/trees','POST',{'base_tree':original['tree']['sha'], 'tree':[
            {'path':path,'mode':'100644','type':'blob','content':content} for path,content in files.items()]})
        commit = github.request('/git/commits','POST',{'message':'Release '+version,
            'tree':tree['sha'],'parents':[source]})
        target = commit['sha']
        try:
            github.request('/git/refs','POST',{'ref':'refs/tags/'+tag,'sha':target})
        except HTTPError as error:
            if error.code != 422:
                raise
            target = github.tag_commit(tag)
            if target is None or source_origin(github, tag, target) != origin:
                raise ValueError('Concurrent publication reserved this version') from error
    beta = origin['channel'] == 'beta'
    body = plan['notes']+'\nSource: `'+origin['source_commit']+'`\n'
    return publish_release(github,version,body,target,prerelease=beta,
                           title=tag+' ('+origin['branch']+')' if beta else tag)


def release_metadata(root):
    manifest = json.loads((root / "custom_components/eos_energiezentrale/manifest.json").read_text(encoding="utf-8"))
    version = manifest.get("version", "")
    if not isinstance(version, str) or BUILD_VERSION.fullmatch(version) is None:
        raise ValueError("The integration needs a major.minor.patch or beta version")
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    draft = draft_sections(text)
    if draft is not None:
        return None, render_notes(draft)
    return version, notes_for_version(text, version)


def notes_for_version(text, version):
    heading = re.search(r"^## (?:\[)?" + re.escape(version) + r"(?:\])?(?: - \d{4}-\d{2}-\d{2})?\s*$",
                        text, re.MULTILINE)
    if heading is None:
        raise ValueError("No changelog entry for version " + version)
    following = text[heading.end():]
    end = re.search(r"^## ", following, re.MULTILINE)
    notes = following[:end.start()] if end else following
    for section in SECTIONS:
        found = re.search(r"^### " + re.escape(section) + r"\s*\n(.*?)(?=^### |\Z)",
                          notes, re.MULTILINE | re.DOTALL)
        if not found or not found[1].strip():
            raise ValueError("Missing or empty changelog section: " + section)
    return notes.strip() + "\n"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class GitHub:
    def __init__(self, repository, token, *, read_only=False):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not token and not read_only:
            raise ValueError("Repository and GitHub token are required")
        self.base = "https://api.github.com/repos/" + repository
        self.token = token
        self.read_only = read_only
        self.opener = build_opener(NoRedirect())

    def request(self, path, method="GET", data=None):
        if self.read_only and method != 'GET':
            raise ValueError('Version planning must not modify GitHub')
        body = json.dumps(data).encode() if data is not None else None
        request = Request(self.base + path, data=body, method=method,
                          headers={**({"Authorization":"Bearer "+self.token} if self.token else {}),
                                   "Accept": "application/vnd.github+json",
                                   "X-GitHub-Api-Version": "2022-11-28",
                                   "Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=15) as response:
                if response.status == 204:
                    return None
                return json.load(response)
        except HTTPError as error:
            if error.code == 404 and method == "GET":
                return None
            raise

    def tag_commit(self, tag):
        ref = self.request("/git/ref/tags/" + tag)
        if ref is None:
            return None
        obj = ref["object"]
        for _ in range(5):
            if obj["type"] == "commit":
                return obj["sha"]
            if obj["type"] != "tag":
                break
            obj = self.request("/git/tags/" + obj["sha"])["object"]
        raise ValueError("Release tag does not point to a commit")


def check_target(github, version, commit):
    if BUILD_VERSION.fullmatch(version) is None:
        raise ValueError('Invalid release version')
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Release target must be a full commit SHA")
    existing = github.tag_commit("v" + version)
    if existing is not None and existing != commit:
        raise ValueError("This version already belongs to a different commit; increase the version in a pull request")


def check_local_tag(root, version, commit):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Release target must be a full commit SHA")
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify",
                             "refs/tags/v" + version + "^{commit}"],
                            capture_output=True, text=True, check=False)
    if result.returncode == 0 and result.stdout.strip() != commit:
        raise ValueError("Version is already tagged; increase the version and add a changelog entry")
    if result.returncode not in {0, 128}:
        raise ValueError("Could not inspect local release tags")


def publish_release(github, version, notes, commit, *, prerelease=False, title=None):
    check_target(github, version, commit)
    tag = "v" + version
    existing = github.request("/releases/tags/" + tag)
    if existing is not None:
        if existing.get("draft") or existing.get("prerelease", False) != prerelease:
            raise ValueError("An existing draft or prerelease requires manual review")
        if existing.get("body", "").strip() != notes.strip():
            raise ValueError("Existing release notes differ; published releases are not overwritten")
        return existing
    return github.request("/releases", "POST", {"tag_name": tag, "target_commitish": commit,
                          "name": title or tag, "body": notes, "draft": False,
                          "prerelease": prerelease, "make_latest":"false" if prerelease else "true"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "prepare", "publish", "plan", "clean-branch",
                                            "clean-draft", "reuse-checks"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--repository")
    parser.add_argument("--commit")
    parser.add_argument("--check-local-tag", action="store_true")
    parser.add_argument('--channel', choices=('stable','beta'))
    parser.add_argument('--beta-number')
    parser.add_argument('--branch', default='main')
    parser.add_argument('--job', action='append', default=[],
                        help='reuse-checks: name of a job that must have succeeded for the parent')
    args = parser.parse_args()
    try:
        if args.command == 'reuse-checks':
            # Read-only: decide whether a dispatch run may reuse its parent's results.
            github = GitHub(args.repository or '', os.environ.get('GH_TOKEN', ''), read_only=True)
            parent = reusable_checks(github, args.commit, args.job)
            output = os.environ.get('GITHUB_OUTPUT')
            if output:
                with open(output, 'a', encoding='utf-8') as stream:
                    stream.write(f"reuse={'true' if parent else 'false'}\nparent={parent or ''}\n")
            print('Checks reused from parent:', parent if parent else 'no, running all checks')
            return
        version, notes = release_metadata(args.root)
        if args.check_local_tag and not re.fullmatch(r'[0-9a-f]{40}', args.commit or ''):
            raise ValueError('Release target must be a full commit SHA')
        if args.check_local_tag and version is not None:
            check_local_tag(args.root, version, args.commit or "")
        if args.command == 'clean-draft':
            # Local cleanup before the first push; the public API needs no token.
            github = GitHub(args.repository or DEFAULT_REPOSITORY, os.environ.get('GH_TOKEN', ''), read_only=True)
            changed = clean_local_changelog(args.root, github)
            print('Released entries removed from CHANGELOG.md' if changed else 'CHANGELOG.md draft needs no cleanup')
            version, notes = release_metadata(args.root)
        elif args.command == 'clean-branch':
            github = GitHub(args.repository or '', os.environ.get('GH_TOKEN', ''))
            target = clean_branch_changelog(github, args.commit, args.branch)
            print('Branch changelog cleaned and CI dispatched:', target or 'no cleanup needed')
        elif args.command == 'plan' or (args.command == 'publish' and args.channel):
            github = GitHub(args.repository or '', os.environ.get('GH_TOKEN',''), read_only=args.command == 'plan')
            plan = build_plan(args.root,github,args.commit,args.channel or 'stable',args.beta_number,args.branch)
            version, notes = plan['version'], plan['notes']
            if args.command == 'publish':
                publish_build(github,plan,bundle_files(args.root))
        elif args.command in {"prepare", "publish"}:
            if version is None:
                raise ValueError('Use --channel for automatic New Version publishing')
            github = GitHub(args.repository or "", os.environ.get("GH_TOKEN", ""))
            if args.command == "prepare":
                check_target(github, version, args.commit or "")
            else:
                publish_release(github, version, notes, args.commit)
        if args.notes:
            args.notes.write_text(notes, encoding="utf-8")
        output = os.environ.get("GITHUB_OUTPUT")
        if output and version is not None:
            with open(output, "a", encoding="utf-8") as stream:
                stream.write(f"version={version}\ntag=v{version}\n")
        print("Release metadata checked:", version or 'New Version (assigned by CI)')
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Release stopped: {type(error).__name__}: {error}\n")


if __name__ == "__main__":
    main()
