"""Settings come back from settings.json.backup when settings.json is lost."""

import json

import pytest

from tests.unit.test_settings_lock import make


@pytest.mark.parametrize(
    "main",
    [
        None,  # a save stopped between its two renames
        "{not json",  # a corrupt file
    ],
)
def test_settings_are_restored_from_the_backup(tmp_path, main):
    if main is not None:
        (tmp_path / "settings.json").write_text(main)
    (tmp_path / "settings.json.backup").write_text(json.dumps({"homeLat": 51.5}))

    m = make(tmp_path)
    m.loadSettings()

    assert m.settings["homeLat"] == 51.5
    assert json.loads((tmp_path / "settings.json").read_text())["homeLat"] == 51.5
