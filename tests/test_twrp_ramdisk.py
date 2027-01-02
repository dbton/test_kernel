"""Synthetic offline acceptance tests. No kernel build or image execution."""
import contextlib
import gzip
import importlib.util
import io
import json
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location('ramdisk', Path(__file__).resolve().parents[1] / 'scripts/check_twrp_ramdisk.py')
ramdisk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ramdisk)


def archive(entries, crc=False):
    data = bytearray()
    for name, mode, content in list(entries) + [('TRAILER!!!', 0, b'')]:
        raw = name.encode() + b'\0'
        fields = [1, mode, 0, 0, 1, 0, len(content), 0, 0, 0, 0, len(raw), sum(content) if crc else 0]
        data += (b'070702' if crc else b'070701') + ''.join(f'{n:08x}' for n in fields).encode() + raw
        data += b'\0' * (-len(data) % 4)
        data += content
        data += b'\0' * (-len(data) % 4)
    return bytes(data)


def elf():
    data = bytearray(128)
    data[:7] = b'\x7fELF\x02\x01\x01'
    struct.pack_into('<HHI', data, 16, 2, 183, 1)
    struct.pack_into('<Q', data, 24, 0x1078)
    struct.pack_into('<QQ', data, 32, 64, 0)
    struct.pack_into('<5H', data, 52, 64, 56, 1, 64, 0)
    struct.pack_into('<II6Q', data, 64, 1, 5, 120, 0x1078, 0, 8, 8, 4096)
    data[120:] = b'TWRP!!!!'
    return bytes(data)


def contents():
    entries = [('system/bin/recovery', 0o100755, elf()),
               ('twres/ui.xml', 0o100644, b'<recovery><TWRP/></recovery>'),
               ('first_stage_ramdisk/fstab.mt6789', 0o100644, b'/dev/block/by-name/system /system ext4 ro wait\n')]
    for i in range(197):
        entries.append((f'lib/modules/m{i}.ko', 0o100644, b'synthetic module'))
    entries += [('lib/modules/modules.load', 0o100644, b'm0.ko\nm1.ko\n'),
                ('lib/modules/modules.dep', 0o100644,
                 ''.join(f'm{i}.ko: ' + ('m0.ko' if i else '') + '\n' for i in range(197)).encode())]
    return entries


def image(fragments, kinds=None):
    page = 4096
    data = bytearray(page)
    data[:8] = b'VNDRBOOT'
    struct.pack_into('<II', data, 8, 4, page)
    struct.pack_into('<I', data, 24, sum(map(len, fragments)))
    struct.pack_into('<II', data, 2096, 2128, 0)
    struct.pack_into('<4I', data, 2112, 108 * len(fragments), len(fragments), 108, 0)
    for fragment in fragments:
        data += fragment
    data += b'\0' * (-len(data) % page)
    offset = 0
    for i, fragment in enumerate(fragments):
        entry = bytearray(108)
        struct.pack_into('<III', entry, 0, len(fragment), offset, kinds[i] if kinds is not None else 3)
        entry[12:16] = b'test'
        struct.pack_into('<I', entry, 44, i)
        data += entry
        offset += len(fragment)
    data += b'\0' * (-len(data) % page)
    return bytes(data)


class RamdiskTests(unittest.TestCase):
    def test_raw_gzip_and_fragment_merge(self):
        entries = contents()
        report = ramdisk.check_image(image([archive(entries[:2]), gzip.compress(archive(entries[2:]))]))
        self.assertTrue(report['passed'])
        self.assertEqual(report['module_count'], 197)
        self.assertEqual(len(report['fragments']), 2)
        self.assertEqual(report['recovery'], 'system/bin/recovery')

    def test_crc_and_root_and_relative_symlink(self):
        data = archive([('.', 0o40755, b''), ('./etc', 0o40755, b''),
                        ('./etc/a', 0o100644, b'yes'), ('etc/link', 0o120777, b'a')], crc=True)
        parsed = ramdisk.parse_newc(data)
        ramdisk.validate_tree(parsed)
        self.assertIn('etc/a', parsed)

    def test_unsafe_paths_and_symlinks(self):
        for name in ('/escape', '../escape', 'a/../../escape', 'a//b', 'a/./b', 'a\\b', 'a\nsecret', './', 'a\0b'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ramdisk.parse_newc(archive([(name, 0o100644, b'x')]))
        for target in ('/etc/passwd', '../escape', 'a/../escape', ''):
            with self.subTest(target=target), self.assertRaises(ValueError):
                ramdisk.parse_newc(archive([('link', 0o120777, target.encode())]))

    def test_parent_symlink_and_cross_fragment_conflict(self):
        with self.assertRaises(ValueError):
            ramdisk.validate_tree(ramdisk.parse_newc(archive([('a', 0o120777, b'b'), ('a/file', 0o100644, b'x')])))
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            ramdisk.check_image(image([archive(contents()), archive([('twres/ui.xml', 0o100644, b'changed')])]))

    def test_empty_truncated_and_bad_newc(self):
        for raw in (b'', archive([]), archive([('x', 0o100644, b'x')])[:-1],
                    b'070701' + b'g' * 104, archive([('x', 0o100644, b'x')]) + b'bad'):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                ramdisk.parse_newc(raw)
        for mode in (0o020600, 0o010644, 0, 0o100644 | 0x100000):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                ramdisk.parse_newc(archive([('x', mode, b'x')]))
        with self.assertRaises(ValueError):
            ramdisk.parse_newc(archive([('x', 0o100644, b'x'), ('x', 0o100644, b'x')]))
        raw = bytearray(archive([('x', 0o100644, b'x')], crc=True))
        raw[102:110] = b'00000000'
        with self.assertRaisesRegex(ValueError, 'checksum'):
            ramdisk.parse_newc(bytes(raw))

    def test_missing_required_contents(self):
        for prefix in ('system/bin/recovery', 'twres/', 'first_stage_ramdisk/fstab', 'lib/modules/modules.load',
                       'lib/modules/modules.dep', 'lib/modules/m196.ko'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                ramdisk.check_image(image([gzip.compress(archive([e for e in contents() if not e[0].startswith(prefix)]))]))

    def test_bad_elf_or_missing_twrp(self):
        wrong_machine = bytearray(elf())
        struct.pack_into('<H', wrong_machine, 18, 62)
        bad_segment = bytearray(elf())
        struct.pack_into('<Q', bad_segment, 72, 99999)
        for bad in (b'TWRP', elf()[:64], bytes(wrong_machine), bytes(bad_segment), elf().replace(b'TWRP', b'NOPE')):
            with self.subTest(size=len(bad)), self.assertRaisesRegex(ValueError, 'AArch64'):
                entries = contents()
                entries[0] = ('system/bin/recovery', 0o100755, bad)
                ramdisk.check_image(image([archive(entries)]))
        entries = contents()
        entries[0] = ('system/bin/recovery', 0o100644, elf())
        with self.assertRaises(ValueError):
            ramdisk.check_image(image([archive(entries)]))

    def test_missing_dependency_and_invalid_fstab(self):
        for path, value in [('lib/modules/modules.load', b'absent.ko\n'),
                            ('lib/modules/modules.dep', b'm0.ko: absent.ko\n'),
                            ('lib/modules/modules.dep', b'm0.ko:\n'),
                            ('first_stage_ramdisk/fstab.mt6789', b'# comment only\n')]:
            entries = [(p, m, value if p == path else c) for p, m, c in contents()]
            with self.subTest(path=path), self.assertRaises(ValueError):
                ramdisk.check_image(image([archive(entries)]))

    def test_bad_resources_and_dependency_cycle(self):
        for bad in (b'<not-twrp/>', b'broken XML', b'<!DOCTYPE recovery><recovery/>',
                    b'<!DOCTYPE recovery [<!ENTITY x "boom">]><recovery>&x;</recovery>'):
            entries = [(p, m, bad if p == 'twres/ui.xml' else c) for p, m, c in contents()]
            with self.subTest(resource=bad), self.assertRaises(ValueError):
                ramdisk.check_image(image([archive(entries)]))
        deps = ''.join(f'm{i}.ko: ' + ('m1.ko' if i == 0 else 'm0.ko') + '\n' for i in range(197)).encode()
        entries = [(p, m, deps if p == 'lib/modules/modules.dep' else c) for p, m, c in contents()]
        with self.assertRaisesRegex(ValueError, 'cyclic'):
            ramdisk.check_image(image([archive(entries)]))

    def test_decompression_limits_and_corruption(self):
        raw = archive(contents())
        for compressed in (raw, gzip.compress(raw)):
            with self.assertRaisesRegex(ValueError, 'limit'):
                ramdisk.decompress(compressed, len(raw) - 1)
        for bad in (gzip.compress(raw)[:-4], gzip.compress(raw) + b'junk', b'not compressed'):
            with self.assertRaises(ValueError):
                ramdisk.decompress(bad)
        self.assertEqual(ramdisk.decompress(gzip.compress(raw[:100]) + gzip.compress(raw[100:])), raw)
        with self.assertRaises(ValueError):
            ramdisk.check_image(image([archive(contents()), archive([('extra', 0o100644, b'x')])]), len(raw))

    @unittest.skipUnless(shutil.which('lz4'), 'system lz4 not installed')
    def test_system_lz4_frame_and_legacy(self):
        raw = archive(contents())
        for options in ([], ['-l']):
            compressed = subprocess.run(['lz4', '-z', '-c'] + options, input=raw,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
            self.assertTrue(ramdisk.check_image(image([compressed]))['passed'])
            with self.assertRaisesRegex(ValueError, 'limit'):
                ramdisk.decompress(compressed, 1024)
            with self.assertRaises(ValueError):
                ramdisk.decompress(compressed[:-4])

    @unittest.skipUnless(shutil.which('lz4'), 'system lz4 not installed')
    def test_real_empty_platform_legacy_lz4(self):
        # Actual cloud layout: empty legacy PLATFORM, then legacy RECOVERY.
        empty = b'\x02\x21\x4c\x18'
        raw = archive(contents())
        raw += b'\0' * (-len(raw) % 512)
        recovery = subprocess.run(['lz4', '-z', '-l', '-c'], input=raw,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
        self.assertEqual(ramdisk.decompress(empty), b'')
        report = ramdisk.check_image(image([empty, recovery], kinds=[1, 2]))
        self.assertTrue(report['passed'])
        self.assertEqual(report['fragments'][0]['file_count'], 0)
        self.assertEqual(report['fragments'][0]['decompressed_bytes'], 0)
        self.assertEqual(report['module_count'], 197)
        for kind in (0, 2, 3):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'truncated newc header'):
                ramdisk.check_image(image([empty, recovery], kinds=[kind, 2]))
        with self.assertRaisesRegex(ValueError, 'missing executable'):
            ramdisk.check_image(image([empty], kinds=[1]))
        with self.assertRaisesRegex(ValueError, 'truncated newc header'):
            ramdisk.check_image(image([gzip.compress(b''), recovery], kinds=[1, 2]))
        with self.assertRaises(ValueError):
            ramdisk.check_image(image([empty + b'junk', recovery], kinds=[1, 2]))
        for path, mode, content in [('bin', 0o120644, b'/system/bin'),
                                    ('../escape', 0o100644, b'x')]:
            unsafe = archive(contents() + [(path, mode, content)])
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'unsafe archive path'):
                ramdisk.check_image(image([empty, gzip.compress(unsafe)], kinds=[1, 2]))
        with self.assertRaisesRegex(ValueError, 'truncated newc header'):
            ramdisk.check_image(image([empty, gzip.compress(b'070701')], kinds=[1, 2]))

    def test_lz4_missing(self):
        with mock.patch.object(ramdisk.subprocess, 'Popen', side_effect=FileNotFoundError('/private/path')):
            with self.assertRaisesRegex(ValueError, '^system lz4 unavailable$'):
                ramdisk.decompress(b'\x04\x22\x4d\x18bad')

    def test_table_bounds_overlap_gap_and_header(self):
        source = image([archive(contents()), archive([('extra', 0o100644, b'x')])])
        table = 4096 + ((sum(map(len, [archive(contents()), archive([('extra', 0o100644, b'x')])])) + 4095) // 4096) * 4096
        for offset, value in ((8, 3), (12, 0), (2096, 0), (2112, 1), (table + 4, 1),
                              (table + 108 + 4, 0), (table + 8, 9), (table, 0xffffffff)):
            bad = bytearray(source)
            struct.pack_into('<I', bad, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                ramdisk.check_image(bytes(bad))

    def test_cli_reports_no_absolute_input_and_no_runtime_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'private-image.img'
            report = Path(directory) / 'report.json'
            source.write_bytes(image([gzip.compress(archive(contents()))]))
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(ramdisk.main(['--image', str(source), '--report', str(report)]), 0)
            self.assertNotIn(directory, stdout.getvalue())
            result = json.loads(report.read_text())
            for key in ('boot_tested', 'crypto_verified', 'signature_verified'):
                self.assertFalse(result[key])
            original = source.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ramdisk.main(['--image', str(source), '--report', str(source)]), 1)
            self.assertEqual(source.read_bytes(), original)
            source.write_bytes(b'bad')
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(ramdisk.main(['--image', str(source), '--report', str(report)]), 1)
            self.assertNotIn(directory, stdout.getvalue())
            self.assertFalse(json.loads(report.read_text())['passed'])


if __name__ == '__main__':
    unittest.main()
