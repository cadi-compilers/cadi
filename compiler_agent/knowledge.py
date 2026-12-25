"""Shared compiler knowledge, assembled per capability.

The knowledge itself lives in ``docs/compiler-knowledge/`` as Markdown entries
with a fixed two-tier shape (see that directory's ``index.md``):

    ## <ENTRY-ID> — <title>
    ### Core      the property and the control that can falsify it
    ### Detail    design questions, approaches and cost, micro-example,
                  where a thin implementation loses, consumers

This module is the *only* place that reads those files, so the three entry
points that build a model request (the normal context, the fresh task worker and
the architecture reviewer) cannot drift into three different interpretations of
the same source.

Two invariants this module exists to keep:

* **Routing is declared, never guessed.** A capability's tier comes from
  ``ROUTES``; a component file is added only when the task *declares* the
  component -- through one of the recognised tags (``TAG_COMPONENTS``), or by
  declaring outputs inside a module the contract's ``depth_components``
  assigns to that component (``contract_components``). Nothing
  here inspects a goal's prose for keywords.
* **Nothing degrades silently.** A malformed knowledge directory (a duplicate
  entry id, an entry without its ``### Core`` tier, an unreadable file) raises
  ``KnowledgeError`` instead of delivering a partial bundle. A workflow home
  that has no knowledge directory at all returns the empty string -- that is a
  workflow predating the knowledge base, not a corrupted one -- and
  ``preflight_knowledge`` reports it so an operator can see it.

The values of *this project's* machine are never here: they are recorded
``Fact``s.  The entries may name targets, instruction sets and tools; an entry
about one class of target states that class in its ``Applies when``, which is
what lets one directory serve every project.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

#: Where the knowledge lives, relative to the workflow home.
KNOWLEDGE_DIR = "docs/compiler-knowledge"

#: Navigation and the entry contract; never injected as knowledge.
INDEX_FILE = "index.md"

#: Cross-cutting knowledge: every capability that gets knowledge gets these,
#: at the tier its route declares.
CROSS_CUTTING: Tuple[str, ...] = ("ir.md", "mechanisms.md", "target-model.md")

#: Component knowledge: added for the components a task declares.
COMPONENT_FILES: Dict[str, str] = {
    "frontend": "frontend.md",
    "backend": "backend.md",
    "runtime": "runtime.md",
    "verification": "verification.md",
}

#: Task tag -> components it declares.  A tag is a *declaration* by the planner,
#: which is why this map is explicit and small: it never guesses from the goal.
TAG_COMPONENTS: Dict[str, Tuple[str, ...]] = {
    "frontend": ("frontend",),
    "semantic-ir": ("frontend",),
    "backend": ("backend",),
    "codegen": ("backend",),
    "isel": ("backend",),
    "regalloc": ("backend",),
    "emitter": ("backend",),
    "runtime": ("runtime",),
    "launch": ("runtime",),
    "parallel-execution": ("runtime",),
    "verification": ("verification",),
    "verification-infra": ("verification",),
    "testing": ("verification",),
    "census": ("verification",),
}

TIER_CORE = "core"
TIER_FULL = "full"

#: What to do with the component files for a capability.
ALL_CORE = "all-core"            # every component file, Core tier (breadth)
DECLARED_FULL = "declared-full"  # only the declared components, Full tier (depth)
NO_COMPONENTS = "none"


@dataclass(frozen=True)
class Route:
    """How one capability is served."""

    tiers: Dict[str, str]
    components: str


#: Per-capability routing.  Planning and review need breadth (they decide the
#: design and audit it); an execution capability needs the properties plus depth
#: on the component it is actually building.
ROUTES: Dict[str, Route] = {
    # The analysis phases answer the target question lists, so `target-model`
    # is the one file they need in Full: every `TGT-*` entry *is* a list of
    # questions the recorded facts must address, and `skills/chip-analysis`
    # points at those entries rather than copying them.  Without this route
    # that pointer dangles -- which is what happened in both recorded runs,
    # where the phase ran under `planning` or `coding` and got whichever tier
    # those routes happen to carry.
    "analysis": Route(
        {"ir.md": TIER_CORE, "target-model.md": TIER_FULL, "mechanisms.md": TIER_CORE},
        ALL_CORE),
    # Final validation judges whether the evidence means what it claims, so
    # it needs the verification properties in full (the coverage meaning, the
    # two-ring protocol, evidence binding) and the rest as properties.
    "validation": Route(
        {"ir.md": TIER_CORE, "target-model.md": TIER_CORE, "mechanisms.md": TIER_CORE},
        ALL_CORE),
    "planning": Route(
        {"ir.md": TIER_FULL, "target-model.md": TIER_FULL, "mechanisms.md": TIER_FULL},
        ALL_CORE),
    "review": Route(
        {"ir.md": TIER_FULL, "target-model.md": TIER_FULL, "mechanisms.md": TIER_CORE},
        ALL_CORE),
    "optimization": Route(
        {"ir.md": TIER_CORE, "target-model.md": TIER_FULL, "mechanisms.md": TIER_FULL},
        DECLARED_FULL),
    "debugging": Route(
        {"ir.md": TIER_CORE, "target-model.md": TIER_CORE, "mechanisms.md": TIER_FULL},
        DECLARED_FULL),
    "coding": Route(
        {"ir.md": TIER_CORE, "target-model.md": TIER_CORE, "mechanisms.md": TIER_CORE},
        DECLARED_FULL),
    "integration": Route(
        {"ir.md": TIER_CORE, "target-model.md": TIER_CORE, "mechanisms.md": TIER_CORE},
        DECLARED_FULL),
}

#: Entries dropped from a Core tier for a capability that cannot act on them.
#: Explicit, per (capability, file) -- a declaration, not a heuristic.
CORE_EXCLUDE: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("coding", "target-model.md"): (
        "TGT-EXECUTION-RESOURCES", "TGT-PERFORMANCE-ANCHORS", "TGT-SYNC-COST",
        "TGT-TOOLCHAIN-AND-BUILD-PATH", "TGT-KNOWLEDGE-PACK",
        "TGT-MEASUREMENT-ENVIRONMENT"),
    ("integration", "target-model.md"): (
        "TGT-PERFORMANCE-ANCHORS", "TGT-KNOWLEDGE-PACK",
        "TGT-MEASUREMENT-ENVIRONMENT"),
    ("debugging", "target-model.md"): (
        "TGT-EXECUTION-RESOURCES", "TGT-PERFORMANCE-ANCHORS",
        "TGT-TOOLCHAIN-AND-BUILD-PATH", "TGT-KNOWLEDGE-PACK",
        "TGT-MEASUREMENT-ENVIRONMENT"),
}

#: Target-class knowledge: one file per profile under ``targets/``, injected
#: only into a project whose target description *declares* the profile with a
#: line ``Knowledge profile: <name>``.  A project that declares none gets none:
#: the shared files stay free of material that holds for one class of target.
TARGETS_DIR = "targets"
TARGET_DESCRIPTION = "chip.md"
_PROFILE_LINE = re.compile(
    r"(?mi)^[\s>*_-]*knowledge profile[\s*_]*:[\s*_`]*([a-z0-9][a-z0-9-]*)")

#: The profile file's tier per capability; anything not listed gets Core.
PROFILE_FULL = frozenset({"analysis", "planning", "review", "optimization"})

#: The optional section of the project's own target analysis that carries
#: conditional design guidance (premise, benefit, cost, source).  It is project
#: material, not workflow knowledge, so it travels separately.
GUIDANCE_HEADING = "## Conditional design guidance"

HEADER = (
    "## Shared compiler knowledge\n\n"
    "These entries are **priors, not verdicts**: each states a property that "
    "must hold and a control that can falsify it; an entry whose `Applies "
    "when` does not hold for this project is inert. They never decide this "
    "project's representation, pass list, module layout or any value of this "
    "machine -- those are recorded `Fact`s. `Core` is the property and its "
    "witness; `Detail` adds the design questions, the approaches and their "
    "cost, and where a thin implementation loses.\n"
)


class KnowledgeError(RuntimeError):
    """The knowledge directory exists but cannot be assembled as declared."""


# -- parsing ---------------------------------------------------------------

_ENTRY_SPLIT = re.compile(r"(?m)^## (?=\S)")
_CORE = re.compile(r"(?ms)^### Core\s*(.*?)(?=^### Detail\b|\Z)")
_DETAIL = re.compile(r"(?ms)^### Detail\b")


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    core: str
    body: str

    def render(self, tier: str) -> str:
        """The entry as it is injected, demoted one heading level."""
        head = f"### {self.id} — {self.title}".rstrip(" —")
        text = self.body if tier == TIER_FULL else self.core
        return f"{head}\n\n{_demote(text).strip()}\n"


def _demote(text: str) -> str:
    """Push headings one level down so an injected entry nests under its host."""
    return re.sub(r"(?m)^(#{3,5}) ", lambda m: "#" * (len(m.group(1)) + 1) + " ", text)


def parse_entries(text: str, *, origin: str = "") -> List[Entry]:
    """Parse one knowledge file into entries, or raise ``KnowledgeError``."""
    entries: List[Entry] = []
    for chunk in _ENTRY_SPLIT.split(text)[1:]:
        heading, _, rest = chunk.partition("\n")
        ident, _, title = heading.partition("—")
        ident = ident.strip()
        if not ident:
            raise KnowledgeError(f"{origin}: an entry has no id in its heading")
        core_match = _CORE.search(rest)
        if core_match is None:
            raise KnowledgeError(
                f"{origin}: entry {ident} has no '### Core' tier (see "
                f"{KNOWLEDGE_DIR}/{INDEX_FILE} for the entry contract)")
        if _DETAIL.search(rest) is None:
            raise KnowledgeError(
                f"{origin}: entry {ident} has no '### Detail' tier (see "
                f"{KNOWLEDGE_DIR}/{INDEX_FILE} for the entry contract)")
        entries.append(Entry(id=ident, title=title.strip(),
                             core=core_match.group(1), body=rest))
    if not entries:
        raise KnowledgeError(f"{origin}: no knowledge entry found")
    return entries


# -- location --------------------------------------------------------------

def workflow_root(skills_root: Optional[Path] = None) -> Path:
    """The workflow home: the parent of ``skills/`` when known, else ours."""
    if skills_root is not None:
        return Path(skills_root).resolve().parent
    return Path(__file__).resolve().parent.parent


def knowledge_dir(skills_root: Optional[Path] = None) -> Path:
    return workflow_root(skills_root) / KNOWLEDGE_DIR


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError as exc:                                   # unreadable != absent
        raise KnowledgeError(f"cannot read {path}: {exc}") from exc


def load_entries(skills_root: Optional[Path] = None) -> Dict[str, List[Entry]]:
    """Parse every knowledge file; ``{}`` when the directory is absent."""
    root = knowledge_dir(skills_root)
    if not root.is_dir():
        return {}
    out: Dict[str, List[Entry]] = {}
    seen: Dict[str, str] = {}
    for name in CROSS_CUTTING + tuple(COMPONENT_FILES.values()):
        path = root / name
        if not path.is_file():
            raise KnowledgeError(
                f"{KNOWLEDGE_DIR}/{name} is missing: the knowledge directory is "
                "incomplete, fix the installation (a partial bundle is never sent)")
        entries = parse_entries(_read(path), origin=f"{KNOWLEDGE_DIR}/{name}")
        for entry in entries:
            if entry.id in seen:
                raise KnowledgeError(
                    f"duplicate knowledge entry id {entry.id!r} in "
                    f"{KNOWLEDGE_DIR}/{name} and {seen[entry.id]}")
            seen[entry.id] = f"{KNOWLEDGE_DIR}/{name}"
        out[name] = entries
    return out


def available_profiles(skills_root: Optional[Path] = None) -> List[str]:
    root = knowledge_dir(skills_root) / TARGETS_DIR
    return sorted(p.stem for p in root.glob("*.md")) if root.is_dir() else []


def target_profile(root: Optional[Path]) -> Optional[str]:
    """The knowledge profile the project's target description declares.

    ``None`` when there is no root, no target description, or no declaration.
    """
    if root is None:
        return None
    from .store import Workspace
    from .evidence import resolve
    state = Workspace(root).load()
    reference = str(state.inputs.get("chip", TARGET_DESCRIPTION))
    if Path(reference).is_absolute():
        try:
            reference = str(Path(reference).resolve().relative_to(Path(root).resolve()))
        except ValueError as exc:
            raise KnowledgeError("target description escapes the project") from exc
    path = resolve(root, reference)
    if path is None:
        raise KnowledgeError("target description escapes the project")
    pinned = state.inputs.get("target_scope") == "k3-a100"
    if not path.is_file():
        return "k3-a100" if pinned else None
    match = _PROFILE_LINE.search(_read(path))
    profile = match.group(1).lower() if match else None
    if pinned and profile not in (None, "k3-a100"):
        raise KnowledgeError("an A100 project cannot switch to another knowledge profile")
    return "k3-a100" if pinned else profile


def profile_entries(profile: str,
                    skills_root: Optional[Path] = None) -> List[Entry]:
    """Parse one profile file, or raise: a declared profile never degrades."""
    path = knowledge_dir(skills_root) / TARGETS_DIR / f"{profile}.md"
    if not path.is_file():
        raise KnowledgeError(
            f"{TARGET_DESCRIPTION} declares knowledge profile {profile!r}, but "
            f"{KNOWLEDGE_DIR}/{TARGETS_DIR}/{profile}.md does not exist "
            f"(available: {', '.join(available_profiles(skills_root)) or 'none'})")
    return parse_entries(_read(path),
                         origin=f"{KNOWLEDGE_DIR}/{TARGETS_DIR}/{profile}.md")


# -- selection -------------------------------------------------------------

def declared_components(tags: Iterable[str],
                        outputs: Iterable[str] = (),
                        contract: Optional[Dict[str, object]] = None) -> List[str]:
    """The components a task declares, through its tags or its outputs.

    Order-stable: tag declarations first, then contract-derived ones.
    """
    out: List[str] = []
    for tag in tags or ():
        for component in TAG_COMPONENTS.get(str(tag).strip().lower(), ()):
            if component not in out:
                out.append(component)
    for component in contract_components(outputs, contract):
        if component not in out:
            out.append(component)
    return out


def _covers(a: str, b: str) -> bool:
    """Same path, or one is a directory prefix of the other."""
    a, b = a.strip().rstrip("/"), b.strip().rstrip("/")
    return bool(a and b) and (a == b or b.startswith(a + "/")
                              or a.startswith(b + "/"))


def contract_components(outputs: Iterable[str],
                        contract: Optional[Dict[str, object]]) -> List[str]:
    """Components a task declares by writing inside a component's modules.

    The plan's ``depth_components`` entries assign modules to a component the
    planner names freely (``runtime-driver``, ``backend``, ``emitter``); a
    name maps to a knowledge component through the same ``TAG_COMPONENTS``
    table a tag does, word by word.  Tags alone left most implementation tasks
    with no component knowledge at all: a recorded run tagged 29 of its 51
    execution tasks only with their grain (``bounded-window``/``depth-lane``),
    so a selection or launcher task received neither the backend nor the
    runtime file, while the contract it wrote against said where each module
    belongs.
    """
    if not isinstance(contract, dict):
        return []
    paths = [str(o) for o in (outputs or ()) if str(o).strip()]
    if not paths:
        return []
    out: List[str] = []
    for entry in contract.get("depth_components") or []:
        if not isinstance(entry, dict):
            continue
        words = re.split(r"[^a-z0-9]+", str(entry.get("component") or "").lower())
        named = [c for w in words if w for c in TAG_COMPONENTS.get(w, ())]
        if not named:
            continue
        modules = [str(m) for m in (entry.get("modules") or []) if str(m).strip()]
        if not any(_covers(m, p) for m in modules for p in paths):
            continue
        for component in named:
            if component not in out:
                out.append(component)
    return out


def selection(capability: str, tags: Sequence[str] = (),
              outputs: Sequence[str] = (),
              contract: Optional[Dict[str, object]] = None) -> List[Tuple[str, str]]:
    """``[(file, tier), ...]`` for this capability, in assembly order."""
    route = ROUTES.get(str(capability or "").strip().lower())
    if route is None:                     # audit, unknown: no default injection
        return []
    picked = [(name, route.tiers[name]) for name in CROSS_CUTTING
              if name in route.tiers]
    if route.components == ALL_CORE:
        picked += [(COMPONENT_FILES[c], TIER_CORE) for c in COMPONENT_FILES]
    elif route.components == DECLARED_FULL:
        picked += [(COMPONENT_FILES[c], TIER_FULL)
                   for c in declared_components(tags, outputs, contract)
                   if c in COMPONENT_FILES]
    return picked


#: Capabilities that run many times per project and need knowledge as a
#: pointer, not as a book: they get the few most relevant Core entries in full,
#: one index line for every other routed entry, and the path to read Detail.
#: Planning, review, analysis and debugging keep the full routed text.  The
#: measured coding bundle was 56 KB, 41 KB of it every Core entry of every
#: cross-cutting file, identical in every task.
COMPACT_CAPABILITIES = frozenset({"coding", "integration", "validation"})
COMPACT_CORE_LIMIT = 6
SNAPSHOT_DIR = ".workflow/knowledge"


def knowledge_digest(skills_root: Optional[Path] = None) -> str:
    """SHA-256 over every knowledge file (shared and target profiles)."""
    root = knowledge_dir(skills_root)
    digest = hashlib.sha256()
    if root.is_dir():
        for path in sorted(root.rglob("*.md")):
            digest.update(str(path.relative_to(root)).encode())
            try:
                digest.update(path.read_bytes())
            except OSError:
                digest.update(b"<unreadable>")
    return digest.hexdigest()


def _snapshot_dump(files: Dict[str, List[Entry]], profiles: Dict[str, List[Entry]]) -> str:
    pack = lambda entries: [[e.id, e.title, e.core, e.body] for e in entries]  # noqa: E731
    return json.dumps({"files": {k: pack(v) for k, v in files.items()},
                       "profiles": {k: pack(v) for k, v in profiles.items()}})


def _snapshot_load(text: str) -> Tuple[Dict[str, List[Entry]], Dict[str, List[Entry]]]:
    data = json.loads(text)
    unpack = lambda rows: [Entry(*row) for row in rows]  # noqa: E731
    return ({k: unpack(v) for k, v in data["files"].items()},
            {k: unpack(v) for k, v in data["profiles"].items()})


def load_pinned(skills_root: Optional[Path] = None, project_root: Optional[Path] = None,
                profile: Optional[str] = None
                ) -> Tuple[Dict[str, List[Entry]], List[Entry], str, str]:
    """``(files, profile_entries, sha, warning)`` with a last-known-good fallback.

    The knowledge is read from the workflow's live tree, which an inline plugin
    shares with whoever edits the workflow during a run.  A good parse is
    snapshotted under the project's ``.workflow/knowledge/``; a later parse
    error falls back to that snapshot (with a warning) instead of aborting the
    dispatch.  Without a project root or a snapshot the error is raised.
    """
    sha = knowledge_digest(skills_root)
    snap_dir = Path(project_root) / SNAPSHOT_DIR if project_root is not None else None
    try:
        files = load_entries(skills_root)
        prof = profile_entries(profile, skills_root) if profile else []
        if snap_dir is not None and files:
            try:
                snap_dir.mkdir(parents=True, exist_ok=True)
                snap = snap_dir / f"{sha}.json"
                if not snap.exists():
                    snap.write_text(_snapshot_dump(files, {profile: prof} if profile else {}))
                (snap_dir / "last-good").write_text(sha)
            except OSError:
                pass
        return files, prof, sha, ""
    except KnowledgeError as exc:
        if snap_dir is None or not (snap_dir / "last-good").is_file():
            raise
        good = (snap_dir / "last-good").read_text().strip()
        try:
            files, profiles = _snapshot_load((snap_dir / f"{good}.json").read_text())
        except (OSError, ValueError, KeyError, TypeError):
            raise exc
        if profile and profile not in profiles:
            raise exc
        return files, profiles.get(profile, []) if profile else [], good, (
            f"knowledge could not be parsed ({exc}); using the last good snapshot {good[:12]}")


def _rank(entries: List[Entry], query: str) -> List[Entry]:
    if not query.strip() or not entries:
        return list(entries)
    from .memory_search import scores
    ranked = scores([(f"{e.id} {e.title}", e.core) for e in entries], query)
    order = sorted(range(len(entries)), key=lambda i: (-ranked.get(i, 0.0), i))
    return [entries[i] for i in order]


def render_knowledge_meta(capability: str, skills_root: Optional[Path] = None,
                          tags: Sequence[str] = (), *,
                          outputs: Sequence[str] = (),
                          contract: Optional[Dict[str, object]] = None,
                          profile: Optional[str] = None,
                          query: str = "",
                          project_root: Optional[Path] = None) -> Tuple[str, Dict[str, str]]:
    """``(text, {"sha256", "warning", "mode"})`` for one capability."""
    picked = selection(capability, tags, outputs, contract)
    if not picked:
        return "", {"sha256": "", "warning": "", "mode": "none"}
    files, prof, sha, warning = load_pinned(skills_root, project_root, profile)
    meta = {"sha256": sha, "warning": warning, "mode": "full"}
    if not files:                          # no knowledge directory in this home
        return "", meta
    cap = str(capability).strip().lower()
    if profile:
        shared = {e.id for entries in files.values() for e in entries}
        clash = sorted(e.id for e in prof if e.id in shared)
        if clash:
            raise KnowledgeError(f"profile {profile!r} redefines {', '.join(clash)}")
    if cap in COMPACT_CAPABILITIES:
        meta["mode"] = "compact"
        return _render_compact(cap, picked, files, prof, profile, query, skills_root), meta
    parts: List[str] = [HEADER]
    for name, tier in picked:
        excluded = set(CORE_EXCLUDE.get((cap, name), ())) if tier == TIER_CORE else set()
        rendered = [entry.render(tier) for entry in files[name]
                    if entry.id not in excluded]
        if rendered:
            parts.append("\n".join(rendered))
    if profile:
        tier = TIER_FULL if cap in PROFILE_FULL else TIER_CORE
        parts.append(f"## Target-class knowledge: `{profile}`\n\n"
                     + "\n".join(e.render(tier) for e in prof))
    return "\n".join(parts).strip() + "\n", meta


def _render_compact(cap: str, picked, files, prof, profile, query, skills_root) -> str:
    base = knowledge_dir(skills_root)
    where: Dict[str, str] = {}
    pool: List[Entry] = []
    declared: List[Tuple[str, Entry]] = []
    for name, tier in picked:
        excluded = set(CORE_EXCLUDE.get((cap, name), ())) if tier == TIER_CORE else set()
        for entry in files.get(name, []):
            if entry.id in excluded:
                continue
            where[entry.id] = name
            if tier == TIER_FULL:
                declared.append((name, entry))
            else:
                pool.append(entry)
    if profile:
        for entry in prof:
            where[entry.id] = str(Path(TARGETS_DIR) / f"{profile}.md")
            pool.append(entry)
    ranked = _rank(pool, query)
    shown, listed = ranked[:COMPACT_CORE_LIMIT], ranked[COMPACT_CORE_LIMIT:]
    parts = [HEADER,
             f"Resolve all knowledge file names below relative to `{base}`.\n",
             "Only the entries most relevant to this task are shown; every other routed "
             "entry is listed by id. Read an entry (its `## <ID>` section) from the file "
             "named next to it when its `Applies when` may hold for your change.\n"]
    if declared:
        parts.append("### Components this task declares (Core here; read Detail before designing)\n")
        parts += [e.render(TIER_CORE) + f"\nDetail: `{where[e.id]}` section `## {e.id}`\n"
                  for _, e in declared]
    if shown:
        parts.append("### Most relevant entries\n")
        parts += [e.render(TIER_CORE) + f"\nSource: `{where[e.id]}`\n" for e in shown]
    if listed:
        parts.append("### Other routed entries (read on demand)\n")
        parts += [f"- `{e.id}` — {e.title} (`{where[e.id]}`)" for e in listed]
    return "\n".join(parts).strip() + "\n"


def render_knowledge(capability: str, skills_root: Optional[Path] = None,
                     tags: Sequence[str] = (), *,
                     outputs: Sequence[str] = (),
                     contract: Optional[Dict[str, object]] = None,
                     profile: Optional[str] = None,
                     query: str = "",
                     project_root: Optional[Path] = None) -> str:
    """The knowledge text for one capability, or ``""`` when none applies.

    ``profile`` (see ``target_profile``) adds that target class's file.
    """
    return render_knowledge_meta(capability, skills_root, tags, outputs=outputs,
                                 contract=contract, profile=profile, query=query,
                                 project_root=project_root)[0]


def preflight_knowledge(skills_root: Optional[Path] = None,
                        capability: str = "") -> List[str]:
    """Assembly problems, as messages.  Empty means the bundle can be built."""
    problems: List[str] = []
    root = knowledge_dir(skills_root)
    if not root.is_dir():
        return [f"no knowledge directory at {root} (this workflow home predates "
                "the shared compiler knowledge; nothing is injected)"]
    try:
        files = load_entries(skills_root)
        shared = {e.id for entries in files.values() for e in entries}
        for profile in available_profiles(skills_root):
            for entry in profile_entries(profile, skills_root):
                if entry.id in shared:
                    problems.append(f"profile {profile!r} redefines {entry.id}")
    except KnowledgeError as exc:
        return [str(exc)]
    if capability:
        for name, _tier in selection(capability, ()):
            if not files.get(name):
                problems.append(f"{KNOWLEDGE_DIR}/{name} carries no entry but is "
                                f"routed to capability {capability!r}")
    return problems


# -- project-side conditional guidance -------------------------------------

def conditional_guidance(root: Optional[Path],
                         artifact: str = "CHIP_ANALYSIS.md") -> Optional[str]:
    """The project's own conditional design guidance section.

    ``None`` means *not read* (no root was given); ``""`` means read and the
    project records no guidance.  The two are different facts and callers must
    not collapse them.
    """
    if root is None:
        return None
    path = Path(root) / artifact
    if not path.is_file():
        return ""
    try:
        text = path.read_text()
    except OSError:
        return ""
    start = text.find(GUIDANCE_HEADING)
    if start < 0:
        return ""
    rest = text[start + len(GUIDANCE_HEADING):]
    # the section runs to the next heading of the same level or above
    end = re.search(r"(?m)^#{1,2} ", rest)
    body = (rest[:end.start()] if end else rest).strip()
    if not body:
        return ""
    return (f"{GUIDANCE_HEADING} (from {artifact} -- project material: a "
            "conditional recommendation with its premise, benefit, cost and "
            "source; adopting one is a Decision, not a Fact)\n\n" + body + "\n")
