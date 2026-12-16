"""Optional full JSON Schema validation, with local-only reference resolution."""

import itertools
import json
import unittest
from pathlib import Path

from callwatch.events import EventRecorder

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ImportError:
    Draft202012Validator = None


@unittest.skipUnless(
    Draft202012Validator, "install jsonschema>=4.18 for protocol tests"
)
class EventSchemaTests(unittest.TestCase):
    def test_all_event_combinations(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "callwatch-events-1.schema.json").read_text())
        stacks = json.loads((root / "callwatch-1.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        stack_uri = schema["$id"].rsplit("/", 1)[0] + "/callwatch-1.schema.json"
        registry = Registry().with_resource(stack_uri, Resource.from_contents(stacks))
        validator = Draft202012Validator(schema, registry=registry)

        def process():
            return None

        for flags in itertools.product([False, True], repeat=3):
            if not any(flags):
                continue
            options = dict(zip(("flow", "duration", "metadata"), flags))
            with self.subTest(**options):
                with EventRecorder(targets=[process], **options) as recording:
                    process()
                report = recording.as_dict()
                validator.validate(report)
                self.assertEqual(len(report["events"]), 1)
                del report["events"][0]["thread_id"]
                self.assertFalse(validator.is_valid(report))
