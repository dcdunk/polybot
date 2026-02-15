from __future__ import annotations

import json

from src.core.strategy_state_store import StrategyStateStore


def test_load_returns_defaults_when_file_missing(tmp_path):
    path = tmp_path / "state.json"
    store = StrategyStateStore(str(path))
    defaults = {"a": True, "b": False}

    loaded = store.load(defaults)

    assert loaded == defaults


def test_load_merges_known_boolean_keys_only(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"a": False, "unknown": True, "b": "bad"}))
    store = StrategyStateStore(str(path))
    defaults = {"a": True, "b": False}

    loaded = store.load(defaults)

    assert loaded == {"a": False, "b": False}


def test_save_persists_json_atomically(tmp_path):
    path = tmp_path / "state.json"
    store = StrategyStateStore(str(path))

    store.save({"a": True, "b": False})

    data = json.loads(path.read_text())
    assert data == {"a": True, "b": False}
