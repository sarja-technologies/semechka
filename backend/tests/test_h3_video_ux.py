"""Tests for Semechka Video Generation UX & MiniMax H3 Upgrade (Phase 1)."""
from __future__ import annotations

import pytest

from semechka import media_res, prompt_override, video_attachments, video_duration
from semechka.adapters import spark_media

H3_LIMITS = {
    "resolutions": [[1376, 768], [768, 1376], [1056, 768], [960, 960]],
    "frames": [48, 362],
    "frame_step": 17,
    "fps": [24, 24],
    "durations": [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
    "duration_alignment": "h3_17k_plus_5",
    "output_fps_options": [24, 30, 48, 60],
}
H3_DEFAULTS = {"width": 1376, "height": 768, "frames": 124, "fps": 24, "seconds": 5}


def test_h3_duration_4_to_15_and_17k_plus_5_alignment():
    sp = video_duration.spec(H3_LIMITS, H3_DEFAULTS, max_seconds=15)
    assert sp["available"] is True
    assert sp["min"] == 4
    assert sp["max"] == 15
    assert sp["options"] == list(range(4, 16))
    assert sp["output_fps_options"] == [24, 30, 48, 60]

    for sec, expected_frames in [(4, 107), (5, 124), (8, 192), (10, 243), (12, 294), (15, 362)]:
        plan = video_duration.to_frames(sec, H3_LIMITS, H3_DEFAULTS, max_seconds=15)
        assert plan["frames"] == expected_frames
        assert (plan["frames"] - 5) % 17 == 0
        assert plan["fps"] == 24
        assert plan["seconds"] == sec
        assert plan["frames"] / 24 >= sec - 1e-6
        assert video_duration.check_frames(plan["frames"], 24, H3_LIMITS, H3_DEFAULTS, max_seconds=15) > 0

    with pytest.raises(video_duration.DurationError, match="4 to 15"):
        video_duration.to_frames(20, H3_LIMITS, H3_DEFAULTS, max_seconds=15)

    with pytest.raises(video_duration.DurationError, match="organisation limits"):
        video_duration.to_frames(12, H3_LIMITS, H3_DEFAULTS, max_seconds=10)


def test_resolution_2k_is_first_class_and_honest():
    caps = media_res.caps_of("video", H3_LIMITS)
    pl = media_res.plan("video", caps, "2K", "16:9", False, ai=True, ai_name="SeedVR2")
    assert pl["supported"] is True
    assert pl["target"] == {"w": 2560, "h": 1440}
    assert pl["native"] == {"w": 1376, "h": 768}
    assert pl["native_output"] is False
    assert pl["ai"] is True
    assert "AI upscaling" in pl["note"]
    assert pl["twok"] is None

    fp = media_res.finish_plan("video", (1376, 768), "2K", "16:9", False, ai_available=True)
    assert fp["use_ai"] is True
    assert len(fp["outputs"]) == 1
    assert fp["outputs"][0]["variant"] == "final"
    assert (fp["outputs"][0]["w"], fp["outputs"][0]["h"]) == (2560, 1440)


def test_h3_reference_mode_classification_and_validation():
    assert video_attachments.classify_route([])["mode"] == "t2v"
    assert video_attachments.classify_route([{"id": "1", "role": "first_frame", "kind": "image"}])["mode"] == "i2v_first"
    assert video_attachments.classify_route([{"id": "1", "role": "last_frame", "kind": "image"}])["mode"] == "i2v_last"
    assert video_attachments.classify_route([
        {"id": "1", "role": "first_frame", "kind": "image"},
        {"id": "2", "role": "last_frame", "kind": "image"},
    ])["mode"] == "flf2v"
    assert video_attachments.classify_route([
        {"id": "1", "role": "first_frame", "kind": "image"},
        {"id": "2", "role": "audio", "kind": "audio"},
    ])["mode"] == "fl2va_audio"
    assert video_attachments.classify_route([
        {"id": "1", "role": "subject", "kind": "image"},
        {"id": "2", "role": "style", "kind": "image"},
    ])["mode"] == "r2v_image"
    assert video_attachments.classify_route([
        {"id": "1", "role": "motion", "kind": "video"},
    ])["mode"] == "r2v_video"
    assert video_attachments.classify_route([
        {"id": "1", "role": "subject", "kind": "image"},
        {"id": "2", "role": "motion", "kind": "video"},
        {"id": "3", "role": "audio", "kind": "audio"},
    ])["mode"] == "omni_ref"

    # Incompatible mix must be rejected
    with pytest.raises(video_attachments.AttachmentRoleError) as exc:
        video_attachments.classify_route([
            {"id": "1", "role": "first_frame", "kind": "image"},
            {"id": "2", "role": "subject", "kind": "image"},
        ])
    assert exc.value.code == "incompatible_roles"

    # Exceeding reference image limit must be rejected
    with pytest.raises(video_attachments.AttachmentRoleError) as exc2:
        video_attachments.classify_route([{"id": str(i), "role": "subject", "kind": "image"} for i in range(10)])
    assert exc2.value.code == "too_many_pictures"


def test_prompt_override_deterministic_and_rejection():
    r1 = prompt_override.parse_deterministic(
        "A cinematic car commercial, 5 seconds, 24 FPS",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert r1["errors"] == []
    assert r1["overrides"] == {"seconds": 5, "output_fps": 24}

    r2 = prompt_override.parse_deterministic(
        "Create a 12-second launch video, 60 FPS, vertical 9:16",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert r2["errors"] == []
    assert r2["overrides"] == {"seconds": 12, "output_fps": 60, "aspect": "9:16"}

    r3 = prompt_override.parse_deterministic(
        "Epic drone shot over mountains, 10s, 48fps, 2K, widescreen",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert r3["errors"] == []
    assert r3["overrides"] == {"seconds": 10, "output_fps": 48, "quality": "2K", "aspect": "16:9"}

    # Unsupported duration: NEVER silently reduce! Must produce a clear explanation error.
    r4 = prompt_override.parse_deterministic(
        "Create a 30-second commercial at 60 FPS",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert "seconds" not in r4["overrides"]
    assert len(r4["errors"]) == 1
    assert "30s" in r4["errors"][0]
    assert "15" in r4["errors"][0]

    # 1 minute unsupported single clip
    r5 = prompt_override.parse_deterministic(
        "Create a 1-minute cinematic film at 60 FPS",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert len(r5["errors"]) == 1
    assert "60s" in r5["errors"][0]

    # Ambiguous range: ignored rather than guessing
    r6 = prompt_override.parse_deterministic(
        "Make a 5 or 10 seconds clip of ocean waves",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert "seconds" not in r6["overrides"]
    assert r6["notes"]

    # Decade false positive: "1980s neon city square" must NOT trigger duration or square aspect
    r7 = prompt_override.parse_deterministic(
        "A 1980s cyberpunk detective walking across a rain-slicked town square",
        model_limits=H3_LIMITS, model_defaults=H3_DEFAULTS, max_seconds=15, model_name="MiniMax H3",
    )
    assert r7["overrides"] == {}
    assert r7["errors"] == []


def test_spark_media_meta_preserves_h3_fields():
    doc = {
        "id": "minimax-h3",
        "kind": "video",
        "name": "MiniMax H3",
        "supported": True,
        "modes": ["t2v", "i2v", "flf", "r2v"],
        "audio": True,
        "references": 9,
        "limits": H3_LIMITS,
        "defaults": H3_DEFAULTS,
        "attachment_roles": ["first_frame", "last_frame", "subject", "style", "motion", "audio"],
        "output_fps_options": [24, 30, 48, 60],
    }
    meta = spark_media.media_meta(doc)
    assert meta["media"]["attachment_roles"] == ["first_frame", "last_frame", "subject", "style", "motion", "audio"]
    assert meta["media"]["output_fps_options"] == [24, 30, 48, 60]
    assert "media_attachments" in spark_media._VIDEO_KEYS
    assert "seconds" in spark_media._VIDEO_KEYS
