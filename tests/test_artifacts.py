import contextlib
import gzip
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from check_artifacts import compare_symbols, main, read_symvers


class SymbolTests(unittest.TestCase):
    def setUp(self):
        self.stock = {'schedule': {'crc': '0xab', 'module': 'vmlinux',
                                  'export': 'EXPORT_SYMBOL', 'namespace': ''}}

    def test_equal_and_added_exports(self):
        self.assertTrue(compare_symbols(self.stock, self.stock)['passed'])
        actual = {**self.stock, 'ksu_extra': self.stock['schedule']}
        report = compare_symbols(self.stock, actual)
        self.assertTrue(report['passed'])
        self.assertEqual(report['added_exports'], ['ksu_extra'])

    def test_missing_crc_and_namespace_change_rejected(self):
        self.assertFalse(compare_symbols(self.stock, {})['passed'])
        for field in ('crc', 'namespace', 'export', 'module'):
            actual = {'schedule': {**self.stock['schedule'], field: 'changed'}}
            self.assertFalse(compare_symbols(self.stock, actual)['passed'])

    def test_read_real_format_and_empty_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'Module.symvers'
            path.write_text('0xab\tschedule\tvmlinux\tEXPORT_SYMBOL\t\n')
            self.assertEqual(read_symvers(path), self.stock)
            path.write_text('')
            with self.assertRaises(ValueError):
                read_symvers(path)


class ImageTests(unittest.TestCase):
    def fixture(self, directory):
        dist = Path(directory)
        image = bytearray(128)
        image[56:60] = b'ARM\x64'
        struct.pack_into('<Q', image, 16, 4096)  # Includes BSS, bigger than file.
        (dist / 'Image').write_bytes(image)
        (dist / 'Image.gz').write_bytes(gzip.compress(image))
        (dist / 'Image.lz4').write_bytes(b'mocked lz4 fixture, not a kernel build')
        (dist / 'kernelrelease.txt').write_text('5.15.123-test\n')
        (dist / 'Module.symvers').write_text('0xab\tschedule\tvmlinux\tEXPORT_SYMBOL\n')
        (dist / 'source-lock.json').write_text(json.dumps({'kernel': {'commit': 'fixed'},
                                                       'kernelsu': {'commit': 'ksu-fixed'}}))
        return dist, bytes(image)

    def run_check(self, dist, image, variant='stock'):
        with patch('sys.argv', ['check_artifacts', '--dist', str(dist), '--variant', variant]), \
             patch('check_artifacts.subprocess.run') as run, contextlib.redirect_stdout(io.StringIO()):
            run.return_value.stdout = image
            main()

    def test_bss_size_is_not_raw_file_size(self):
        with tempfile.TemporaryDirectory() as directory:
            dist, image = self.fixture(directory)
            self.run_check(dist, image)
            report = json.loads((dist / 'provenance.json').read_text())
            self.assertEqual(report['effective_image_size'], 4096)
            self.assertEqual(report['image_bytes'], 128)
            self.assertFalse(report['boot_tested'])
            self.assertTrue(report['rebuilt_not_official_binary'])

    def test_bad_magic_and_mismatched_gzip_rejected(self):
        for defect in ('magic', 'gzip'):
            with tempfile.TemporaryDirectory() as directory:
                dist, image = self.fixture(directory)
                if defect == 'magic':
                    (dist / 'Image').write_bytes(b'\0' * 128)
                else:
                    (dist / 'Image.gz').write_bytes(gzip.compress(b'different'))
                with self.assertRaises(ValueError):
                    self.run_check(dist, image)

    def test_mismatched_lz4_and_missing_ksu_baseline_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            dist, image = self.fixture(directory)
            with self.assertRaises(ValueError):
                self.run_check(dist, b'different')
            with self.assertRaises(ValueError):
                self.run_check(dist, image, 'kernelsu')


if __name__ == '__main__':
    unittest.main()
