"""Skill hygiene: discoverable descriptions, bounded size, no copy-paste, shallow references.

Lenient by design: it blocks only what makes a skill unusable or lets the same
rule drift in two places.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SKILLS = sorted((REPO / "skills").glob("*/SKILL.md"))
MAX_LINES = 500
SHINGLE = 10
MAX_SHARED_SHINGLES = 25


def frontmatter(path: Path) -> dict:
    text = path.read_text()
    assert text.startswith("---\n"), f"{path.parent.name}: no frontmatter"
    head = text.split("\n---", 1)[0]
    name = re.search(r"(?m)^name:\s*(\S+)", head)
    desc = re.search(r"(?ms)^description:\s*(?:>-\s*)?(.*?)(?=^\w+:|\Z)", head)
    return {"name": name.group(1) if name else "",
            "description": " ".join(desc.group(1).split()) if desc else ""}


def test_every_skill_says_what_it_is_and_when_to_use_it():
    for path in SKILLS:
        meta = frontmatter(path)
        assert meta["name"] == path.parent.name, path
        assert re.search(r"\bUse (when|for)\b", meta["description"]), path.parent.name
        assert len(meta["description"]) <= 1024, path.parent.name


def test_skills_stay_bounded_and_references_stay_one_level_deep():
    for path in SKILLS:
        text = path.read_text()
        assert len(text.splitlines()) <= MAX_LINES, path.parent.name
        for target in re.findall(r"\]\((references/[^)#]+)\)", text):
            assert (path.parent / target).is_file(), (path.parent.name, target)
            assert target.count("/") == 1, (path.parent.name, target)


def _shingles(text: str) -> set:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {" ".join(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE)}


def test_no_rule_is_copy_pasted_between_skills():
    shingles = {p.parent.name: _shingles(p.read_text()) for p in SKILLS}
    names = sorted(shingles)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            shared = len(shingles[a] & shingles[b])
            assert shared <= MAX_SHARED_SHINGLES, (
                f"{a} and {b} share {shared} ten-word runs: keep the rule in one "
                "skill (or a reference) and point to it from the other")
