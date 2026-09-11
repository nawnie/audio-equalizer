"""The running app must use the same .ico the desktop shortcut points at."""

from __future__ import annotations

import unittest
from pathlib import Path

from eqapp.ui.icon import ICON_PATH


class IconPathTests(unittest.TestCase):
    def test_shortcut_ico_is_in_the_assets_folder(self):
        self.assertEqual(ICON_PATH, Path(r"F:\AudioEQ\assets\audioeq.ico"))
        self.assertTrue(ICON_PATH.is_file())
        self.assertGreater(ICON_PATH.stat().st_size, 1000)
