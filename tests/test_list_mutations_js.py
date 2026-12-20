from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "web" / "static" / "list-mutations.js"


def test_list_mutation_script_is_valid_javascript():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    subprocess.run(["node", "--check", str(SCRIPT)], check=True)


def test_list_mutation_script_uses_canonical_response_without_reload():
    source = SCRIPT.read_text()

    assert "canonicalItem(result.data, body)" in source
    assert "location.reload" not in source
    assert "data-list-mutation" in source
    assert "updateSummary(result.data)" in source
    assert "[data-list-summary]" in source


def test_deleting_an_item_also_removes_its_adjacent_search_panel():
    source = SCRIPT.read_text()

    assert "row.nextElementSibling?.matches('.search-panel')" in source
    assert "attachedPanel?.remove()" in source
