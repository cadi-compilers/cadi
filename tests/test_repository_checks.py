"""Negative witnesses for checks run before publishing the source tree."""
from tools.check_repository import content_issues, doc_sync_issues, link_issues, stale_doc_issues


def test_navigation_accepts_headings_and_explicit_lifecycle_anchors(tmp_path):
    target = tmp_path / 'guide.md'
    target.write_text('# 中文 `CLI` 使用\n\n<a id="step-1"></a>\n')
    entry = tmp_path / 'README.md'
    entry.write_text('[指南](guide.md#中文-cli-使用)\n[流程](guide.md#step-1)\n')
    assert link_issues(entry, tmp_path) == []
    entry.write_text('[失效](guide.md#absent)\n[缺失](missing.md)\n[越界](../outside.md)\n')
    assert len(link_issues(entry, tmp_path)) == 3


def test_credential_findings_never_echo_the_matched_value():
    synthetic = 'ghp_' + 'a' * 36
    result = content_issues('token = ' + synthetic)
    assert result == [(1, 'credential-like content')]
    assert synthetic not in str(result)
    path = '/' + 'home' + '/private-owner/project/key.txt'
    assert content_issues(path) == [(1, 'personal absolute path')]


def test_documented_commands_are_not_interpreted_as_navigation(tmp_path):
    entry = tmp_path / 'README.md'
    entry.write_text('```text\n[示例](missing.md)\n```\n`[模板](missing.md)`\n')
    assert link_issues(entry, tmp_path) == []


def test_published_debug_source_reimport_keeps_its_identity(tmp_path):
    import hashlib
    from compiler_agent import debug_memory
    source = 'historical project invocation'
    entry = {'source': source, 'evidence': 'unchanged report',
             'root_cause': 'join ownership', 'fix': 'retain the owner',
             'symptom': 'worker outlives its inputs', 'outcome': 'candidate',
             'abstraction': {'stage': 'runtime', 'interface_class': 'memory_lifetime',
                             'failure_kind': 'crash'}}
    published = dict(entry, source='source-sha256:' + hashlib.sha256(source.encode()).hexdigest())
    original, inserted = debug_memory.append(published, tmp_path)
    assert inserted
    version = debug_memory.load(tmp_path)['version']
    replay, inserted = debug_memory.append(entry, tmp_path)
    assert not inserted and replay['id'] == original['id']
    assert debug_memory.load(tmp_path)['version'] == version
    assert source not in (tmp_path / 'debug-memory/memory.json').read_text()


def test_stale_doc_checks_reject_retired_branches_tools_and_files():
    sample = (
        'Current branch: main\n'
        'Old branch: lean-workflow\n'
        'Legacy MCP: workflow_target_search\n'
        'Removed tracker: TODO.md\n'
    )
    assert stale_doc_issues(sample) == [
        (2, 'stale internal branch reference'),
        (3, 'nonexistent MCP tool reference'),
        (4, 'deleted TODO.md reference'),
    ]


def test_doc_sync_checks_detect_missing_skill_command_and_module(tmp_path):
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'zcode').mkdir()
    (tmp_path / 'skills/alpha').mkdir(parents=True)
    (tmp_path / 'skills/alpha/SKILL.md').write_text('# alpha\n')
    (tmp_path / '.zcode/commands').mkdir(parents=True)
    (tmp_path / '.zcode/commands/do-thing.md').write_text('# do-thing\n')
    (tmp_path / 'compiler_agent').mkdir()
    (tmp_path / 'compiler_agent/__init__.py').write_text('')
    (tmp_path / 'compiler_agent/core.py').write_text('')

    (tmp_path / 'docs/SKILLS.md').write_text('empty\n')
    (tmp_path / 'zcode/README.md').write_text('empty\n')
    (tmp_path / 'docs/ARCHITECTURE.md').write_text('empty\n')
    assert doc_sync_issues(tmp_path) == [
        'docs/SKILLS.md: missing skill alpha',
        'zcode/README.md: missing command /do-thing',
        'docs/ARCHITECTURE.md: missing module core.py',
    ]

    (tmp_path / 'docs/SKILLS.md').write_text('[alpha](../skills/alpha/SKILL.md)\n')
    (tmp_path / 'zcode/README.md').write_text('| `/do-thing <arg>` | desc |\n')
    (tmp_path / 'docs/ARCHITECTURE.md').write_text('| `core.py` | desc |\n')
    assert doc_sync_issues(tmp_path) == []
