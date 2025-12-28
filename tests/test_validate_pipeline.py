import unittest

from scripts import validate_pipeline


class TestValidatePipeline(unittest.TestCase):
    def test_optional_fields_missing_are_counted(self) -> None:
        records = [
            {
                "character": "a",
                "item": "b",
                "verb": "uses",
                "action_type": "attack",
            }
        ]

        result = validate_pipeline._validate_records(
            records,
            required_fields=validate_pipeline.REQUIRED_FIELDS["inferred_relations.json"],
            optional_fields=validate_pipeline.OPTIONAL_FIELDS["inferred_relations.json"],
            optional_types=validate_pipeline.OPTIONAL_FIELD_TYPES["inferred_relations.json"],
        )

        self.assertEqual(result["missing_required"]["character"], 0)
        self.assertEqual(result["missing_required"]["action_type"], 0)
        self.assertEqual(result["missing_optional"]["power_level"], 1)
        self.assertEqual(result["missing_optional"]["exclusive"], 1)
        self.assertEqual(result["type_warnings"], [])

    def test_optional_field_types(self) -> None:
        records = [
            {
                "character": "a",
                "item": "b",
                "verb": "uses",
                "action_type": "attack",
                "power_level": "high",
                "exclusive": "no",
            }
        ]

        result = validate_pipeline._validate_records(
            records,
            required_fields=validate_pipeline.REQUIRED_FIELDS["inferred_relations.json"],
            optional_fields=validate_pipeline.OPTIONAL_FIELDS["inferred_relations.json"],
            optional_types=validate_pipeline.OPTIONAL_FIELD_TYPES["inferred_relations.json"],
        )

        self.assertEqual(result["missing_optional"]["power_level"], 0)
        self.assertEqual(result["missing_optional"]["exclusive"], 0)
        self.assertEqual(len(result["type_warnings"]), 2)


if __name__ == "__main__":
    unittest.main()
