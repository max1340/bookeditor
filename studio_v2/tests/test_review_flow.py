import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for review flow tests")
def test_review_flow_pure_logic():
    subprocess.run(["node", str(Path(__file__).with_name("review_flow.mjs"))], check=True, timeout=20)
