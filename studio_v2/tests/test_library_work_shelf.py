import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for shelf tests")
def test_work_shelf():
    subprocess.run(["node", str(Path(__file__).with_name("library_work_shelf.mjs"))], check=True, timeout=20)
