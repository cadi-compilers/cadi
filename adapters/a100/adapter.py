#!/usr/bin/env python3
"""Config-driven A100 profiling adapter.

This module deliberately does not prescribe an IR shape or compiler layout.
The project configuration names the commands and files for one experiment;
the adapter preserves those values as opaque metadata and emits the generic
profile/pass evidence consumed by ``profile-to-compiler-pass``.

The implementation has no dependency on a particular compiler repository.  It
can parse retained counter output and pass/IR artefacts without running a
profiler, which makes fixture tests and offline analysis possible.  Collection
is opt-in through commands supplied by the project configuration.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


class AdapterError(RuntimeError):
    """A configuration, collection, or normalisation error."""


_VALUE_STATUS = {"<not supported>": "unsupported", "<not counted>": "missing", "<no permission>": "collection_error", "<not permitted>": "collection_error", "<failure>": "collection_error"}
_VALUE_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_REPORT_LINE_RE = re.compile(
    r"^\s*(?P<children>\d+(?:\.\d+)?)%\s+"
    r"(?P<self>\d+(?:\.\d+)?)%\s+(?P<command>\S+)\s+(?P<dso>\S+)\s+"
    r"(?:\[[.k?]\]\s*)?(?P<symbol>.+?)\s*$"
)
_PASS_RE = re.compile(
    r"\b(?:pass|stage|pipeline)\s*[:=]\s*['\"]?"
    r"(?P<name>[A-Za-z0-9_.:/-]+)",
    re.IGNORECASE,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _file_signature(path: Path) -> tuple[int, int, int, int, int] | None:
    """Detect report creation or rewriting, including identical contents."""

    try:
        if not path.is_file():
            return None
        metadata = path.stat()
    except OSError:
        return None
    return (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)


def _as_command(value: Any, where: str) -> list[str]:
    if isinstance(value, str):
        command = shlex.split(value)
    elif isinstance(value, list) and all(isinstance(part, str) for part in value):
        command = list(value)
    else:
        raise AdapterError(f"{where}: command must be a string or string list")
    if not command:
        raise AdapterError(f"{where}: command must not be empty")
    return command


def _path_from(root: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def _display_path(root: Path, path: Path) -> str:
    """Return a stable, non-absolute path for evidence metadata.

    Callers that need a validator-readable path should use
    :meth:`A100ProfileAdapter._evidence_path`, which materialises an external
    file under the project root.  This fallback is kept for command output
    records where the output may intentionally live outside the project.
    """

    try:
        resolved_root = root.resolve()
        resolved_path = path.resolve()
        return str(resolved_path.relative_to(resolved_root))
    except (OSError, RuntimeError, ValueError):
        return f"external/{path.name}"


_SHELL_OPERATORS = {"|", "||", "&&", ";", ">", ">>", "<", "<<", "&", "(", ")", "&>"}


def _is_shell_operator(part: str) -> bool:
    return part in _SHELL_OPERATORS or bool(re.fullmatch(r"\d+(?:>>?|<<?)", part))


def _safe_filename(value: str, fallback: str = "command") -> str:
    """Keep user labels from escaping the evidence directory."""

    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return (cleaned[:120] or fallback)


def _json_object(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterError(f"{path}: cannot read JSON: {exc}") from exc


def _render(value: str, variables: Mapping[str, Any]) -> str:
    """Render only declared ``{name}`` placeholders.

    ``str.format_map`` gives a useful error for an undeclared variable.  A
    project may still use literal braces by escaping them in its JSON config.
    """

    class Values(dict[str, str]):
        def __missing__(self, key: str) -> str:
            raise AdapterError(f"command placeholder {{{key}}} is not declared")

    return value.format_map(Values({k: str(v) for k, v in variables.items()}))


def _deep_records(value: Any) -> Iterable[dict[str, Any]]:
    """Yield mapping records from common JSON trace/report containers."""

    if isinstance(value, dict):
        if any(key in value for key in ("name", "pass", "pass_name", "event", "stage")):
            yield value
        for child in value.values():
            yield from _deep_records(child)
    elif isinstance(value, list):
        for child in value:
            yield from _deep_records(child)


def _read_json_or_jsonl(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        rows: list[Any] = []
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise AdapterError(f"{path}:{number}: malformed JSON line: {exc}") from exc
        if not rows:
            raise AdapterError(f"{path}: empty JSON/JSONL input")
        return rows


@dataclass(frozen=True)
class AdapterConfig:
    """Validated project configuration.

    Values beyond the small set below remain in ``raw`` so a project can carry
    additional identity or parser metadata without this adapter deciding its
    semantics.
    """

    path: Path
    root: Path
    raw: dict[str, Any]

    @property
    def target(self) -> dict[str, Any]:
        value = self.raw.get("target", {})
        return value if isinstance(value, dict) else {"value": value}

    @property
    def workload(self) -> dict[str, Any]:
        value = self.raw.get("workload", {})
        return value if isinstance(value, dict) else {"id": str(value)}

    @property
    def profiler(self) -> dict[str, Any]:
        value = self.raw.get("profiler", {})
        return value if isinstance(value, dict) else {"tool": str(value)}

    @property
    def commands(self) -> dict[str, Any]:
        value = self.raw.get("commands", {})
        if not isinstance(value, dict):
            raise AdapterError("commands: must be an object")
        return value


def load_config(path: str | Path) -> AdapterConfig:
    config_path = Path(path).expanduser().resolve()
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterError(f"{config_path}: cannot read configuration: {exc}") from exc
    if not isinstance(raw, dict):
        raise AdapterError("configuration top level must be an object")
    root_value = raw.get("project_root", ".")
    if not isinstance(root_value, str):
        raise AdapterError("project_root: must be a string")
    root = _path_from(config_path.parent, root_value).resolve()
    if not root.is_dir():
        raise AdapterError(f"project_root does not exist: {root}")
    return AdapterConfig(config_path, root, raw)


class A100ProfileAdapter:
    """Discover and normalise one project's CPU profile campaign."""

    name = "a100-profile-adapter"
    schema_version = 1

    def __init__(self, config: AdapterConfig | str | Path):
        self.config = load_config(config) if not isinstance(config, AdapterConfig) else config
        self.collection: dict[str, Any] | None = None
        self._revision_cache: str | None = None

    def _evidence_path(self, path: Path, *, copy_external: bool = True) -> str:
        """Return a root-relative evidence path.

        Reports are occasionally retained in a temporary directory outside
        ``project_root``.  Copying those files into a content-addressed
        evidence directory keeps the manifest portable and lets the shared
        contract validator verify the digest.  Missing external files remain
        explicitly invalid rather than becoming absolute paths.
        """

        try:
            resolved_root = self.config.root.resolve()
            resolved_path = path.resolve()
            return str(resolved_path.relative_to(resolved_root))
        except (OSError, RuntimeError, ValueError):
            if copy_external and path.is_file():
                digest = _sha256(path)
                destination_dir = self.config.root / ".profile-evidence" / "imported"
                destination_dir.mkdir(parents=True, exist_ok=True)
                destination = destination_dir / f"{digest[:16]}-{_safe_filename(path.name, 'evidence')}"
                if not destination.is_file() or _sha256(destination) != digest:
                    shutil.copyfile(path, destination)
                return str(destination.relative_to(self.config.root))
            return f"external/{_safe_filename(path.name, 'missing')}"

    def _command_timeout(self, value: Any = None, where: str = "command_timeout_seconds") -> float:
        raw = self.config.raw.get(where, 300) if value is None else value
        try:
            timeout = float(raw)
        except (TypeError, ValueError) as exc:
            raise AdapterError(f"{where} must be a finite positive number") from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise AdapterError(f"{where} must be a finite positive number")
        return timeout

    def _campaign_identity(self, *, artifact_sha: str | None = None) -> dict[str, Any]:
        invocation = self.config.raw.get("invocation", {})
        if not isinstance(invocation, dict):
            invocation = {}
        target = self.config.target
        workload = self.config.workload
        artifact = self._artifact_path()
        if artifact_sha is None and artifact and artifact.is_file():
            artifact_sha = _sha256(artifact)
        return {
            "workload_id": workload.get("id", "workload"),
            "invocation_id": invocation.get("id", "invocation"),
            "compiler_revision": self.compiler_revision(),
            "artifact_sha256": artifact_sha,
            "target_fingerprint": target.get("fingerprint", target.get("id", "project-target")),
            "shape": workload.get("shape", "unspecified"),
            "type": workload.get("type", "unspecified"),
            "layout": workload.get("layout", "unspecified"),
            **(self.config.raw.get("identity", {}) if isinstance(self.config.raw.get("identity", {}), Mapping) else {}),
        }

    @staticmethod
    def _identity_matches(expected: Mapping[str, Any], actual: Mapping[str, Any]) -> bool:
        """Compare all identity fields supplied by a report instance."""

        supplied = {key: value for key, value in actual.items() if value is not None and value != ""}
        return all(key not in expected or expected.get(key) == value for key, value in supplied.items())

    @staticmethod
    def _identity_from_record(record: Mapping[str, Any]) -> dict[str, Any]:
        aliases = {
            "workload": "workload_id",
            "workloadId": "workload_id",
            "invocation": "invocation_id",
            "invocationId": "invocation_id",
            "compiler": "compiler_revision",
            "revision": "compiler_revision",
            "artifact": "artifact_sha256",
            "artifactDigest": "artifact_sha256",
            "target": "target_fingerprint",
        }
        identity: dict[str, Any] = {}
        nested = record.get("identity")
        if isinstance(nested, Mapping):
            identity.update(nested)
        for source, target in aliases.items():
            if source in record and target not in identity:
                identity[target] = record[source]
        for key in ("workload_id", "invocation_id", "compiler_revision", "artifact_sha256", "target_fingerprint", "shape", "type", "layout"):
            if key in record:
                identity[key] = record[key]
        return identity

    # ------------------------------------------------------------------
    # Configuration and command execution
    # ------------------------------------------------------------------
    def _artifact_config(self) -> dict[str, Any]:
        value = self.config.raw.get("compiler", {})
        if isinstance(value, str):
            return {"artifact": value}
        if not isinstance(value, dict):
            raise AdapterError("compiler: must be an object or artifact path")
        return value

    def _artifact_path(self) -> Path | None:
        value = self._artifact_config().get("artifact")
        if isinstance(value, dict):
            value = value.get("path")
        if not isinstance(value, str) or not value:
            return None
        return _path_from(self.config.root, value)

    def _variables(self, output_dir: Path | None = None) -> dict[str, Any]:
        out = output_dir or self.config.root
        artifact = self._artifact_path()
        return {
            "project_root": self.config.root,
            "config": self.config.path,
            "output_dir": out,
            "artifact": artifact or "",
            "artifact_path": artifact or "",
            "workload_id": self.config.workload.get("id", "workload"),
        }

    def _command_entries(self, section: str) -> list[tuple[str, list[str], bool]]:
        value = self.config.commands.get(section, [])
        if isinstance(value, (str, list)):
            value = {section: value}
        if not isinstance(value, dict):
            raise AdapterError(f"commands.{section}: expected command or mapping")
        entries: list[tuple[str, list[str], bool]] = []
        for name, command in value.items():
            if isinstance(command, dict):
                raw = command.get("command")
                shell = bool(command.get("shell", False))
            else:
                raw = command
                shell = False
            entries.append((str(name), _as_command(raw, f"commands.{section}.{name}"), shell))
        return entries

    def _render_command(self, command: Sequence[str], output_dir: Path, shell: bool) -> list[str] | str:
        rendered = [_render(part, self._variables(output_dir)) for part in command]
        if not shell:
            return rendered
        # ``shell: true`` is an explicit project declaration.  Preserve the
        # common shell operators while still quoting ordinary arguments.
        return " ".join(part if _is_shell_operator(part) else shlex.quote(part) for part in rendered)

    def preflight(self) -> dict[str, Any]:
        """Check declared tools and files without invoking a profile."""

        checks: list[dict[str, Any]] = []
        for section in ("run", "profile", "fallback", "version"):
            if section not in self.config.commands:
                continue
            try:
                entries = self._command_entries(section)
            except AdapterError as exc:
                checks.append({"kind": "configuration", "section": section, "status": "error", "error": str(exc)})
                continue
            for name, command, _shell in entries:
                executable = command[0]
                if os.path.sep in executable:
                    candidate = Path(executable)
                    if not candidate.is_absolute():
                        candidate = self.config.root / candidate
                    resolved = str(candidate.resolve()) if candidate.is_file() else None
                else:
                    resolved = shutil.which(executable)
                executable_ready = bool(resolved and Path(resolved).is_file() and os.access(resolved, os.X_OK))
                checks.append({
                    "kind": "command",
                    "section": section,
                    "name": name,
                    "executable": executable,
                    "resolved": resolved,
                    "status": "ready" if executable_ready else ("not_executable" if resolved else "missing"),
                })

        artifact = self._artifact_path()
        checks.append({
            "kind": "artifact",
            "path": str(artifact) if artifact else None,
            "status": "ready" if artifact and artifact.is_file() else "missing",
        })
        ir_checks = self._configured_files("ir")
        checks.append({
            "kind": "ir",
            "configured": len(ir_checks),
            "present": sum(1 for item in ir_checks if item["path"].is_file()),
            "status": "ready" if any(item["path"].is_file() for item in ir_checks) else "missing",
        })
        trace_checks = self._configured_files("pass_trace")
        checks.append({
            "kind": "pass_trace",
            "configured": len(trace_checks),
            "present": sum(1 for item in trace_checks if item["path"].is_file()),
            "status": "ready" if any(item["path"].is_file() for item in trace_checks) else "missing",
        })
        missing_required = [row for row in checks if row["status"] != "ready" and row["kind"] in {"command", "artifact"}]
        return {
            "schema_version": self.schema_version,
            "adapter": self.name,
            "status": "ready" if not missing_required else "blocked",
            "checks": checks,
            "notes": ["Missing IR/pass trace is reported for attribution; collection can still be parsed offline."],
        }

    def collect(self, output_dir: str | Path, *, sections: Sequence[str] = ("profile", "fallback")) -> dict[str, Any]:
        """Run declared commands and retain stdout/stderr and exit status.

        A fallback is only attempted when no command in the preferred profile
        section succeeds.  No shell is used unless the project explicitly sets
        ``shell: true`` for that command.
        """

        out = Path(output_dir).expanduser()
        if not out.is_absolute():
            out = self.config.root / out
        out.mkdir(parents=True, exist_ok=True)
        report_specs = self._report_paths(output_dir=out) if any(section in {"profile", "fallback"} for section in sections) else []
        before_reports = {path: _file_signature(path) for path, _format, _identity in report_specs}
        attempts: list[dict[str, Any]] = []
        profile_success = False
        for section in sections:
            if section == "fallback" and profile_success:
                continue
            if section not in self.config.commands:
                continue
            for name, command, shell in self._command_entries(section):
                rendered = self._render_command(command, out, shell)
                command_for_file = rendered if isinstance(rendered, str) else " ".join(shlex.quote(part) for part in rendered)
                safe_name = _safe_filename(name)
                stdout_path = out / f"{_safe_filename(section)}-{safe_name}.stdout.txt"
                stderr_path = out / f"{_safe_filename(section)}-{safe_name}.stderr.txt"
                timeout = self._command_timeout()
                error = None
                timed_out = False
                try:
                    result = subprocess.run(
                        rendered,
                        cwd=self.config.root,
                        shell=shell,
                        check=False,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "LC_ALL": "C"},
                        timeout=timeout,
                    )
                    stdout, stderr, returncode = result.stdout, result.stderr, result.returncode
                except subprocess.TimeoutExpired as exc:
                    stdout = exc.stdout or ""
                    stderr = exc.stderr or ""
                    if isinstance(stdout, bytes):
                        stdout = stdout.decode("utf-8", errors="replace")
                    if isinstance(stderr, bytes):
                        stderr = stderr.decode("utf-8", errors="replace")
                    returncode, timed_out = None, True
                    error = f"collection timeout after {timeout} seconds"
                except (OSError, UnicodeError) as exc:
                    stdout, stderr, returncode, error = "", str(exc), None, str(exc)
                stdout_path.write_text(stdout or "", encoding="utf-8")
                stderr_path.write_text(stderr or "", encoding="utf-8")
                row = {
                    "section": section,
                    "name": name,
                    "command": command_for_file,
                    "argv": rendered,
                    "returncode": returncode,
                    "status": "collected" if returncode == 0 else "collection_error",
                    "timed_out": timed_out,
                    "error": error,
                    "stdout": self._evidence_path(stdout_path),
                    "stderr": self._evidence_path(stderr_path),
                }
                attempts.append(row)
                if section == "profile" and returncode == 0:
                    profile_success = True
        if not attempts:
            return {"schema_version": self.schema_version, "status": "not_configured", "attempts": [], "output_dir": str(out)}
        self.collection = {
            "schema_version": self.schema_version,
            "status": "collected" if any(row.get("status") == "collected" for row in attempts) else "collection_error",
            "attempts": attempts,
            "output_dir": self._evidence_path(out, copy_external=False),
        }
        # Bind configured report files to this collection.  A successful
        # command that leaves an older report untouched must not make that
        # report look like evidence from the new run.
        retained_reports: list[dict[str, Any]] = []
        for path, _format, _identity in report_specs:
            if not path.is_file():
                retained_reports.append({"path": self._evidence_path(path), "status": "missing", "sha256": None, "fresh": False})
                continue
            report_path = self._evidence_path(path)
            retained_reports.append({
                "path": report_path,
                "status": "collected",
                "sha256": _sha256(path),
                "fresh": _file_signature(path) != before_reports[path],
            })
        if retained_reports:
            self.collection["reports"] = retained_reports
            if self.collection["status"] == "collected" and not all(item.get("status") == "collected" and item.get("fresh") for item in retained_reports):
                self.collection["status"] = "collection_error"
                self.collection["error"] = "one or more configured reports were missing or unchanged by this collection; refusing stale evidence"
        (out / "COLLECTION.json").write_text(json.dumps(self.collection, indent=2) + "\n", encoding="utf-8")
        return self.collection

    # ------------------------------------------------------------------
    # Artefact discovery
    # ------------------------------------------------------------------
    def _configured_files(self, section: str) -> list[dict[str, Any]]:
        value = self.config.raw.get(section, {})
        if isinstance(value, str):
            value = {"files": [value]}
        if isinstance(value, list):
            value = {"files": value}
        if not isinstance(value, dict):
            return []
        rows = value.get("files", [])
        globs = value.get("globs", [])
        if isinstance(rows, (str, dict)):
            rows = [rows]
        if isinstance(globs, str):
            globs = [globs]
        result: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, str):
                result.append({"path": _path_from(self.config.root, row), "stage": None, "label": row})
            elif isinstance(row, dict) and isinstance(row.get("path"), str):
                result.append({"path": _path_from(self.config.root, row["path"]), "stage": row.get("stage"), "label": row.get("label", row["path"])})
        for pattern in globs if isinstance(globs, list) else []:
            if isinstance(pattern, str):
                for path in sorted(self.config.root.glob(pattern)):
                    result.append({"path": path, "stage": None, "label": pattern})
        # Preserve ordering but remove duplicate paths.
        unique: list[dict[str, Any]] = []
        seen: set[Path] = set()
        for row in result:
            if row["path"] not in seen:
                unique.append(row)
                seen.add(row["path"])
        return unique

    def discover_ir(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        for item in self._configured_files("ir"):
            path: Path = item["path"]
            record: dict[str, Any] = {
                "path": _display_path(self.config.root, path),
                "label": item.get("label"),
                "stage": item.get("stage"),
                "status": "present" if path.is_file() else "missing",
            }
            if path.is_file():
                record.update({"sha256": _sha256(path), "bytes": path.stat().st_size})
                try:
                    record["line_count"] = path.read_text(encoding="utf-8").count("\n") + 1
                except (OSError, UnicodeDecodeError):
                    record["line_count"] = None
            rows.append(record)
        status = "partial" if rows and any(row["status"] == "present" for row in rows) else "unavailable"
        return {
            "schema_version": self.schema_version,
            "snapshot_id": self.config.raw.get("ir_snapshot_id", f"ir-{_sha256(self.config.path)[:12]}"),
            "compiler_revision": self.compiler_revision(),
            "representations": rows,
            "attribution": {
                "status": status,
                "method": self.config.raw.get("ir", {}).get("attribution", "configured paths") if isinstance(self.config.raw.get("ir", {}), dict) else "configured paths",
                "limits": "The adapter records declared IR files and hashes; it does not infer an IR grammar.",
            },
        }

    def attribute(
        self,
        manifest: Mapping[str, Any] | None = None,
        ir_snapshot: Mapping[str, Any] | None = None,
        pass_trace: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return project-declared profile-to-code attribution.

        The adapter never infers an operation-level correspondence from a
        familiar symbol or workload name.  A project can declare a checked
        source map in ``profiler.attribution``; otherwise this method reports
        only the precision supported by the retained report, IR snapshot and
        pass trace.
        """

        declared = self.config.profiler.get("attribution", {})
        if not isinstance(declared, dict):
            declared = {}
        # A status in configuration is a declaration, not verified provenance.
        has_profile_evidence = bool(manifest and any(isinstance(row, Mapping) and row.get("status") in {"collected", "zero"} for row in manifest.get("observations", [])))
        status = "partial" if ir_snapshot and has_profile_evidence and any(row.get("status") == "present" for row in ir_snapshot.get("representations", [])) else "unavailable"
        precision = "partial" if status == "partial" else "unavailable"
        source_map = declared.get("source_map")
        source_map_valid = False
        source_map_error: str | None = None
        if isinstance(source_map, dict) and source_map.get("checked") is True and manifest:
            artifact_sha = ((manifest.get("compiler") or {}).get("artifact") or {}).get("sha256")
            ir_sha = {row.get("sha256") for row in (ir_snapshot or {}).get("representations", []) if isinstance(row, Mapping) and row.get("sha256")}
            map_entries = source_map.get("entries")
            has_entries = isinstance(map_entries, list) and bool(map_entries) and all(isinstance(entry, Mapping) and entry for entry in map_entries)
            has_map_path = False
            map_path = source_map.get("path")
            if isinstance(map_path, str) and map_path:
                resolved_map = _path_from(self.config.root, map_path)
                try:
                    resolved_map.resolve().relative_to(self.config.root.resolve())
                    map_in_root = True
                except ValueError:
                    map_in_root = False
                if not map_in_root:
                    source_map_error = "source map path escapes project root"
                elif resolved_map.is_file():
                    try:
                        actual_map_sha = _sha256(resolved_map)
                        declared_map_sha = source_map.get("sha256") or source_map.get("map_sha256")
                        if not declared_map_sha or declared_map_sha != actual_map_sha:
                            source_map_error = "source map digest missing or mismatched"
                        else:
                            parsed_map = _json_object(resolved_map)
                            has_map_path = bool(parsed_map) and (isinstance(parsed_map, (dict, list)))
                    except AdapterError as exc:
                        source_map_error = str(exc)
                else:
                    source_map_error = "source map file is missing"
            source_map_valid = bool(
                artifact_sha
                and source_map.get("artifact_sha256") == artifact_sha
                and source_map.get("ir_sha256") in ir_sha
                and (has_entries or has_map_path)
            )
            if not source_map_valid and source_map_error is None:
                source_map_error = "source map does not match the current artifact and IR snapshot"
        if source_map_valid:
            status = "mapped"
            precision = str(source_map.get("precision", "range"))
        references = list(declared.get("references", [])) if isinstance(declared.get("references", []), list) else []
        limits = str(declared.get("limits", ""))
        if manifest and not references:
            references.extend(f"report:{row.get('path')}" for row in manifest.get("reports", []) if isinstance(row, Mapping) and row.get("status") == "present")
        if ir_snapshot and ir_snapshot.get("snapshot_id"):
            references.append(f"IR_SNAPSHOT:{ir_snapshot['snapshot_id']}")
        if pass_trace and pass_trace.get("events"):
            references.append("PASS_TRACE:events")
        if not limits:
            limits = "No operation-level mapping is claimed unless the project supplied and checked a source map."
        safe_source_map = dict(source_map) if isinstance(source_map, Mapping) else source_map
        if isinstance(safe_source_map, dict) and isinstance(safe_source_map.get("path"), str):
            safe_source_map["path"] = self._evidence_path(
                _path_from(self.config.root, safe_source_map["path"]),
                copy_external=False,
            )
        safe_declaration = dict(declared)
        if isinstance(safe_declaration.get("source_map"), Mapping):
            safe_declaration["source_map"] = safe_source_map
        return {
            "status": status,
            "precision": precision,
            "references": list(dict.fromkeys(references)),
            "source_map": safe_source_map,
            "declaration": safe_declaration,
            "verification": "pending_project_review",
            "source_map_error": source_map_error,
            "limits": limits,
        }

    # Names below are small aliases for the adapter boundary described by the
    # shared skill.  They keep project runners free to use the method names
    # that are natural for their own orchestration code.
    def export_ir(self) -> dict[str, Any]:
        return self.discover_ir()

    def discover_pipeline(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.discover_passes()

    def profile(self, output_dir: str | Path) -> dict[str, Any]:
        return self.collect(output_dir)

    def run(self, output_dir: str | Path) -> dict[str, Any]:
        """Execute the project's declared runner, if it is separate from profiling."""

        return self.collect(output_dir, sections=("run",))

    def benchmark(self, output_dir: str | Path) -> dict[str, Any]:
        """Execute a declared benchmark section without inventing a runner."""

        return self.collect(output_dir, sections=("benchmark",))

    def normalize_profile(self, raw_reports: Sequence[str | Path] | None = None) -> dict[str, Any]:
        return self.normalize(raw_reports)

    def _trace_paths(self) -> list[dict[str, Any]]:
        return self._configured_files("pass_trace")

    def compiler_revision(self) -> str:
        if self._revision_cache is not None:
            return self._revision_cache
        compiler = self._artifact_config()
        revision = compiler.get("revision")
        if isinstance(revision, str) and revision:
            self._revision_cache = revision
            return revision
        command = compiler.get("revision_command")
        if command:
            try:
                cmd = _as_command(command, "compiler.revision_command")
                timeout = self._command_timeout(compiler.get("revision_timeout_seconds", self.config.raw.get("command_timeout_seconds", 30)), "compiler.revision_timeout_seconds")
                result = subprocess.run(cmd, cwd=self.config.root, capture_output=True, text=True, check=False, timeout=timeout)
                if result.returncode == 0 and result.stdout.strip():
                    self._revision_cache = result.stdout.strip().splitlines()[-1]
                    return self._revision_cache
            except (AdapterError, OSError, subprocess.TimeoutExpired):
                pass
        self._revision_cache = "unknown"
        return self._revision_cache

    def discover_passes(self) -> tuple[dict[str, Any], dict[str, Any]]:
        configured = self.config.raw.get("pass_catalog", [])
        if isinstance(configured, str):
            configured = [configured]
        if isinstance(configured, dict):
            configured = configured.get("passes", [])
        catalog: list[dict[str, Any]] = []
        if isinstance(configured, list):
            for row in configured:
                if isinstance(row, str):
                    catalog.append({"name": row, "source": "config"})
                elif isinstance(row, dict) and isinstance(row.get("name"), str):
                    item = dict(row)
                    item.setdefault("source", "config")
                    catalog.append(item)

        events: list[dict[str, Any]] = []
        source_files: list[dict[str, Any]] = []
        for item in self._trace_paths():
            path: Path = item["path"]
            source = {"path": _display_path(self.config.root, path), "status": "present" if path.is_file() else "missing"}
            if not path.is_file():
                source_files.append(source)
                continue
            source.update({"sha256": _sha256(path)})
            source_files.append(source)
            try:
                value = _read_json_or_jsonl(path)
            except AdapterError:
                value = None
            if value is not None:
                for row in _deep_records(value):
                    name = row.get("name") or row.get("pass") or row.get("pass_name") or row.get("stage") or row.get("event")
                    if not isinstance(name, str):
                        continue
                    events.append({
                        "index": len(events),
                        "name": name,
                        "stage": row.get("stage"),
                        "status": row.get("status", "observed"),
                        "source": source["path"],
                        "record": row,
                    })
            else:
                pattern = self.config.raw.get("pass_trace", {})
                pattern_value = pattern.get("line_pattern") if isinstance(pattern, dict) else None
                try:
                    regex = re.compile(pattern_value) if isinstance(pattern_value, str) and pattern_value else _PASS_RE
                except re.error as exc:
                    # A malformed optional pattern is a configuration issue;
                    # preserve it in the trace instead of crashing discovery.
                    events.append({"index": len(events), "name": "pass_trace_pattern", "stage": None, "status": "parse_error", "source": source["path"], "error": str(exc)})
                    regex = _PASS_RE
                try:
                    lines = path.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeDecodeError):
                    lines = []
                for line_number, line in enumerate(lines, 1):
                    match = regex.search(line)
                    if match:
                        name = match.groupdict().get("name")
                        if not name:
                            try:
                                name = match.group(1)
                            except IndexError:
                                name = None
                        if not name:
                            continue
                        events.append({"index": len(events), "name": name, "stage": None, "status": "observed", "source": source["path"], "line": line_number, "text": line})

        # Add observed entries to the catalog without changing configured rows.
        seen = {row.get("name") for row in catalog}
        for event in events:
            if event["name"] not in seen:
                catalog.append({"name": event["name"], "source": "trace", "observed": True})
                seen.add(event["name"])
        catalog_doc = {
            "schema_version": self.schema_version,
            "compiler_revision": self.compiler_revision(),
            "passes": catalog,
            "status": "available" if catalog else "unavailable",
            "limits": "Entries are preserved from project configuration or trace; no pass name is inferred from an IR format.",
        }
        trace_doc = {
            "schema_version": self.schema_version,
            "compiler_revision": self.compiler_revision(),
            "source_files": source_files,
            "events": events,
            "status": "available" if events else "unavailable",
        }
        return catalog_doc, trace_doc

    # ------------------------------------------------------------------
    # Profile parsing and recommendation
    # ------------------------------------------------------------------
    def _report_paths(self, raw_reports: Sequence[str | Path] | None = None, output_dir: Path | None = None) -> list[tuple[Path, str, dict[str, Any]]]:
        if raw_reports is not None:
            return [(_path_from(self.config.root, path), "configured", {}) for path in raw_reports]
        value = self.config.profiler.get("reports", [])
        if isinstance(value, (str, dict)):
            value = [value]
        rows: list[tuple[Path, str]] = []
        for row in value if isinstance(value, list) else []:
            if isinstance(row, str):
                text = _render(row, self._variables(output_dir)) if "{" in row else row
                rows.append((_path_from(self.config.root, text), "auto", {}))
            elif isinstance(row, dict) and isinstance(row.get("path"), str):
                text = _render(row["path"], self._variables(output_dir)) if "{" in row["path"] else row["path"]
                identity = row.get("identity", {})
                rows.append((_path_from(self.config.root, text), str(row.get("format", "auto")), dict(identity) if isinstance(identity, Mapping) else {}))
        return rows

    @staticmethod
    def _float(value: str) -> float | None:
        value = value.strip().replace(" ", "")
        if not _VALUE_RE.match(value):
            return None
        try:
            number = float(value)
            return number if math.isfinite(number) else None
        except ValueError:
            return None

    def _stat_observations(
        self,
        path: Path,
        report_id: str,
        report_identity: Mapping[str, Any] | None = None,
        source_path: str | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        expected_identity = self._campaign_identity()
        if report_identity:
            expected_identity.update(report_identity)
        source_ref = source_path or self._evidence_path(path)

        def scope(instance: str | None = None, **extra: Any) -> dict[str, Any]:
            result: dict[str, Any] = {"report": report_id, "instance": instance or report_id, "identity": dict(expected_identity)}
            result.update(extra)
            return result

        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return [{"name": "report", "unit": "unknown", "status": "parse_error", "scope": scope(), "source": {"path": source_ref, "location": str(exc)}}]
        current_event = None
        for line_number, line in enumerate(text.splitlines(), 1):
            event_header = re.search(r"Samples:.*of event '([^']+)'", line)
            if event_header:
                current_event = event_header.group(1)
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            # JSON lines and JSON report records are accepted as a fallback.
            if line.lstrip().startswith("{"):
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    record = None
                if isinstance(record, dict):
                    name = record.get("name") or record.get("event") or record.get("metric")
                    value = record.get("value")
                    status = record.get("status", "collected")
                    if status not in {"collected", "zero", "unsupported", "missing", "parse_error", "collection_error"}:
                        status = "parse_error"
                    if isinstance(name, str):
                        record_identity = self._identity_from_record(record)
                        instance_id = str(record.get("instance", report_id))
                        matched = self._identity_matches(expected_identity, record_identity)
                        obs: dict[str, Any] = {"name": name, "status": status, "unit": record.get("unit") or "unknown", "scope": scope(instance_id), "source": {"path": source_ref, "location": line_number}}
                        if record_identity:
                            obs["scope"]["reported_identity"] = record_identity
                        if record_identity and not matched:
                            obs["status"] = "missing"
                            obs["notes"] = "Report instance identity does not match the campaign contract."
                            obs.pop("value", None)
                            rows.append(obs)
                            continue
                        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                            if status in {"collected", "zero"}:
                                obs["value"] = float(value)
                                obs["status"] = "zero" if value == 0 else status
                            else:
                                obs["raw_value"] = value
                        elif status in {"collected", "zero"}:
                            obs["status"] = "parse_error"
                        rows.append(obs)
                    continue
            try:
                fields = next(csv.reader([line], skipinitialspace=False))
            except csv.Error:
                fields = []
            if len(fields) >= 3:
                value_text = fields[0].strip()
                event = fields[2].strip()
                value = self._float(value_text)
                if event and value_text in _VALUE_STATUS:
                    rows.append({"name": event, "unit": fields[1].strip() or "unknown", "status": _VALUE_STATUS[value_text], "scope": scope(), "source": {"path": source_ref, "location": line_number}, "raw_value": value_text})
                    continue
                if event and value is not None:
                    unit = fields[1].strip() or "count"
                    status = "zero" if value == 0 else "collected"
                    obs = {"name": event, "value": value, "unit": unit, "status": status, "scope": scope(), "source": {"path": source_ref, "location": line_number}}
                    if len(fields) > 3 and fields[3].strip():
                        obs["event_runtime_ns"] = self._float(fields[3].strip())
                    if len(fields) > 4 and self._float(fields[4].strip()) is not None:
                        obs["coverage_percent"] = self._float(fields[4].strip())
                    rows.append(obs)
                    continue
                if event:
                    rows.append({"name": event, "unit": fields[1].strip() or "unknown", "status": "parse_error", "raw_value": value_text, "scope": scope(), "source": {"path": source_ref, "location": line_number}})
                    continue
            # A normal report text can still provide sampled self/children data.
            match = _REPORT_LINE_RE.match(line)
            if match:
                symbol = match.group("symbol").strip()
                for key, field in (("sample.children", "children"), ("sample.self", "self")):
                    value = float(match.group(field))
                    rows.append({"name": f"{key}:{symbol}", "value": value, "unit": "%", "status": "zero" if value == 0 else "collected", "scope": scope(code_range=symbol, command=match.group("command"), shared_object=match.group("dso"), event=current_event), "source": {"path": source_ref, "location": line_number}})
        if not rows:
            rows.append({"name": "report", "unit": "unknown", "status": "parse_error", "scope": scope(), "source": {"path": source_ref, "location": "file"}, "notes": "No supported counter or sampled report rows were found."})
        return rows

    def normalize(self, raw_reports: Sequence[str | Path] | None = None, *, output_dir: str | Path | None = None) -> dict[str, Any]:
        reports: list[dict[str, Any]] = []
        observations: list[dict[str, Any]] = []
        report_dir = Path(output_dir) if output_dir is not None else None
        if report_dir is not None:
            report_dir = report_dir.expanduser()
            if not report_dir.is_absolute():
                report_dir = self.config.root / report_dir
            report_dir = report_dir.resolve()
            # ``collect`` and ``normalize`` are commonly separate CLI
            # invocations.  Recover the collection result from disk so a
            # failed run cannot leave a stale report looking like fresh
            # evidence merely because a new adapter object was created.
            collection_path = report_dir / "COLLECTION.json"
            if self.collection is None and collection_path.is_file():
                try:
                    loaded = json.loads(collection_path.read_text(encoding="utf-8"))
                    self.collection = dict(loaded) if isinstance(loaded, Mapping) else {
                        "status": "collection_error",
                        "error": "COLLECTION.json must contain an object",
                    }
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self.collection = {"status": "collection_error", "error": f"invalid COLLECTION.json: {exc}"}
        artifact = self._artifact_path()
        artifact_exists = bool(artifact and artifact.is_file())
        artifact_sha = _sha256(artifact) if artifact_exists and artifact else None
        campaign_identity = self._campaign_identity(artifact_sha=artifact_sha)
        report_specs = self._report_paths(raw_reports, report_dir)
        profiler_config = self.config.profiler
        allow_unscoped = profiler_config.get("allow_unscoped_reports") is True
        collection_status = str((self.collection or {}).get("status", "")).lower()
        collection_blocks = collection_status in {"collection_error", "failed", "missing"}
        expected_reports = {
            str(item.get("path")): str(item.get("sha256"))
            for item in (self.collection or {}).get("reports", [])
            if isinstance(item, Mapping) and item.get("path") and item.get("sha256")
        }
        for index, (path, fmt, report_identity) in enumerate(report_specs):
            report_id = f"report-{index}"
            report_sha = _sha256(path) if path.is_file() else None
            identity = dict(campaign_identity)
            normalized_report_identity = self._identity_from_record(report_identity)
            identity.update(normalized_report_identity)
            # A single explicitly configured report is already bound to this
            # campaign by the project configuration. Multiple reports require
            # per-report identity metadata (or an explicit opt-in) so a glob
            # cannot silently combine unrelated runs.
            if normalized_report_identity:
                identity_match = self._identity_matches(campaign_identity, normalized_report_identity)
                if len(report_specs) > 1 and not (
                    normalized_report_identity.get("instance_id")
                    or (normalized_report_identity.get("workload_id") and normalized_report_identity.get("invocation_id"))
                ):
                    identity_match = False
            else:
                identity_match = len(report_specs) == 1 or allow_unscoped
            row: dict[str, Any] = {
                "id": report_id,
                "path": self._evidence_path(path),
                "status": "present" if path.is_file() else "missing",
                "format": fmt,
                "sha256": report_sha,
                "identity": identity,
                "identity_source": "report" if normalized_report_identity else ("single_report_configuration" if identity_match else "missing"),
                "selected": bool(path.is_file() and identity_match),
            }
            collection_digest_ok = True
            if path.is_file() and collection_status == "collected" and (self.collection or {}).get("reports"):
                current_path = self._evidence_path(path)
                collection_digest_ok = expected_reports.get(current_path) == _sha256(path)
            if path.is_file() and (collection_blocks or not collection_digest_ok):
                row["status"] = "collection_error"
                row["selected"] = False
                observations.append({
                    "name": "collection",
                    "unit": "unknown",
                    "status": "collection_error",
                    "scope": {"report": report_id, "instance": report_id, "identity": identity},
                    "source": {"path": row["path"], "location": "COLLECTION.json"},
                    "notes": "The recorded collection failed or the report digest changed; refusing to consume a possibly stale report.",
                })
            elif path.is_file() and identity_match:
                observations.extend(self._stat_observations(path, report_id, report_identity, row["path"]))
            elif path.is_file() and not identity_match:
                row["status"] = "identity_mismatch" if normalized_report_identity else "identity_missing"
                observations.append({"name": "instance_match", "unit": "unknown", "status": "missing", "scope": {"report": report_id, "instance": report_id, "identity": identity, "reported_identity": normalized_report_identity}, "source": {"path": row["path"], "location": "identity"}, "notes": "Report identity does not match the campaign, or multiple reports lack per-report identity metadata."})
            else:
                observations.append({"name": "report", "unit": "unknown", "status": "missing", "scope": {"report": report_id, "instance": report_id, "identity": identity}, "source": {"path": row["path"], "location": "file"}})
            reports.append(row)
        compiler_cfg = self._artifact_config()
        artifact_path = self._evidence_path(artifact) if artifact else "external/missing-artifact"
        for attempt in (self.collection or {}).get("attempts", []):
            if attempt.get("status") == "collection_error":
                observations.append({"name": f"collection:{attempt['name']}", "unit": "unknown", "status": "collection_error", "scope": {"instance": self.config.raw.get("invocation", {}).get("id", "unknown"), "identity": campaign_identity}, "source": {"path": attempt.get("stderr") or "external/collection-error", "location": "command"}, "details": attempt})
        manifest = {
            "schema_version": self.schema_version,
            "campaign_id": self.config.raw.get("campaign_id", f"cpu-{self.config.workload.get('id', 'workload')}-{self.compiler_revision()}"),
            "created_at": _now(),
            "compiler": {"revision": self.compiler_revision(), "artifact": {"path": artifact_path, "sha256": artifact_sha, "status": "present" if artifact_exists else "missing"}},
            "target": {"fingerprint": self.config.target.get("fingerprint", self.config.target.get("id", "project-target")), "facts": self.config.target.get("facts", [])},
            "workload": {"id": self.config.workload.get("id", "workload"), "shape": self.config.workload.get("shape", "unspecified"), "type": self.config.workload.get("type", "unspecified"), "layout": self.config.workload.get("layout", "unspecified")},
            "invocation": {"id": self.config.raw.get("invocation", {}).get("id", "invocation") if isinstance(self.config.raw.get("invocation", {}), dict) else "invocation", "configuration": self.config.raw.get("invocation", {}).get("configuration", {})},
            "profiler": {"adapter": self.name, "adapter_revision": self.config.raw.get("adapter_revision") or hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16], "tool": self.config.profiler.get("tool", "declared-profile-tool"), "version": self.config.profiler.get("version", "unknown"), "sources": self.config.profiler.get("sources", []), "collection": self.collection or {"status": "not_run", "attempts": []}},
            "reports": [{"id": row["id"], "path": row["path"], "sha256": row.get("sha256"), "status": row["status"], "format": row.get("format"), "identity": row.get("identity"), "selected": row.get("selected", False)} for row in reports],
            "observations": observations,
            "attribution": {"status": "partial" if any(row.get("selected") for row in reports) else "unavailable", "precision": "partial" if any(row.get("selected") for row in reports) else "unavailable", "references": [], "source_map": None, "verification": "pending_project_review", "limits": "Run attribute with IR and pass trace snapshots to verify a source map."},
            "adapter": {"config": str(self.config.path), "compiler": compiler_cfg, "collection": self.collection or {"status": "not_run", "attempts": []}},
        }
        # Standalone normalize retains enough context for attribution without
        # pretending that a configured path is an operation-level mapping.
        ir_snapshot = self.discover_ir() if self._configured_files("ir") else None
        manifest["attribution"] = self.attribute(manifest, ir_snapshot, None)
        usable_observations = any(
            isinstance(row, Mapping) and row.get("status") in {"collected", "zero"}
            for row in observations
        )
        manifest["status"] = "ready" if (
            artifact_exists
            and any(row.get("selected") and row.get("status") == "present" for row in reports)
            and usable_observations
            and all(row.get("sha256") for row in reports if row.get("selected"))
        ) else "blocked"
        return manifest

    def recommend(self, manifest: Mapping[str, Any] | None = None, ir_snapshot: Mapping[str, Any] | None = None, pass_catalog: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Suggest optimisation classes without assuming the project's IR.

        Thresholds are deliberately configurable.  Every suggestion is a
        hypothesis and asks the next agent to inspect the current IR snapshot
        before naming a concrete pass.
        """

        manifest = manifest or self.normalize()
        observations = [row for row in manifest.get("observations", []) if isinstance(row, dict) and row.get("status") in {"collected", "zero"} and isinstance(row.get("value"), (int, float))]
        by_name: dict[str, float] = {}
        for row in observations:
            name = str(row.get("name", "")).strip().lower()
            if name and not name.startswith("sample."):
                by_name[name] = by_name.get(name, 0.0) + float(row["value"])
        thresholds = self.config.raw.get("recommendation_thresholds", {})
        if not isinstance(thresholds, dict):
            thresholds = {}
        cache_ratio_floor = float(thresholds.get("cache_miss_ratio", 0.10))
        branch_ratio_floor = float(thresholds.get("branch_miss_ratio", 0.05))
        ipc_floor = float(thresholds.get("ipc", 0.50))
        recommendations: list[dict[str, Any]] = []
        ir_rows = list((ir_snapshot or {}).get("representations", [])) if isinstance(ir_snapshot, Mapping) else []
        ir_present = any(isinstance(row, Mapping) and row.get("status") == "present" for row in ir_rows)
        manifest_mapping = str((manifest.get("attribution") or {}).get("status", "unavailable")) if isinstance(manifest.get("attribution"), Mapping) else "unavailable"
        if manifest_mapping == "mapped":
            mapping_status = "verified"
        elif ir_present:
            mapping_status = "partial"
        else:
            mapping_status = "unavailable"
        level_id = None
        if ir_present:
            level_id = next((row.get("stage") for row in ir_rows if isinstance(row, Mapping) and row.get("status") == "present" and row.get("stage")), None)
        pass_rows = list((pass_catalog or {}).get("passes", [])) if isinstance(pass_catalog, Mapping) else []

        def existing_pass_for(kind: str) -> str | None:
            for row in pass_rows:
                if not isinstance(row, Mapping) or not isinstance(row.get("name"), str):
                    continue
                classes = row.get("optimization_classes", [])
                if isinstance(classes, str):
                    classes = [classes]
                if isinstance(classes, list) and kind in classes:
                    return str(row["name"])
            return None

        def add(kind: str, reason: str, evidence: list[str], confidence: str = "medium") -> None:
            existing = existing_pass_for(kind)
            scope = "existing_pass" if existing else "new_pass"
            if mapping_status == "unavailable":
                confidence = "low"
            structural = []
            if ir_present:
                structural.append("A project-declared IR export is available; inspect its actual structure before rewriting it.")
            recommendations.append({
                "id": f"cpu-{kind}",
                "action": {
                    "category": kind,
                    "description": reason,
                    "scope": scope,
                    "candidate_existing_pass": existing,
                },
                "evidence_refs": [f"manifest.observations:{item}" for item in evidence],
                "ir_context": {
                    "mapping_status": mapping_status,
                    "level_id": level_id,
                    "structural_properties": structural,
                    "references": ([f"IR_SNAPSHOT:{(ir_snapshot or {}).get('snapshot_id')}" ] if ir_present and isinstance(ir_snapshot, Mapping) else []),
                    "limits": "The adapter does not infer an IR grammar or operation semantics; a concrete rewrite needs project verification.",
                },
                "mechanism": reason,
                "legality_questions": [
                    "Which current IR patterns preserve bounds, aliasing, ordering, and numerical comparison policy?",
                    "Does the existing pass manager already expose the analysis and fallback required by this optimization?",
                ],
                "risks": ["A transformation can increase code size, live-range pressure, or synchronization/ordering cost."],
                "expected_evidence": ["Independent execution metric improves for the same workload after a pass off/on comparison.", f"The relevant profile observation changes consistently: {', '.join(evidence)}."],
                "required_followup": ["Inspect the current IR export and pass trace; record the smallest legal structural match before writing a pass proposal."],
                "confidence": confidence,
            })

        cache_misses = next((v for n, v in by_name.items() if "cache-miss" in n or "cache_misses" in n), None)
        cache_refs = next((v for n, v in by_name.items() if "cache-reference" in n or "cache_references" in n), None)
        if cache_misses is not None and cache_refs and cache_misses / cache_refs >= cache_ratio_floor:
            add("memory_locality", "Reduce memory traffic or improve locality using a transformation supported by the current IR.", ["cache-misses", "cache-references"])
        branch_misses = next((v for n, v in by_name.items() if "branch-miss" in n or "branch_misses" in n), None)
        branches = next((v for n, v in by_name.items() if n == "branches" or n.endswith("/branches")), None)
        if branch_misses is not None and branches and branch_misses / branches >= branch_ratio_floor:
            add("control_flow", "Reduce unpredictable control flow or expose a legal predication/simplification opportunity.", ["branch-misses", "branches"])
        cycles = next((v for n, v in by_name.items() if n == "cycles" or n.endswith("/cycles")), None)
        instructions = next((v for n, v in by_name.items() if n == "instructions" or n.endswith("/instructions")), None)
        if cycles and instructions is not None:
            ipc = instructions / cycles
            if ipc < ipc_floor:
                add("instruction_parallelism", "Expose independent work or improve scheduling so the current backend can hide latency.", ["instructions", "cycles"], "medium")
            elif instructions > cycles * 2:
                add("instruction_reduction", "Inspect redundant operations, conversions, and live ranges in the hot IR region.", ["instructions", "cycles"], "low")
        sampled = [row for row in observations if str(row.get("name", "")).startswith("sample.self:")]
        if sampled:
            hottest = max(sampled, key=lambda row: float(row["value"]))
            add("hot_region", "Use the mapped hot region to prioritize one reusable IR transformation, then reprofile the same invocation.", [str(hottest.get("name"))], "low")
        if not recommendations:
            recommendations.append({
                "id": "cpu-evidence-needed",
                "action": {
                    "category": "evidence_needed",
                    "description": "Collect a supported counter set or improve code/IR attribution before selecting an optimization.",
                    "scope": "workload",
                    "candidate_existing_pass": None,
                },
                "evidence_refs": [],
                "ir_context": {
                    "mapping_status": mapping_status,
                    "level_id": level_id,
                    "structural_properties": [],
                    "references": [],
                    "limits": "No actionable counter relationship was established.",
                },
                "mechanism": "The current evidence is insufficient to choose a compiler transformation.",
                "legality_questions": [],
                "risks": ["Choosing a pass without a measured cause can introduce an unrelated regression."],
                "expected_evidence": ["A retained report contains a supported counter set and an identity-matched hot instance."],
                "required_followup": ["Collect or select a report instance with actionable counters and retain the exact command and raw report."],
                "confidence": "none",
            })
            recommendations[-1]["confidence"] = "low"
        overall_status = "proposed" if recommendations and recommendations[0]["id"] != "cpu-evidence-needed" and mapping_status == "verified" else "evidence_needed"
        return {
            "schema_version": self.schema_version,
            "campaign_id": manifest.get("campaign_id"),
            "backend": "a100",
            "status": overall_status,
            "recommendations": recommendations,
            "ir_snapshot": (ir_snapshot or {}).get("snapshot_id") if isinstance(ir_snapshot, Mapping) else None,
            "pass_catalog": (pass_catalog or {}).get("passes", []) if isinstance(pass_catalog, Mapping) else [],
            "limits": ["Counter heuristics identify optimization classes, not a concrete IR rewrite.", "A concrete pass requires project IR, legality analyses, and an independent on/off measurement."],
        }

    def run_campaign(self, output_dir: str | Path, *, collect: bool = False) -> dict[str, Any]:
        out = Path(output_dir).expanduser()
        if not out.is_absolute():
            out = self.config.root / out
        out.mkdir(parents=True, exist_ok=True)
        collection = self.collect(out) if collect else {"status": "skipped", "attempts": []}
        manifest = self.normalize(output_dir=out)
        ir = self.discover_ir()
        catalog, trace = self.discover_passes()
        manifest["attribution"] = self.attribute(manifest, ir, trace)
        recommendation = self.recommend(manifest, ir, catalog)
        outputs = {"PROFILE_MANIFEST.json": manifest, "IR_SNAPSHOT.json": ir, "PASS_CATALOG.json": catalog, "PASS_TRACE.json": trace, "OPTIMIZATION_RECOMMENDATION.json": recommendation}
        for name, value in outputs.items():
            (out / name).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return {"collection": collection, "output_dir": str(out), "outputs": list(outputs), "recommendation_status": recommendation["status"]}


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight")
    collect = sub.add_parser("collect")
    collect.add_argument("--output-dir", type=Path, required=True)
    normalize = sub.add_parser("normalize")
    normalize.add_argument("--output", type=Path, required=True)
    normalize.add_argument("--output-dir", type=Path, help="collection directory containing COLLECTION.json and report placeholders")
    discover = sub.add_parser("discover")
    discover.add_argument("--output-dir", type=Path, required=True)
    attribute = sub.add_parser("attribute")
    attribute.add_argument("--output", type=Path, required=True)
    recommend = sub.add_parser("recommend")
    recommend.add_argument("--output-dir", type=Path, required=True)
    campaign = sub.add_parser("campaign")
    campaign.add_argument("--output-dir", type=Path, required=True)
    campaign.add_argument("--collect", action="store_true")
    args = parser.parse_args(argv)
    adapter = A100ProfileAdapter(args.config)
    if args.command == "preflight":
        print(json.dumps(adapter.preflight(), indent=2, sort_keys=True))
    elif args.command == "collect":
        print(json.dumps(adapter.collect(args.output_dir), indent=2, sort_keys=True))
    elif args.command == "normalize":
        Path(args.output).write_text(json.dumps(adapter.normalize(output_dir=args.output_dir), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    elif args.command == "discover":
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "IR_SNAPSHOT.json").write_text(json.dumps(adapter.discover_ir(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        catalog, trace = adapter.discover_passes()
        (args.output_dir / "PASS_CATALOG.json").write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (args.output_dir / "PASS_TRACE.json").write_text(json.dumps(trace, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    elif args.command == "attribute":
        manifest = adapter.normalize()
        ir = adapter.discover_ir()
        _catalog, trace = adapter.discover_passes()
        Path(args.output).write_text(json.dumps(adapter.attribute(manifest, ir, trace), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    elif args.command == "recommend":
        args.output_dir.mkdir(parents=True, exist_ok=True)
        manifest = adapter.normalize()
        ir = adapter.discover_ir()
        catalog, trace = adapter.discover_passes()
        manifest["attribution"] = adapter.attribute(manifest, ir, trace)
        (args.output_dir / "OPTIMIZATION_RECOMMENDATION.json").write_text(json.dumps(adapter.recommend(manifest, ir, catalog), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    elif args.command == "campaign":
        print(json.dumps(adapter.run_campaign(args.output_dir, collect=args.collect), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
