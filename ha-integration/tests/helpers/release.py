"""Shared test helpers (release); no tests are defined here."""
import base64
from copy import deepcopy
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from tools import release

from helpers.common import temporary_project_directory


BASE, SOURCE = 'b'*40, 'a'*40


EMPTY = {key:[] for key in release.SECTIONS}


NOTES = {**EMPTY, 'Features':['- Adds automatic releases.']}


DRAFT = '# Changelog\n\n## New Version\n\n'+release.render_notes(NOTES)+'\n## 0.19.0 - 2026-11-16\n\n'+release.render_notes(EMPTY)


class Repository:
    def __init__(self):
        self.files = {(SOURCE,'CHANGELOG.md'):DRAFT, (SOURCE,release.MANIFEST):'{"version":"0.0.0","requirements":["example==1"]}',
                      (BASE,'CHANGELOG.md'):'# Changelog\n\n## 0.19.0 - 2026-11-16\n\n'+release.render_notes(EMPTY)}
        self.commits = {value:{'sha':value,'tree':{'sha':'1'*40},'parents':[]} for value in (SOURCE,BASE)}
        self.tags = {'v0.19.0':BASE}
        self.releases = [{'tag_name':'v0.19.0','draft':False,'prerelease':False,'body':'old notes'}]
        self.writes = []
        self.trees = {}
        self.comparison = 'ahead'
        self.comparison_commits = []
        self.comparison_files = ['CHANGELOG.md']
        self.branches = {'feature/releases':SOURCE}
        self.concurrent_head = None
        self.fail_dispatch = False

    def tag_commit(self, tag):
        return self.tags.get(tag)

    def request(self, path, method='GET', data=None):
        if method != 'GET':
            self.writes.append((path,deepcopy(data)))
        if path == '/releases/latest':
            return next((row for row in reversed(self.releases) if not row['prerelease']),None)
        if path.startswith('/contents/'):
            parsed=urlsplit(path);ref=parse_qs(parsed.query)['ref'][0]
            value=self.files.get((ref,unquote(parsed.path.removeprefix('/contents/'))))
            return {'type':'file','encoding':'base64','content':base64.b64encode(value.encode()).decode()} if value is not None else None
        if path.startswith('/compare/'):
            page = int(parse_qs(urlsplit(path).query).get('page', ['1'])[0])
            return {'status':self.comparison, 'commits':self.comparison_commits[(page-1)*100:page*100],
                    'files':[{'filename':name} for name in self.comparison_files]}
        if path.startswith('/git/ref/heads/'):
            return {'object':{'sha':self.branches[unquote(path.removeprefix('/git/ref/heads/'))]}}
        if path.startswith('/git/refs/heads/') and method == 'PATCH':
            branch = unquote(path.removeprefix('/git/refs/heads/'))
            assert data['force'] is False
            if self.concurrent_head:
                self.branches[branch] = self.concurrent_head
            if self.branches[branch] not in [row['sha'] for row in self.commits[data['sha']]['parents']]:
                raise HTTPError(path, 422, 'Not a fast forward', {}, None)
            self.branches[branch] = data['sha']
            return {}
        if path == '/actions/workflows/ci.yml/dispatches' and method == 'POST':
            if self.fail_dispatch:
                raise HTTPError(path, 503, 'Temporary dispatch failure', {}, None)
            return None
        if path == '/git/matching-refs/tags/v':
            return [{'ref':'refs/tags/'+tag,'object':{'sha':sha,'type':'commit'}} for tag,sha in self.tags.items()]
        if path == '/git/trees':
            sha=f'{len(self.trees)+100:040x}';self.trees[sha]=data
            return {'sha':sha}
        if path == '/git/commits' and method == 'POST':
            sha=f'{len(self.commits)+200:040x}'
            self.commits[sha]={'sha':sha,'parents':[{'sha':value} for value in data['parents']], 'tree':{'sha':data['tree']}}
            for (ref, path), content in list(self.files.items()):
                if ref == data['parents'][0]:
                    self.files[sha, path] = content
            for item in self.trees[data['tree']]['tree']:
                self.files[sha,item['path']]=item['content']
            return self.commits[sha]
        if path.startswith('/git/commits/'):
            return self.commits[path.rsplit('/',1)[1]]
        if path == '/git/refs':
            assert data['ref'].startswith('refs/tags/')
            self.tags[data['ref'].removeprefix('refs/tags/')]=data['sha']
            return {}
        if path.startswith('/releases/tags/'):
            return next((row for row in self.releases if row['tag_name']==path.rsplit('/',1)[1]),None)
        if path == '/releases' and method == 'POST':
            self.releases.append(data);return data
        raise AssertionError((path,method,data))


@pytest.fixture
def project():
    with temporary_project_directory() as root:
        path=root/release.MANIFEST;path.parent.mkdir(parents=True)
        path.write_text('{"version":"0.0.0"}',encoding='utf-8')
        (root/'CHANGELOG.md').write_text(DRAFT,encoding='utf-8')
        yield root


def plan(root, github, channel='beta', build='123', source=SOURCE):
    return release.build_plan(root,github,source,channel,build,
                              'main' if channel=='stable' else 'feature/releases',today='2026-11-17')


def branch_after_stable(project, notes=None):
    github = Repository()
    release.publish_build(github, plan(project, github, 'stable'))
    source = 'd'*40
    text = DRAFT.replace(release.render_notes(NOTES), release.render_notes(notes or {
        **NOTES, 'Bugfixes':['- Fix the next problem.']}))
    github.files[source, 'CHANGELOG.md'] = text
    github.files[source, release.MANIFEST] = github.files[SOURCE, release.MANIFEST]
    github.commits[source] = {'sha':source, 'tree':{'sha':'2'*40}, 'parents':[{'sha':SOURCE}]}
    github.branches['feature/releases'] = source
    github.writes.clear()
    return github, source, text
