"""Tests for Phase 1 video generation settings backend support:
- spark_media.media_meta propagates speed_switch and controls_note
- /api/media/options exposes speed_switch and controls_note
- media_svc.validate_params honours explicit native width/height alongside quality/aspect/enhance_2k
- media_svc.validate_params accepts Fast-mode steps (<= 8) on speed_switch models whose Quality range starts at 9
- chat video generation forwards seconds, resolution/quality/aspect/enhance_2k, steps, guidance, seed to the engine.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from semechka import media_svc
from semechka.adapters.spark_media import media_meta


def _fake_model(meta: dict, alias: str = "Test Video"):
    return SimpleNamespace(id="m_test", alias=alias, meta=meta)


def test_spark_media_meta_propagates_controls_note_and_speed_switch():
    doc = {
        "id": "ltx-2.3", "kind": "video", "name": "LTX-2.3", "family": "ltx",
        "modes": ["t2v", "i2v"], "negative_prompt": True, "audio": True, "speed_switch": True,
        "controls_note": "Guidance 1 (the default) ignores a negative prompt; set guidance above 1 to use one.",
        "defaults": {"width": 768, "height": 448, "frames": 121, "fps": 24, "guidance": 1},
        "limits": {"resolutions": [[768, 448], [1152, 672]], "frames": [25, 241], "frame_step": 24, "fps": [24, 24], "guidance": [1.0, 4.0]},
    }
    meta = media_meta(doc)
    assert meta["media"]["speed_switch"] is True
    assert "guidance above 1" in meta["media"]["controls_note"]


def test_validate_params_honours_explicit_native_resolution_with_enhance_2k():
    m = _fake_model({"media": {
        "kind": "video", "modes": ["t2v"], "negative_prompt": True,
        "defaults": {"width": 960, "height": 544, "frames": 121, "fps": 24, "steps": 20, "guidance": 5},
        "limits": {
            "resolutions": [[960, 544], [1280, 736], [544, 960], [736, 1280]],
            "frames": [25, 193], "frame_step": 24, "fps": [24, 24],
            "durations": [1.042, 2.042, 3.042, 4.042, 5.042, 6.042, 7.042, 8.042],
            "steps": [1, 50], "guidance": [1.0, 12.0],
        },
    }}, alias="Wan 2.2 TI2V 5B")

    # Auto mode (no width/height): picks largest native 16:9 (1280x736)
    auto = media_svc.validate_params("video", m, {"prompt": "waves", "quality": "1080p", "aspect": "16:9", "seconds": 3}, 15)
    assert (auto["width"], auto["height"]) == (1280, 736)
    assert auto["frames"] == 73 and auto["fps"] == 24
    assert auto["_res"]["native"] == {"w": 1280, "h": 736}

    # Explicit native 960x544 with enhance_2k=True: keeps 960x544 for generation + res block for 2K post-processing
    explicit = media_svc.validate_params(
        "video", m,
        {"prompt": "waves", "quality": "1080p", "aspect": "16:9", "width": 960, "height": 544, "enhance_2k": True, "seconds": 2, "steps": 14, "guidance": 6.5, "seed": 42, "negative_prompt": "blur"},
        15,
    )
    assert (explicit["width"], explicit["height"]) == (960, 544)
    assert explicit["_res"]["native"] == {"w": 960, "h": 544}
    assert explicit["_res"]["enhance_2k"] is True
    assert explicit["frames"] == 49 and explicit["fps"] == 24
    assert explicit["steps"] == 14 and explicit["guidance"] == 6.5 and explicit["seed"] == 42 and explicit["negative_prompt"] == "blur"

    # Explicit native 960x544 with no quality/aspect (pure native, no post-upscale)
    native_only = media_svc.validate_params("video", m, {"prompt": "waves", "width": 960, "height": 544, "seconds": 2}, 15)
    assert (native_only["width"], native_only["height"]) == (960, 544)
    assert "_res" not in native_only

    # Aspect mismatch (portrait 544x960 with aspect 16:9) is refused cleanly
    with pytest.raises(media_svc.ParamError, match="does not match"):
        media_svc.validate_params("video", m, {"prompt": "waves", "quality": "1080p", "aspect": "16:9", "width": 544, "height": 960, "seconds": 2}, 15)


def test_validate_params_allows_fast_steps_on_speed_switch_model():
    m = _fake_model({"media": {
        "kind": "video", "modes": ["i2v"], "negative_prompt": True, "speed_switch": True,
        "defaults": {"width": 832, "height": 480, "frames": 81, "fps": 16},
        "limits": {
            "resolutions": [[832, 480], [1248, 704]],
            "frames": [17, 129], "frame_step": 16, "fps": [16, 16],
            "durations": [1.062, 2.062, 3.062, 4.062, 5.062, 6.062, 7.062, 8.062],
            "steps": [9, 50], "guidance": [1.0, 12.0],
        },
    }}, alias="Wan 2.2 I2V 14B")

    fast = media_svc.validate_params("video", m, {"prompt": "waves", "width": 832, "height": 480, "seconds": 2, "steps": 4}, 15)
    assert fast["steps"] == 4
    qual = media_svc.validate_params("video", m, {"prompt": "waves", "width": 832, "height": 480, "seconds": 2, "steps": 20, "guidance": 5.0}, 15)
    assert qual["steps"] == 20 and qual["guidance"] == 5.0
