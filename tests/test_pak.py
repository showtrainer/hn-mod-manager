import tempfile
import unittest
from pathlib import Path

from core.pak import PakError, read_pak
from tests.fakes import make_pak


class PakTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_reads_files_plugin_names_and_overrides(self):
        p = make_pak(self.tmp / "a.pak", files=[
            "HelloNeighbor/Mods/Foxy/Content/A.uasset",
            "HelloNeighbor/Mods/Foxy/Content/B.uasset",
            "HelloNeighbor/Mods/Extra/Content/C.uasset",
            "HelloNeighbor/Content/Sounds/Scream.uasset",
        ])
        info = read_pak(p)
        self.assertEqual(info.version, 5)
        self.assertEqual(len(info.files), 4)
        self.assertEqual(info.plugin_names, ["Foxy", "Extra"])
        self.assertEqual(info.base_overrides, ["HelloNeighbor/Content/Sounds/Scream.uasset"])
        self.assertTrue(info.is_hello_neighbor)
        self.assertIsNone(info.index_error)

    def test_mount_point_is_prefixed(self):
        p = make_pak(self.tmp / "b.pak", mount="../../../HelloNeighbor/", files=["Mods/X/Content/A.uasset"])
        info = read_pak(p)
        self.assertEqual(info.files, ["HelloNeighbor/Mods/X/Content/A.uasset"])
        self.assertEqual(info.plugin_names, ["X"])

    def test_other_game_pak(self):
        info = read_pak(make_pak(self.tmp / "c.pak", files=["OtherGame/Content/A.uasset"]))
        self.assertFalse(info.is_hello_neighbor)

    def test_not_a_pak(self):
        p = self.tmp / "fake.pak"
        p.write_bytes(b"hello" * 100)
        with self.assertRaises(PakError):
            read_pak(p)

    def test_truncated_pak(self):
        p = make_pak(self.tmp / "t.pak", plugin="X")
        data = p.read_bytes()
        p.write_bytes(data[:40] + data[-45:])  # footer intact, index offset now past the end
        with self.assertRaises(PakError):
            read_pak(p)


if __name__ == "__main__":
    unittest.main()
