"""Checks tools/cm-patch.py, the patch of the USB chip's firmware that is not flashed.

Needs a dump of the USB chip's firmware in re/ (see tools/cm-dump.py); without it
everything here is skipped, as in CI.
"""
import hashlib
import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('cm_patch', ROOT / 'tools/cm-patch.py')
cm_patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm_patch)

DUMP = ROOT / 're/cm6631a-stu-a.bin'
PATCHED_SHA256 = 'e994dd774d25ae2372ff94274c96521ceacaa7dcb4f59316f887059e00e23e8e'
needs_dump = unittest.skipUnless(DUMP.exists(), "needs a dump of the USB chip's firmware in re/")


class Stub(unittest.TestCase):
    def test_jumps_land_on_the_end(self):
        code = cm_patch.stub()
        end = code.index(bytes([0xD0, 0x04]))  # POP 04
        cjne, jnz = code.index(0xB4), code.index(0x70)
        self.assertEqual(cjne + 3 + code[cjne + 2], end)
        self.assertEqual(jnz + 2 + code[jnz + 1], end)
        self.assertEqual(code[-3:], bytes([0x02, 0x5D, 0xE6]))


@needs_dump
class Patch(unittest.TestCase):
    def setUp(self):
        self.original = DUMP.read_bytes()
        self.patched = cm_patch.patch(self.original)

    def test_same_image_as_documented(self):
        self.assertEqual(hashlib.sha256(self.original).hexdigest(), cm_patch.DUMP_SHA256)
        self.assertEqual(hashlib.sha256(self.patched).hexdigest(), PATCHED_SHA256)

    def test_changes_only_the_call_and_the_empty_flash(self):
        diff = [a for a in range(len(self.original)) if self.original[a] != self.patched[a]]
        stub = cm_patch.STUB
        self.assertEqual(diff[:2], [cm_patch.SITE + 1, cm_patch.SITE + 2])
        self.assertTrue(all(stub <= a < stub + len(cm_patch.stub()) for a in diff[2:]))
        self.assertTrue(all(self.original[a] == 0xFF for a in diff[2:]))
        # the loader, the signature and the descriptors stay as they are
        self.assertEqual(self.patched[:0x2100], self.original[:0x2100])

    def test_in_the_emulator(self):
        chip = cm_patch.check(self.original, self.patched)
        self.assertEqual((chip.regs[0x60], chip.regs[0x61], chip.regs[0x1A], chip.regs[0x73]),
                         (0xA2, 0x06, 0xC0, 0x01))
        self.assertEqual(chip.regs[0x08], 0x12)  # the controller's status stays

    def test_refuses_another_image(self):
        with self.assertRaises(SystemExit):
            cm_patch.patch(self.patched)


if __name__ == '__main__':
    unittest.main()
