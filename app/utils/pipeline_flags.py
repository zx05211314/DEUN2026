from __future__ import annotations

SKIP_FLAG_MAP = {
    "skip_hybrid": "--skip-hybrid",
    "skip_zero_shot_task": "--skip-zero-shot-task",
    "skip_zero_shot_action": "--skip-zero-shot-action",
    "skip_zero_shot_emotion": "--skip-zero-shot-emotion",
    "skip_zero_shot_emotion_strength": "--skip-zero-shot-emotion-strength",
    "skip_emotion_strength": "--skip-emotion-strength",
    "skip_speaker": "--skip-speaker",
    "skip_graphs": "--skip-graphs",
    "skip_mission_timeline": "--skip-mission-timeline",
    "skip_character_rel": "--skip-character-rel",
}

SUPPORTED_SKIP_FLAGS = set(SKIP_FLAG_MAP.values())
