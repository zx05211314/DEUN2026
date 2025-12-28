REQUIRED_ARTIFACTS = {
    "items": "items.json",
    "relations": "relations.json",
    "relations_with_context": "relations_with_context.json",
    "inferred_relations": "inferred_relations.json",
    "semantic_relations": "semantic_relations.json",
    "timeline": "timeline.json",
}

LEGACY_REQUIRED_ARTIFACTS = {
    "items": "items.json",
    "relations": "relations.json",
    "semantic_relations": "semantic_relations.json",
    "timeline": "timeline.json",
}

OPTIONAL_ARTIFACTS = {
    "graph": "graph.json",
    "inference_graph": "inference_graph.json",
    "semantic_graph": "semantic_graph.json",
    "timeline_base": "timeline_base.json",
    "timeline_speaker": "timeline_speaker.json",
    "mission_timeline": "mission_timeline.json",
    "speaker_summary": "speaker_summary.json",
    "character_relations": "character_relations.json",
}

RUN_METADATA = {
    "run_metadata": "metadata.json",
}

BOOK_LEVEL_ARTIFACTS = {
    "metadata_summary": "metadata_summary.json",
}

RUN_ARTIFACTS = {**REQUIRED_ARTIFACTS, **OPTIONAL_ARTIFACTS, **RUN_METADATA}

ALL_ARTIFACTS = {**RUN_ARTIFACTS, **BOOK_LEVEL_ARTIFACTS}

CONTRACT_VERSION = "1.2"
