"""The shipped JSON schemas must parse, and must describe the real dataclasses.

Twenty schemas live under ``schemas/`` and nothing used to read them: a schema
could stop being JSON (one did -- a stray closing brace) or fall behind the
dataclass it documents (one did -- eleven fields) and every test stayed green,
because the engine serialises from the dataclass and never consults the
document.  These tests make the schemas load-bearing again: they are the
cross-project contract an agent reads to author an artifact by hand, so a
schema that cannot be parsed, or that forbids a field the engine writes, is a
defect in the workflow and not merely stale documentation.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import unittest
from pathlib import Path

from jsonschema import Draft7Validator, SchemaError, ValidationError

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import model                                   # noqa: E402

SCHEMAS = REPO / "schemas"


def _schema(name: str) -> dict:
    return json.loads((SCHEMAS / name).read_text())


class TestSchemasParse(unittest.TestCase):
    def test_every_schema_parses(self):
        paths = sorted(SCHEMAS.glob("*.json"))
        self.assertTrue(paths, "no schemas found")
        for path in paths:
            with self.subTest(schema=path.name):
                try:
                    data = json.loads(path.read_text())
                except ValueError as exc:          # pragma: no cover - the point
                    self.fail(f"{path.name} is not valid JSON: {exc}")
                self.assertIsInstance(data, dict)
                self.assertIn("$schema", data, path.name)
                self.assertIn("title", data, path.name)
                self.assertEqual(data.get("type"), "object", path.name)
                Draft7Validator.check_schema(data)

    def test_every_schema_declares_object_properties(self):
        """A schema with no properties documents nothing."""
        for path in sorted(SCHEMAS.glob("*.json")):
            data = json.loads(path.read_text())
            with self.subTest(schema=path.name):
                self.assertTrue(data.get("properties"), path.name)

    def test_required_keys_are_declared_properties(self):
        """``required`` naming an undeclared key is unsatisfiable under
        ``additionalProperties: false`` and misleading everywhere else."""
        for path in sorted(SCHEMAS.glob("*.json")):
            data = json.loads(path.read_text())
            properties = set(data.get("properties") or {})
            for key in data.get("required") or []:
                with self.subTest(schema=path.name, key=key):
                    self.assertIn(key, properties, path.name)


class TestTaskSchema(unittest.TestCase):
    """``task.schema.json`` is the one schema with ``additionalProperties:
    false`` over a dataclass the engine extends, so drift there does not merely
    under-document -- it *rejects* a task the engine itself writes."""

    def setUp(self):
        self.schema = _schema("task.schema.json")
        self.properties = self.schema["properties"]

    def test_task_schema_covers_dataclass(self):
        fields = {f.name for f in dataclasses.fields(model.Task)}
        missing = sorted(fields - set(self.properties))
        self.assertEqual(missing, [], "task.schema.json is missing engine fields")

    def test_task_schema_declares_no_field_the_dataclass_lacks(self):
        fields = {f.name for f in dataclasses.fields(model.Task)}
        extra = sorted(set(self.properties) - fields)
        self.assertEqual(extra, [], "task.schema.json documents removed fields")

    def test_a_default_task_validates_against_its_own_schema(self):
        """Validate the entire serialized task, including nested constraints."""
        payload = model.Task(id="T001", goal="g", capability="coding").to_dict()
        Draft7Validator(self.schema).validate(payload)

    def test_nested_task_types_are_checked_without_filling_defaults(self):
        payload = model.Task(id="T001", goal="g", capability="coding").to_dict()
        payload.pop("purpose")  # Optional in the schema, with a documented default.
        Draft7Validator(self.schema).validate(payload)
        self.assertNotIn("purpose", payload)
        payload["acceptance"] = [17]
        before = json.dumps(payload)
        with self.assertRaises(ValidationError) as error:
            Draft7Validator(self.schema).validate(payload)
        self.assertEqual(list(error.exception.path), ["acceptance", 0])
        self.assertEqual(json.dumps(payload), before)

    def test_invalid_schema_keywords_are_rejected(self):
        with self.assertRaises(SchemaError):
            Draft7Validator.check_schema({"type": "object", "required": "id"})

    def test_enums_match_the_engine_constants(self):
        for key, expected in (
                ("capability", model.CAPABILITIES),
                ("status", model.TASK_STATUSES),
        ):
            with self.subTest(key=key):
                self.assertEqual(sorted(self.properties[key]["enum"]),
                                 sorted(expected))
        self.assertEqual(self.properties["optimization_stage"]["type"], "string")
        self.assertNotIn("enum", self.properties["optimization_stage"])
        gates = [""] + [spec["id"] for spec in model.GATE_SPECS]
        self.assertEqual(sorted(self.properties["gate"]["enum"]), sorted(gates))

    def test_the_optimization_bundle_kind_is_accepted(self):
        """``add_task`` renames a staged task's kind; the schema must know it."""
        self.assertIn("optimization-bundle", self.properties["kind"]["enum"])


class TestArchitectureConstraintsSchema(unittest.TestCase):
    """Every top-level key ``architecture.validate`` reads must be declared,
    or an agent authoring the contract from the schema cannot know about it."""

    def test_declared_keys_cover_what_validate_reads(self):
        schema = _schema("architecture-constraints.schema.json")
        declared = set(schema["properties"])
        read = {"schema_version", "test_command", "forbidden_patterns",
                "behaviour", "modules", "stages", "ir_levels", "cfg",
                "register_allocation", "validation_checks"}
        self.assertEqual(sorted(read - declared), [])

    def test_required_keys_are_what_validate_demands(self):
        schema = _schema("architecture-constraints.schema.json")
        self.assertEqual(
            sorted(schema["required"]),
            sorted(["schema_version", "modules", "stages", "validation_checks", "test_command"]))


if __name__ == "__main__":
    unittest.main()
