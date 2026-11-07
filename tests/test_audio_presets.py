from __future__ import annotations

import re

from vided.audio_presets import get_audio_preset, list_audio_presets


def test_audio_presets_are_small_and_named() -> None:
    presets = list_audio_presets()

    assert [preset.name for preset in presets] == ["none", "level", "voice-safe"]
    assert get_audio_preset("none").filter_chain is None
    for name in ("level", "voice-safe"):
        filters = str(get_audio_preset(name).filter_chain)
        target = re.search(r"(?:^|[,;])loudnorm=[^,;]*?\bI=([^:,;]+)", filters)
        assert target is not None
        assert float(target[1]) == -18
    assert "acompressor=" in str(get_audio_preset("voice-safe").filter_chain)
