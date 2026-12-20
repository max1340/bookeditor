"""Прогресс очереди: покнижный процент отдельно от общего, порядок очереди (JS-логика), настройка порядка."""
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from studio_v2.app.core.config import DEFAULT_SETTINGS_V2, SettingsStoreV2
from studio_v2.app.server.state import WebBridge


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for queue progress tests")
def test_queue_progress_js_logic():
    subprocess.run(["node", str(Path(__file__).with_name("queue_progress.mjs"))], check=True, timeout=20)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for workflow tests")
def test_workflow_handlers():
    subprocess.run(["node", "--test", str(Path(__file__).with_name("workflow.test.mjs"))], check=True, timeout=20)


def test_progress_event_pct_is_book_pct_and_run_pct_is_separate():
    it = {"id": "b1"}
    ev = WebBridge._make_progress_event(it, 0.13, 5, None, "", run_frac=0.341)
    assert ev["item_id"] == "b1"
    assert ev["pct"] == 13 and ev["pct_exact"] == 13.0 and ev["frac"] == 0.13
    assert ev["run_pct"] == 34 and ev["run_pct_exact"] == 34.1 and ev["run_frac"] == 0.341


def test_progress_event_without_run_frac_has_no_run_fields():
    ev = WebBridge._make_progress_event({"id": "b1"}, 0.5, 1, None, "")
    assert ev["pct"] == 50
    assert "run_pct" not in ev


def test_queue_sort_setting_default_and_sanitize():
    assert DEFAULT_SETTINGS_V2.get("queue_sort") == "auto"
    with tempfile.TemporaryDirectory() as td:
        store = SettingsStoreV2(Path(td) / "settings.json")
        assert store.load().get("queue_sort") == "auto"
        assert store.save({"queue_sort": "added"}).get("queue_sort") == "added"
        assert SettingsStoreV2(Path(td) / "settings.json").load().get("queue_sort") == "added"
        assert store.save({"queue_sort": "weird"}).get("queue_sort") == "auto"


def test_queue_collapsed_groups_setting():
    assert DEFAULT_SETTINGS_V2.get("queue_collapsed_groups") == ["done"]
    with tempfile.TemporaryDirectory() as td:
        store = SettingsStoreV2(Path(td) / "settings.json")
        assert store.save({"queue_collapsed_groups": ["review", "bogus", "done"]}).get("queue_collapsed_groups") == ["review", "done"]
        assert store.save({"queue_collapsed_groups": []}).get("queue_collapsed_groups") == []
