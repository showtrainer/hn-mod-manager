import unittest

from core import vdf


class VdfTests(unittest.TestCase):
    def test_nested_blocks_comments_and_escapes(self):
        text = r'''
        // a comment
        "libraryfolders"
        {
            "0"
            {
                "path"   "C:\\Program Files (x86)\\Steam"
                "apps" { "521890" "123456" }
            }
            "1" { "path" "D:\\SteamLibrary" } // trailing comment
        }
        '''
        data = vdf.loads(text)
        lib = data["libraryfolders"]
        self.assertEqual(lib["0"]["path"], r"C:\Program Files (x86)\Steam")
        self.assertEqual(lib["0"]["apps"]["521890"], "123456")
        self.assertEqual(lib["1"]["path"], r"D:\SteamLibrary")

    def test_bare_words_and_platform_tags(self):
        data = vdf.loads('AppState { appid 521890 [$WIN32] name "Hello Neighbor" }')
        self.assertEqual(data["AppState"], {"appid": "521890", "name": "Hello Neighbor"})

    def test_case_insensitive_lookup(self):
        self.assertEqual(vdf.get_ci({"InstallDir": "x"}, "installdir"), "x")
        self.assertIsNone(vdf.get_ci({}, "installdir"))

    def test_malformed_input_raises(self):
        for bad in ('"a" { "b" "c"', '"a" "b" }', '"unterminated', '"key"'):
            with self.subTest(bad=bad), self.assertRaises(vdf.VdfError):
                vdf.loads(bad)


if __name__ == "__main__":
    unittest.main()
