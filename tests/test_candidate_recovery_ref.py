import ast
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from candidate_verify import verify_recovery  # noqa: E402
from release_reconciliation import verify_structure, ReconciliationError  # noqa: E402


def parse_version(source):
    values = {n.targets[0].id: n.value.value for n in ast.parse(source).body if isinstance(n, ast.Assign)}
    return tuple(values[key] for key in ('MAJOR', 'MINOR', 'PATCH'))


@pytest.fixture
def recovery(tmp_path):
    repo = tmp_path / 'repo'
    remote = tmp_path / 'remote.git'
    repo.mkdir()

    def git(*args, check=True):
        return subprocess.run(['git', *args], cwd=repo, text=True, capture_output=True, check=check).stdout.strip()

    def commit(minor, patch):
        (repo/'src/version.py').write_text(f'MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n')
        git('add', '-A')
        git('commit', '-qm', 'fixture')
        return git('rev-parse', 'HEAD')

    git('init', '-q', '-b', 'develop')
    git('config', 'user.name', 'Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    (repo/'src').mkdir()
    commit(7, 100)
    git('checkout', '-qb', 'candidate')
    (repo/'candidate.txt').write_text('original')
    candidate = commit(8, 0)
    git('tag', '-a', 'v2.8.0', '-m', 'historical')
    tag_object = git('rev-parse', 'v2.8.0')
    git('checkout', '-q', 'develop')
    (repo/'fix.txt').write_text('repair')
    base = commit(7, 101)
    branch = 'release/v2.8.0-reconcile-' + base
    git('checkout', '-qb', branch)
    git('merge', '--no-ff', '--no-commit', candidate, check=False)
    commit(8, 0)
    head = commit(8, 1)
    git('init', '--bare', '-q', str(remote))
    git('remote', 'add', 'origin', str(remote))
    ref = 'refs/heads/candidates/recovery-' + head
    git('push', '-q', 'origin', f'{base}:refs/heads/develop', f'{head}:{ref}', 'refs/tags/v2.8.0')

    def structural(b, c, h, r):
        return verify_structure(repo, b, c, h, r, parse_version=parse_version)
    return git, base, candidate, tag_object, head, ref, structural


def test_valid_recovery_preserves_original(recovery):
    git, base, candidate, tag, head, ref, structural = recovery
    before = git('ls-remote', 'origin')
    verify_recovery(base, candidate, 'v2.8.0', tag, head, read=git, structural=structural)
    assert git('ls-remote', 'origin') == before
    assert git('show', head + ':fix.txt') == 'repair'


@pytest.mark.parametrize('change', ['missing', 'wrong_head', 'moved_base', 'retag', 'race'])
def test_moved_refs_refused(recovery, change):
    git, base, candidate, tag, head, ref, structural = recovery
    if change == 'missing':
        git('push', '-q', 'origin', ':' + ref)
    if change == 'wrong_head':
        git('push', '-q', 'origin', '+' + base + ':' + ref)
    if change == 'moved_base':
        git('push', '-q', 'origin', '+' + head + ':refs/heads/develop')
    if change == 'retag':
        git('tag', '-fa', 'v2.8.0', candidate, '-m', 'changed')
        git('push', '-q', 'origin', '+refs/tags/v2.8.0')

    def check(b, c, h, r):
        structural(b, c, h, r)
        if change == 'race':
            git('push', '-q', 'origin', '+' + base + ':' + ref)
    with pytest.raises(ValueError):
        verify_recovery(base, candidate, 'v2.8.0', tag, head, read=git, structural=check)


def test_wrong_reconciliation_structure_refused(recovery):
    git, base, candidate, tag, head, ref, structural = recovery
    # Candidate is neither the fresh base nor a proper version-only reconciliation.
    git('commit', '--allow-empty', '-qm', 'extra commit')
    wrong = git('rev-parse', 'HEAD')
    git('push', '-q', 'origin', f'{wrong}:refs/heads/candidates/recovery-{wrong}')
    with pytest.raises(ReconciliationError):
        verify_recovery(base, candidate, 'v2.8.0', tag, wrong, read=git, structural=structural)
