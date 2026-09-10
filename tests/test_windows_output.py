"""Windows default-output listing. Live set/restore is a separate probe so a
failed unit test cannot leave the machine on the wrong speakers."""

from __future__ import annotations

import unittest

from eqapp.routing import normalize_endpoint_name
from eqapp.windows_output import find_render_endpoint, list_render_endpoints


class ListEndpointsTests(unittest.TestCase):
    def test_this_machine_exposes_the_soundbar_and_steam_speakers(self):
        endpoints = list_render_endpoints()
        names = [normalize_endpoint_name(e.friendly_name) for e in endpoints]
        self.assertTrue(any("soundbar" in n for n in names), names)
        self.assertTrue(any("steam streaming speakers" in n for n in names), names)

    def test_find_by_portaudio_label_ignores_loopback_decorations(self):
        found = find_render_endpoint("Speakers (Steam Streaming Speakers)  (system audio)")
        self.assertIsNotNone(found)
        self.assertIn("steam streaming speakers", normalize_endpoint_name(found.friendly_name))
        self.assertTrue(found.device_id.startswith("{"))

    def test_takeover_moves_default_to_steam_and_restore_puts_it_back(self):
        from eqapp.windows_output import DefaultSwitcher, get_default_render_id
        original = get_default_render_id(1)
        self.assertIsNotNone(original)
        switcher = DefaultSwitcher()
        try:
            error = switcher.take_over("Speakers (Steam Streaming Speakers)")
            self.assertIsNone(error, error)
            steam = find_render_endpoint("Speakers (Steam Streaming Speakers)")
            self.assertEqual(get_default_render_id(1), steam.device_id)
        finally:
            switcher.restore()
        self.assertEqual(get_default_render_id(1), original)
