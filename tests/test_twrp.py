"""Synthetic vendor_boot checks. These tests do not boot a device."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'check_twrp.py'
spec = importlib.util.spec_from_file_location('check_twrp', SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def synthetic(kind=2, bootconfig=b''):
    dtb = bytearray(72)
    struct.pack_into('>10I', dtb, 0, 0xd00dfeed, 72, 56, 72, 40, 17, 16, 0, 0, 16)
    struct.pack_into('>4I', dtb, 56, 1, 0, 2, 9)
    data = bytearray(16384 + (4096 if bootconfig else 0))
    data[:8] = b'VNDRBOOT'
    struct.pack_into('<II', data, 8, 4, 4096)
    struct.pack_into('<I', data, 24, 8)
    data[28:28 + len(checker.CMDLINE)] = checker.CMDLINE.encode()
    struct.pack_into('<IIQ', data, 2096, 2128, len(dtb), 0)
    struct.pack_into('<4I', data, 2112, 108, 1, 108, len(bootconfig))
    data[4096:4104] = b'ramdisk!'
    data[8192:8192 + len(dtb)] = dtb
    struct.pack_into('<III', data, 12288, 8, 0, kind)
    data[16384:16384 + len(bootconfig)] = bootconfig
    return data, hashlib.sha256(dtb).hexdigest()


class VendorBootTests(unittest.TestCase):
    def test_android_dt_table_stock_format(self):
        data, _ = synthetic()
        fdt = bytes(data[8192:8192 + 72])
        table = bytearray(64 + len(fdt))
        struct.pack_into('>8I', table, 0, 0xd7b7ab1e, len(table), 32, 32, 1, 32, 2048, 0)
        struct.pack_into('>8I', table, 32, len(fdt), 64, 0, 0, 0, 0, 0, 0)
        table[64:] = fdt
        data[8192:8192 + len(table)] = table
        struct.pack_into('<I', data, 2100, len(table))
        report = checker.check_image(data, hashlib.sha256(table).hexdigest())
        self.assertEqual(report['dtb_structure'], {'format': 'android-dt-table', 'entries': 1, 'page_size': 2048})
        for offset, value in [(4, 9999), (8, 31), (12, 31), (16, 0), (16, 100),
                              (20, 33), (24, 3), (28, 1), (32, 9999), (36, 32), (64, 0)]:
            corrupted = bytearray(table)
            struct.pack_into('>I', corrupted, offset, value)
            with self.subTest(offset=offset, value=value), self.assertRaises(ValueError):
                checker.check_dtb(corrupted)

    def test_android_dt_table_shared_and_overlapping_entries(self):
        data, _ = synthetic()
        fdt = bytes(data[8192:8192 + 72])
        table = bytearray(96 + len(fdt))
        struct.pack_into('>8I', table, 0, 0xd7b7ab1e, len(table), 32, 32, 2, 32, 2048, 0)
        for offset in (32, 64):
            struct.pack_into('>8I', table, offset, len(fdt), 96, offset, 0, 0, 0, 0, 0)
        table[96:] = fdt
        self.assertEqual(checker.check_dtb(table)['entries'], 2)
        struct.pack_into('>I', table, 68, 100)
        with self.assertRaises(ValueError):
            checker.check_dtb(table)

    def test_single_aosp_types_and_bootconfig(self):
        for kind in (0, 2):
            for config in (b'', b'androidboot.test=1\n'):
                with self.subTest(kind=kind, config=config):
                    data, digest = synthetic(kind, config)
                    report = checker.check_image(data, digest)
                    self.assertTrue(report['passed'])
                    self.assertEqual(report['ramdisk_entries'][0]['type'], kind)
                    self.assertFalse(report['boot_tested'])
                    self.assertFalse(report['avb_signature_verified'])
                    self.assertEqual(report['sections']['table']['padded_end'], 16384)

    def test_partition_sized_avb_footer_not_verified(self):
        data, digest = synthetic()
        data.extend(bytes(checker.PARTITION_SIZE - len(data)))
        data[-64:-60] = b'AVBf'
        report = checker.check_image(data, digest)
        self.assertTrue(report['avb_footer_present'])
        self.assertFalse(report['avb_signature_verified'])

    def test_multiple_entries(self):
        data, digest = synthetic()
        struct.pack_into('<4I', data, 2112, 216, 2, 108, 0)
        struct.pack_into('<III', data, 12288, 4, 0, 0)
        struct.pack_into('<III', data, 12396, 4, 4, 2)
        self.assertEqual(len(checker.check_image(data, digest)['ramdisk_entries']), 2)
        struct.pack_into('<I', data, 12400, 3)
        with self.assertRaisesRegex(ValueError, 'overlap'):
            checker.check_image(data, digest)

    def test_bad_header_and_sections(self):
        changes = [(8, 3), (12, 2048), (24, 0), (24, 0xffffffff),
                   (2096, 2129), (2100, 0), (2100, 0xffffffff),
                   (2112, 109), (2116, 0), (2116, 0xffffffff),
                   (2120, 107), (2124, 0xffffffff),
                   (12288, 0), (12288, 9), (12292, 1), (12296, 4)]
        for offset, value in changes:
            with self.subTest(offset=offset, value=value):
                data, digest = synthetic()
                struct.pack_into('<I', data, offset, value)
                with self.assertRaises(ValueError):
                    checker.check_image(data, digest)
        for length in (0, 2127, 4095, 8191, 12287, 16383):
            data, digest = synthetic()
            with self.subTest(length=length), self.assertRaises(ValueError):
                checker.check_image(data[:length], digest)
        data, digest = synthetic()
        data[:8] = b'BADMAGIC'
        with self.assertRaisesRegex(ValueError, 'magic'):
            checker.check_image(data, digest)
        data, digest = synthetic()
        data[28] = 0
        with self.assertRaisesRegex(ValueError, 'cmdline'):
            checker.check_image(data, digest)
        data, digest = synthetic()
        data[12300:12332] = b'x' * 32
        with self.assertRaisesRegex(ValueError, 'name'):
            checker.check_image(data, digest)

    def test_dtb_corruption_and_hash(self):
        for field, value in ((0, 0), (4, 1000), (8, 57), (12, 73),
                             (16, 41), (20, 16), (24, 18), (32, 1000), (36, 1000)):
            data, digest = synthetic()
            struct.pack_into('>I', data, 8192 + field, value)
            with self.subTest(field=field), self.assertRaises(ValueError):
                checker.check_image(data, digest)
        data, digest = synthetic()
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            checker.check_image(data)
        with self.assertRaisesRegex(ValueError, 'expected DTB'):
            checker.check_image(data, 'not-a-hash')

    def test_oversized_partition(self):
        data, digest = synthetic()
        data.extend(bytes(checker.PARTITION_SIZE + 1 - len(data)))
        with self.assertRaisesRegex(ValueError, 'partition'):
            checker.check_image(data, digest)

    def test_cli_standalone_success_failure_and_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Copy only the CLI, proving that source files are not required.
            script = root / 'check_twrp.py'
            script.write_bytes(SCRIPT.read_bytes())
            image = root / 'private-image.img'
            report_path = root / 'private-report.json'
            data, digest = synthetic()
            image.write_bytes(data)
            command = [sys.executable, '-B', str(script), '--image', str(image),
                       '--dtb-sha256', digest, '--report', str(report_path)]
            for mode in ('valid', 'corrupt', 'missing', 'report-failure'):
                if mode == 'corrupt':
                    image.write_bytes(b'bad')
                elif mode == 'missing':
                    image.unlink()
                elif mode == 'report-failure':
                    report_path.unlink()
                    report_path.mkdir()
                result = subprocess.run(command, cwd=root, capture_output=True, text=True,
                                        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
                self.assertEqual(result.returncode, 0 if mode == 'valid' else 1)
                self.assertNotIn(directory, result.stdout + result.stderr)
                self.assertEqual(result.stderr, '')
                report = json.loads(result.stdout)
                self.assertEqual(report['passed'], mode == 'valid')
                if mode != 'report-failure':
                    self.assertEqual(report, json.loads(report_path.read_text()))


if __name__ == '__main__':
    unittest.main()
