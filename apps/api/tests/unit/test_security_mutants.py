"""The security mutation tool stays usable (M5): every mutant's pattern must match its
source file exactly once, or a refactor silently turned the mutant into a no-op."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

API = Path(__file__).resolve().parents[2]


def _tool() -> Any:
    spec = importlib.util.spec_from_file_location(
        "security_mutants", API / "scripts" / "security_mutants.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def test_every_mutant_still_applies_exactly_once() -> None:
    tool = _tool()
    assert len(tool.MUTANTS) == 19
    assert len({m.id for m in tool.MUTANTS}) == 19
    for mutant in tool.MUTANTS:
        source = (API / mutant.path).read_text()
        assert source.count(mutant.old) == 1, f"{mutant.id} ({mutant.what}) no longer applies"
        assert mutant.old != mutant.new


def test_the_tool_refuses_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    assert _tool().main([]) == 2


def test_an_interrupted_run_is_restored_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = _tool()
    target = tmp_path / "src" / "module.py"
    target.parent.mkdir()
    target.write_text("mutated")
    backup = tmp_path / ".mutation-backup"
    backup.mkdir()
    (backup / "src__module.py").write_text("original")
    monkeypatch.setattr(tool, "API", tmp_path)
    monkeypatch.setattr(tool, "BACKUP", backup)
    tool.restore_leftovers()
    assert target.read_text() == "original"
    assert not backup.exists()
