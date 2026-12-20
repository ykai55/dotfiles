from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class NiriTogglePopupTests(unittest.TestCase):
    def setUp(self):
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        self.runtime = runtime.name

    def actions(self, focused: str, windows: str = "[]") -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            niri = Path(directory) / "niri"
            niri.write_text("""#!/bin/sh
case "$*" in
    "msg -j focused-window") echo "$FOCUSED" ;;
    "msg -j windows") echo "$WINDOWS" ;;
    *) echo "$*" ;;
esac
""")
            niri.chmod(0o755)
            result = subprocess.run(
                [Path(__file__).resolve().parents[1] / "niri-toggle-popup"],
                env={**os.environ, "PATH": directory + os.pathsep + os.environ["PATH"],
                     "XDG_RUNTIME_DIR": self.runtime, "NIRI_SOCKET": "/mock/niri.sock",
                     "FOCUSED": focused, "WINDOWS": windows},
                capture_output=True, text=True, check=True,
            )
            return result.stdout.splitlines()

    def test_float_resize_and_center(self):
        self.assertEqual(
            self.actions('{"id":7,"is_floating":false,"layout":{"window_size":[700,900]}}',
                         '[{"id":7,"is_floating":true}]'),
            [
                "msg action move-window-to-floating --id 7",
                "msg action set-window-width --id 7 70%",
                "msg action set-window-height --id 7 70%",
                "msg action center-window --id 7",
            ],
        )

    def test_restore_each_window_width_once(self):
        self.actions('{"id":7,"is_floating":false,"layout":{"window_size":[700,900]}}')
        self.actions('{"id":8,"is_floating":false,"layout":{"window_size":[920,900]}}')
        for window_id, width in [(7, 700), (8, 920)]:
            focused = f'{{"id":{window_id},"is_floating":true}}'
            tile = f"msg action move-window-to-tiling --id {window_id}"
            self.assertEqual(self.actions(focused), [
                tile, f"msg action set-window-width --id {window_id} {width}",
            ])
            self.assertEqual(self.actions(focused), [tile])

    def test_return_to_tiling(self):
        self.assertEqual(self.actions('{"id":7,"is_floating":true}'),
                         ["msg action move-window-to-tiling --id 7"])

    def test_no_focus(self):
        self.assertEqual(self.actions("null"), [])

    def test_skip_center_after_return_to_tiling(self):
        actions = self.actions('{"id":7,"is_floating":false}', '[{"id":7,"is_floating":false}]')
        self.assertNotIn("msg action center-window --id 7", actions)
