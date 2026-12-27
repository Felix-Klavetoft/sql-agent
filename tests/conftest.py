lazy from pathlib import Path

import pytest

from sql_agent.usage_log import FOLDER_VARIABLE


@pytest.fixture(autouse=True)
def log_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "usage"
    monkeypatch.setenv(FOLDER_VARIABLE, str(folder))
    return folder
