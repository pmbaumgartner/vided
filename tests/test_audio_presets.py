from __future__ import annotations

import re

import pytest

from vided.audio_presets import audio_filter_for_preset, list_audio_presets, normalize_audio_preset
from vided.errors import ValidationError


def test_audio_presets_are_small_and_named() -> None:
    presets = list_audio_presets()

    assert [preset.name for preset in presets] == ["none", "level", "voice-safe"]
    assert audio_filter_for_preset("none") is None
    for name in ("level", "voice-safe"):
        filters = str(audio_filter_for_preset(name))
        target = re.search(r"(?:^|[,;])loudnorm=[^,;]*?\bI=([^:,;]+)", filters)
        assert target is not None
        assert float(target[1]) == -18
    assert "acompressor=" in str(audio_filter_for_preset("voice-safe"))


def test_audio_preset_names_normalize_and_validate() -> None:
    assert normalize_audio_preset("voice-safe") == "voice-safe"

    with pytest.raises(ValidationError, match="audio preset must be one of"):
        normalize_audio_preset("laptop-noisy")
