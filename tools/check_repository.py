#!/usr/bin/env python3
"""Check public source content, navigation and plugin wiring without credentials."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Report only locations and categories, never matched credential bytes.
SECRET_PATTERNS = (
    re.compile(r'-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----'),
    re.compile(r'\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b'),
    re.compile(r'https?://[^\s/@:]+:[^\s/@]+@'),
)
PERSONAL_PATH = re.compile(r'/(?:home|Users)/([A-Za-z0-9_.-]+)(?=/)')
EXAMPLE_USERS = {'runner', 'user', 'example', 'test', 'alice', 'bob', 'someone'}
LINK = re.compile(r'!?\[[^\]\n]*\]\(([^)\n]+)\)')
STALE_DOC_PATTERNS = (
    (re.compile(r'\b(?:lean-workflow|archive/rewrite-v2)\b'), 'stale internal branch reference'),
    (re.compile(r'\bworkflow_target_[a-z0-9_*]*'), 'nonexistent MCP tool reference'),
    (re.compile(r'\bTODO\.md\b'), 'deleted TODO.md reference'),
)


def source_paths(root: Path) -> list[Path]:
    result = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached',
                             '--others', '--exclude-standard'], capture_output=True, check=True)
    return sorted({root / p.decode() for p in result.stdout.split(b'\0') if p
                   and ((root / p.decode()).is_file() or (root / p.decode()).is_symlink())})


def content_issues(text: str) -> list[tuple[int, str]]:
    issues = []
    for number, line in enumerate(text.splitlines(), 1):
        if any(p.search(line) for p in SECRET_PATTERNS):
            issues.append((number, 'credential-like content'))
        if any(m.group(1) not in EXAMPLE_USERS for m in PERSONAL_PATH.finditer(line)):
            issues.append((number, 'personal absolute path'))
    return issues


def stale_doc_issues(text: str) -> list[tuple[int, str]]:
    issues = []
    for number, line in enumerate(text.splitlines(), 1):
        for pattern, label in STALE_DOC_PATTERNS:
            if pattern.search(line):
                issues.append((number, label))
    return issues


def doc_sync_issues(root: Path) -> list[str]:
    issues = []
    skills_doc = root / 'docs/SKILLS.md'
    if skills_doc.is_file():
        skills_text = skills_doc.read_text()
        for skill in sorted((root / 'skills').glob('*/SKILL.md')):
            name = skill.parent.name
            if f'../skills/{name}/SKILL.md' not in skills_text:
                issues.append(f'docs/SKILLS.md: missing skill {name}')
    zcode_doc = root / 'zcode/README.md'
    if zcode_doc.is_file():
        zcode_text = zcode_doc.read_text()
        for command in sorted((root / '.zcode/commands').glob('*.md')):
            cmd = '/' + command.stem
            if not re.search(rf'`{re.escape(cmd)}(?:\s|`)', zcode_text):
                issues.append(f'zcode/README.md: missing command {cmd}')
    arch_doc = root / 'docs/ARCHITECTURE.md'
    if arch_doc.is_file():
        arch_text = arch_doc.read_text()
        for module in sorted((root / 'compiler_agent').glob('*.py')):
            if module.name in ('__init__.py', '__main__.py'):
                continue
            if module.name not in arch_text:
                issues.append(f'docs/ARCHITECTURE.md: missing module {module.name}')
    return issues


def prose(text: str, *, keep_inline: bool = False) -> str:
    """Keep line numbers while excluding fenced examples and inline code."""
    lines = []
    fence = None
    for line in text.splitlines():
        match = re.match(r'^\s*(`{3,}|~{3,})', line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker[0]
            elif marker[0] == fence:
                fence = None
            lines.append('')
        elif fence:
            lines.append('')
        else:
            lines.append(line if keep_inline else re.sub(r'`+[^`]*`+', '', line))
    return '\n'.join(lines)


def anchors(text: str) -> set[str]:
    result, seen = set(), {}
    result.update(re.findall(r'<a\s+(?:id|name)=[\"\x27]([^\"\x27]+)[\"\x27]', prose(text)))
    for line in prose(text, keep_inline=True).splitlines():
        match = re.match(r'^#{1,6}\s+(.+?)\s*#*$', line)
        if not match:
            continue
        title = re.sub(r'\[([^]]+)\]\([^)]+\)', r'\1', match.group(1)).lower()
        slug = re.sub(r'[^\w\s-]', '', title, flags=re.UNICODE).replace(' ', '-')
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        result.add(slug + (f'-{count}' if count else ''))
    return result


def link_issues(path: Path, root: Path) -> list[tuple[int, str]]:
    issues = []
    for number, line in enumerate(prose(path.read_text()).splitlines(), 1):
        for match in LINK.finditer(line):
            destination = match.group(1).strip()
            # Optional Markdown title is outside a bracketed URL.
            destination = (destination[1:destination.find('>')] if destination.startswith('<')
                           else destination.split(None, 1)[0] if destination else '')
            parsed = urlsplit(destination)
            if parsed.scheme or parsed.netloc:
                continue
            target = (path.parent / unquote(parsed.path)).resolve() if parsed.path else path.resolve()
            if not target.is_relative_to(root.resolve()) or not target.exists():
                issues.append((number, 'missing or out-of-tree local link'))
            elif parsed.fragment and target.is_file() and target.suffix == '.md':
                if unquote(parsed.fragment) not in anchors(target.read_text()):
                    issues.append((number, 'missing Markdown heading'))
    return issues


def history_issues(root: Path) -> tuple[int, list[str]]:
    """Inspect reachable text blobs for strong secret markers, without values."""
    objects = subprocess.check_output(['git', '-C', str(root), 'rev-list', '--objects', '--all'], text=True)
    process = subprocess.Popen(['git', '-C', str(root), 'cat-file', '--batch'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    checked, issues = 0, []
    try:
        for row in objects.splitlines():
            oid = row.split(' ', 1)[0]
            process.stdin.write((oid + '\n').encode())
            process.stdin.flush()
            header = process.stdout.readline().decode().split()
            size = int(header[2])
            data = process.stdout.read(size)
            process.stdout.read(1)
            if header[1] != 'blob':
                continue
            try:
                text = data.decode('utf-8')
            except UnicodeError:
                continue
            checked += 1
            if any(kind == 'credential-like content' for _, kind in content_issues(text)):
                issues.append(f'history blob {oid}: credential-like content')
    finally:
        process.stdin.close()
        process.stdout.close()
        process.wait()
    return checked, issues


def check(root: Path, *, history: bool = False) -> list[str]:
    issues = []
    paths = source_paths(root)
    for path in paths:
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() and not path.resolve().is_relative_to(root.resolve()):
            issues.append(f'{relative}: out-of-tree symlink')
            continue
        if not path.is_file():
            if not path.exists():
                issues.append(f'{relative}: broken symlink')
            continue
        try:
            text = path.read_text()
        except UnicodeError:
            continue
        issues.extend(f'{relative}:{line}: {kind}' for line, kind in content_issues(text))
        # Historical notes and generated provenance are data, not live navigation.
        if path.suffix == '.md' and relative != 'docs/CHANGELOG.md' and not relative.startswith('docs/history/') and path.name != 'MEMORY.md':
            issues.extend(f'{relative}:{line}: {kind}' for line, kind in link_issues(path, root))
            issues.extend(f'{relative}:{line}: {kind}' for line, kind in stale_doc_issues(text))
        if path.suffix == '.json':
            try:
                json.loads(text)
            except ValueError:
                issues.append(f'{relative}: invalid JSON')
    manifest = json.loads((root / '.zcode-plugin/plugin.json').read_text())
    marketplace = json.loads((root / 'marketplace.json').read_text())
    for key in ('commands', 'skills', 'agents', 'hooks'):
        if not (root / manifest[key]).exists():
            issues.append(f'plugin manifest: missing {key} path')
    if [p['name'] for p in marketplace['plugins']] != [manifest['name']]:
        issues.append('plugin and marketplace names differ')
    if not re.fullmatch(r'\d+\.\d+\.\d+', manifest['version']):
        issues.append('plugin version is not a three-part version')
    if f"**{manifest['version']}**" not in (root / 'docs/RELEASE.md').read_text():
        issues.append('release document version differs from plugin manifest')
    for skill in (root / 'skills').glob('*/SKILL.md'):
        alias = root / '.zcode/skills' / skill.parent.name
        if not alias.is_dir() or alias.resolve() != skill.parent.resolve():
            issues.append(f'.zcode/skills/{skill.parent.name}: missing or incorrect skill link')
    issues.extend(doc_sync_issues(root))
    # Canonical data and generated views must ship together.
    from compiler_agent import audit_memory, debug_memory
    audit = audit_memory.load_memory(root, strict=True)
    debug = debug_memory.load(root, strict=True)
    if (root / 'audit-memory/MEMORY.md').read_text() != audit_memory.render_memory(audit):
        issues.append('audit memory render differs from canonical data')
    if (root / 'debug-memory/MEMORY.md').read_text() != debug_memory.render_memory(debug):
        issues.append('debug memory render differs from canonical data')
    aliases = json.loads((root / 'audit-memory/aliases.json').read_text())
    if aliases != {key: audit[key] for key in ('version', 'aliases', 'retired_ids')}:
        issues.append('audit aliases differ from canonical data')
    for directory, data in [('audit-memory', audit), ('debug-memory', debug)]:
        cleanup = data.get('publication_cleanup', {})
        if cleanup:
            ids = {entry['id'] for entry in data['entries']}
            for record in cleanup['records']:
                if record['id'] not in ids or not re.fullmatch(r'[0-9a-f]{64}', record['original_record_sha256']):
                    issues.append(f'{directory}: invalid publication provenance')
    if history:
        count, findings = history_issues(root)
        print(f'History: inspected {count} UTF-8 blobs for strong credential markers')
        issues += findings
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', action='store_true', help='also inspect reachable Git history for strong secret markers')
    args = parser.parse_args()
    issues = check(ROOT, history=args.history)
    for issue in issues:
        print(issue)
    print(f'Repository checks: {len(issues)} issue(s)')
    return bool(issues)


if __name__ == '__main__':
    raise SystemExit(main())
