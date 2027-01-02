import unittest

from windows_version import version_file, version_of


class WindowsVersion(unittest.TestCase):
    def test_only_version_tags_count(self):
        self.assertEqual(version_of("v1.20.3"), (1, 20, 3))
        for other in ("main", "9/merge", "v1.2", "v1.2.3-beta"):
            self.assertEqual(version_of(other), (0, 0, 0))

    def test_file(self):
        text = version_file("v1.2.3")
        self.assertIn("filevers=(1, 2, 3, 0), prodvers=(1, 2, 3, 0)", text)
        self.assertIn("StringStruct('ProductVersion', '1.2.3')", text)
        self.assertIn("StringStruct('ProductName', 'Warcraft Log Comparator')", text)
