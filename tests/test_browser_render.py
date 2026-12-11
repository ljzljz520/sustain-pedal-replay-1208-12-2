"""Run the headless browser render checks when node is available."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

_HERE = Path(__file__).parent / "browser_stub"
_NODE = shutil.which("node")


@unittest.skipUnless(_NODE, "node is not installed")
class BrowserRenderTest(unittest.TestCase):
    def _run(self, script: str) -> None:
        result = subprocess.run(
            [_NODE, str(_HERE / script)], capture_output=True, text=True,
            timeout=60)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)

    def test_rehearsal_viewer_renders(self) -> None:
        self._run("render_check.js")

    def test_acceptance_viewer_renders(self) -> None:
        self._run("acceptance_render_check.js")


if __name__ == "__main__":
    unittest.main()
