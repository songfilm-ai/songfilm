# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Shared pytest fixtures for the SongFilm backend tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from songfilm_api.config import Settings, set_settings
from songfilm_api.db import init_db
from songfilm_api.extensions import set_extensions
from songfilm_api.main import create_app


@pytest.fixture(autouse=True)
def _no_syncnet_by_default() -> Iterator[None]:
    """Pin PyTorch as unavailable so lip-sync defaults match CI whatever is installed locally.

    Tests of the SyncNet default patch ``service.syncnet_available`` back to True. This restores
    the attribute itself instead of requesting ``monkeypatch``: an autouse fixture that requests
    it would set it up before ``client`` and so undo every test's patches after ``client``'s
    teardown, which still calls into some of them.
    """
    from songfilm_api import service

    original = service.syncnet_available
    service.syncnet_available = lambda: False  # type: ignore[assignment]
    try:
        yield
    finally:
        service.syncnet_available = original  # type: ignore[assignment]


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(data_dir=tmp_path / "songfilm_data")
    set_settings(settings)
    set_extensions(None)
    init_db()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    set_extensions(None)
    set_settings(None)
