import shutil
import subprocess
from pathlib import Path

import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.server.state import StudioService  # noqa: E402


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for review flow tests")
def test_review_flow_pure_logic():
    subprocess.run(["node", str(Path(__file__).with_name("review_flow.mjs"))], check=True, timeout=20)


def _bare_service():
    svc = StudioService.__new__(StudioService)
    import threading

    svc._edits_lock = threading.Lock()
    svc._items_by_id = {}
    return svc


def test_review_stream_edits_returns_only_light_pending_revertible():
    from app.server.state import StudioService as S

    svc = _bare_service()
    svc._lang = lambda: "ru"
    base = {"revertible": True, "p_idx": 1, "kind": "typography", "before": "a", "after": "b"}
    svc._items_by_id["x"] = {"edits": [
        {**base, "id": "e1", "decision": "pending"},
        {**base, "id": "e2", "decision": "accepted"},
        {**base, "id": "e3", "decision": "pending", "native_skipped": {"reason_text": "n"}},
        {**base, "id": "e4", "decision": "pending", "revertible": False},
        {**base, "id": "e5", "decision": "pending", "p_idx": None},
        {**base, "id": "e6", "decision": "pending", "huge_blob": "x" * 1000},
    ]}
    res = S.review_stream_edits(svc, "x")
    assert res["ok"] and [c["id"] for c in res["edits"]] == ["e1", "e6"]
    assert res["pending_review_count"] == 2
    assert "huge_blob" not in res["edits"][1]
    assert S.review_stream_edits(svc, "missing")["ok"] is False
