"""The installer must bring the version whose commands the documentation describes."""

import re
import unittest
from pathlib import Path


class ReleasePin(unittest.TestCase):
    def setUp(self):
        self.pin = dict(re.findall(r"^(RELEASE|SHA256)=(\S+)$", Path("install.sh").read_text(encoding="utf-8"), re.M))

    def test_the_installer_brings_the_protect_and_studio_commands(self):
        # graft.protect, graft samples and graft studio first shipped in 0.10.0
        version = tuple(int(part) for part in self.pin["RELEASE"].removeprefix("v").split("."))
        self.assertGreaterEqual(version, (0, 10, 0))

    def test_control_the_pin_is_a_release_with_a_checksum(self):
        self.assertRegex(self.pin["RELEASE"], r"^v\d+\.\d+\.\d+$")
        self.assertRegex(self.pin["SHA256"], r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
