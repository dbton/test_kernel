import contextlib
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from check_module_abi import SIGNATURE_MAGIC, compare_module, main, parse_module, read_symvers, merge_providers


def version(name='module_layout', crc=0x123):
    return struct.pack('<Q56s', crc, name.encode())


def elf(versions=None, modinfo=b'vermagic=5.15.123-air SMP mod_unload aarch64\0', extra=(), exports=()):
    if exports:
        strings = b'\0'
        symbols = b'\0' * 24
        for name, crc, index in exports:
            symbols += struct.pack('<IBBHQQ', len(strings), 0x10, 0, index, crc, 0)
            strings += ('__crc_' + name).encode() + b'\0'
        extra = (*extra, ('.strtab', 3, strings), ('.symtab', 2, symbols))
    names = b'\0.shstrtab\0__versions\0.modinfo\0'
    contents = [('.shstrtab', 3, names),
                ('__versions', 1, version() if versions is None else versions),
                ('.modinfo', 1, modinfo), *extra]
    for name, _, _ in extra:
        names += name.encode() + b'\0'
    contents[0] = ('.shstrtab', 3, names)
    payload = bytearray(b'\0' * 64)
    sections = [b'\0' * 64]
    for name, kind, data in contents:
        offset = len(payload)
        payload.extend(data)
        sections.append(struct.pack('<IIQQQQIIQQ', names.index(name.encode() + b'\0'),
                                    kind, 0, 0, offset, len(data),
                                    len(contents) - 1 if kind == 2 else 0, 0, 1,
                                    24 if kind == 2 else 0))
    shoff = len(payload)
    payload.extend(b''.join(sections))
    payload[:64] = struct.pack('<16sHHIQQQIHHHHHH', b'\x7fELF\x02\x01\x01' + b'\0' * 9,
                               1, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, len(sections), 1)
    return bytes(payload)


class ParserTests(unittest.TestCase):
    def test_valid_sections_versions_and_metadata(self):
        module = parse_module(elf(version() + version('schedule', 0xabcdef0123456789)))
        self.assertEqual(module['imports'], {'module_layout': 0x123, 'schedule': 0xabcdef0123456789})
        self.assertEqual(module['vermagic'], '5.15.123-air SMP mod_unload aarch64')
        self.assertEqual(module['signature'], {'present': False, 'trust_verified': False})

    def test_header_architecture_and_truncation_rejected(self):
        good = elf()
        for length in (0, 4, 63, 64, len(good) - 1):
            with self.subTest(length=length), self.assertRaises(ValueError):
                parse_module(good[:length])
        for offset, value in ((0, 0), (4, 1), (5, 2), (6, 0), (16, 2), (18, 62),
                              (20, 2), (52, 63), (58, 63), (60, 0), (62, 255)):
            bad = bytearray(good)
            bad[offset] = value
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                parse_module(bytes(bad))

    def test_section_bounds_and_names_rejected(self):
        good = elf()
        shoff = struct.unpack_from('<Q', good, 40)[0]
        for offset, fmt, value in ((40, '<Q', len(good) + 1),
                                   (shoff + 64 + 24, '<Q', len(good) + 1),
                                   (shoff + 128, '<I', 999),
                                   (shoff + 128 + 32, '<Q', len(good) + 1)):
            bad = bytearray(good)
            struct.pack_into(fmt, bad, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                parse_module(bytes(bad))
        with self.assertRaises(ValueError):
            parse_module(elf(extra=(('__versions', 1, version()),)))

    def test_malformed_versions_rejected(self):
        for raw in (b'', b'x', version()[:-1], struct.pack('<Q', 1) + b'x' * 56,
                    version(''), version('bad symbol'), version() * 2,
                    struct.pack('<Q', 1) + b'\xff\0' + b'\0' * 54):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_module(elf(raw))

    def test_module_metadata_rejected(self):
        for raw in (b'', b'vermagic=x', b'license=GPL\0', b'vermagic=\0',
                    b'vermagic= \0', b'vermagic=x\0vermagic=x\0', b'bad\0',
                    b'=emptykey\0', b'vermagic=\xff\0'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_module(elf(modinfo=raw))

    def test_signature_is_present_not_trusted(self):
        trailer = bytes((0, 0, 2, 3, 2, 0, 0, 0)) + struct.pack('>I', 4)
        module = parse_module(elf() + b'BobIDsign' + trailer + SIGNATURE_MAGIC)
        self.assertTrue(module['signature']['present'])
        self.assertFalse(module['signature']['trust_verified'])
        self.assertEqual(module['signature']['signer_hex'], b'Bob'.hex())
        for data in (SIGNATURE_MAGIC, elf() + b'\0' * 12 + SIGNATURE_MAGIC,
                     elf() + trailer[:8] + struct.pack('>I', 0xffffffff) + SIGNATURE_MAGIC,
                     elf() + b'BobIDsign' + trailer[:5] + b'xxx' + trailer[8:] + SIGNATURE_MAGIC):
            with self.subTest(data=data[-40:]), self.assertRaises(ValueError):
                parse_module(data)


class ProviderTests(unittest.TestCase):
    def test_abs_exports_and_rejections(self):
        module = parse_module(elf(exports=(('provided', 0xdeadbeef, 0xfff1),)))
        self.assertEqual(module['exports'], {'provided': 0xdeadbeef})
        for exports in ((('x', 1, 1),), (('x', 0x100000000, 0xfff1),),
                        (('x', 1, 0xfff1), ('x', 2, 0xfff1))):
            with self.subTest(exports=exports), self.assertRaises(ValueError):
                parse_module(elf(exports=exports))

    def test_provider_resolution_duplicates_and_conflicts(self):
        consumer = parse_module(elf(version() + version('provided', 7)))
        provider = parse_module(elf(exports=(('provided', 7, 0xfff1),)))
        target = {'module_layout': 0x123}
        merged, graph, conflicts = merge_providers(target, [('a', provider), ('copy', provider)])
        self.assertFalse(conflicts)
        self.assertEqual(graph['provided'], ['a', 'copy'])
        self.assertTrue(compare_module(consumer, merged, '5.15.123-air')['passed'])
        self.assertFalse(compare_module(consumer, target, '5.15.123-air')['passed'])
        self.assertNotIn('provided', merge_providers(target, [('consumer', consumer)])[0])
        self.assertTrue(merge_providers({'provided': 8}, [('a', provider)])[2])
        bad = parse_module(elf(exports=(('provided', 8, 0xfff1),)))
        self.assertTrue(merge_providers(target, [('a', provider), ('bad', bad)])[2])
        self.assertFalse(compare_module(consumer, {'module_layout': 0x123, 'provided': 8},
                                        '5.15.123-air')['passed'])

    def test_cli_provider_merge_override_and_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flags = 'SMP preempt mod_unload modversions aarch64'
            info = ('vermagic=old ' + flags + '\0').encode()
            (root / 'provider.ko').write_bytes(elf(modinfo=info, exports=(('provided', 7, 0xfff1),)))
            (root / 'consumer.ko').write_bytes(elf(version() + version('provided', 7), modinfo=info))
            symvers = root / 'Module.symvers'
            symvers.write_text('0x123 module_layout vmlinux EXPORT_SYMBOL\n')
            output = root / 'report.json'
            args = ['--modules', str(root), '--symvers', str(symvers),
                    '--kernelrelease', 'new', '--report', str(output)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 1)
                self.assertEqual(main(args + ['--allow-modversions-release-mismatch']), 1)
                options = ['--allow-modversions-release-mismatch', '--vermagic-flags', flags]
                self.assertEqual(main(args + options), 0)
                report = json.loads(output.read_text())
                self.assertEqual(report['modules'][0]['dependencies']['provided'], [str(root / 'provider.ko')])
                (root / 'copy.ko').write_bytes((root / 'provider.ko').read_bytes())
                self.assertEqual(main(args + options), 0)
                (root / 'copy.ko').write_bytes(elf(modinfo=info, exports=(('provided', 8, 0xfff1),)))
                self.assertEqual(main(args + options), 1)
                self.assertTrue(json.loads(output.read_text())['provider_conflicts'])

    def test_controlled_release_override(self):
        flags = 'SMP preempt mod_unload modversions aarch64'
        module = parse_module(elf(modinfo=('vermagic=old ' + flags + '\0').encode()))
        target = {'module_layout': 0x123}
        self.assertFalse(compare_module(module, target, 'new', flags)['passed'])
        self.assertTrue(compare_module(module, target, 'new', flags, True)['passed'])
        for expected, symbols in ((None, target), ('SMP modversions aarch64', target),
                                  (flags, {}), (flags, {'module_layout': 0x124})):
            self.assertFalse(compare_module(module, symbols, 'new', expected, True)['passed'])
        no_layout = parse_module(elf(version('other', 7),
                                    modinfo=('vermagic=old ' + flags + '\0').encode()))
        result = compare_module(no_layout, {'other': 7}, 'new', flags, True)
        self.assertFalse(result['passed'])
        self.assertTrue(result['module_layout_missing'])
        self.assertFalse(compare_module(no_layout, {'other': 7}, 'old', flags)['passed'])
        self.assertFalse(compare_module(module, target, 'new', flags, True,
                                        {'module_layout': 0x124})['passed'])
        no_modversions = parse_module(elf())
        self.assertFalse(compare_module(no_modversions, target, 'new',
                                        'SMP mod_unload aarch64', True)['passed'])
        self.assertFalse(compare_module(module, target, 'old', 'wrong flags')['passed'])


class CompatibilityTests(unittest.TestCase):
    def test_missing_changed_and_layout_flag(self):
        module = parse_module(elf(version() + version('schedule', 7)))
        report = compare_module(module, {'module_layout': 0x124}, '5.15.123-air')
        self.assertFalse(report['passed'])
        self.assertEqual(report['missing_imports'], ['schedule'])
        self.assertEqual(report['changed_imports'][0]['symbol'], 'module_layout')
        self.assertTrue(report['module_layout_changed'])
        self.assertTrue(compare_module(module, {}, '5.15.123-air')['module_layout_missing'])
        self.assertTrue(compare_module(module, module['imports'], '5.15.123-air')['passed'])

    def test_release_token_not_loose_prefix(self):
        module = parse_module(elf())
        for release in ('5.15.123', '5.15.123-air-extra', 'other'):
            self.assertFalse(compare_module(module, module['imports'], release)['passed'])

    def test_symvers_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'Module.symvers'
            path.write_text('0x123\tmodule_layout\tvmlinux\tEXPORT_SYMBOL\t\n')
            self.assertEqual(read_symvers(path), {'module_layout': 0x123})
            for text in ('', 'bad', '0xgg symbol kernel EXPORT_SYMBOL',
                         '0x10000000000000000 symbol kernel EXPORT_SYMBOL',
                         '0x1 symbol kernel EXPORT_SYMBOL\n0x2 symbol kernel EXPORT_SYMBOL'):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    read_symvers(path)

    def test_cli_recursive_and_failure_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            modules = root / 'modules'
            (modules / 'nested').mkdir(parents=True)
            symvers = root / 'Module.symvers'
            symvers.write_text('0x123 module_layout vmlinux EXPORT_SYMBOL\n')
            output = root / 'reports' / 'abi.json'
            args = ['--modules', str(modules), '--symvers', str(symvers),
                    '--kernelrelease', '5.15.123-air', '--report', str(output)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 1)  # An empty scan never passes.
                (modules / 'nested' / 'good.ko').write_bytes(elf())
                self.assertEqual(main(args), 0)
                self.assertTrue(json.loads(output.read_text())['passed'])
                (modules / 'bad.ko').write_bytes(b'bad')
                self.assertEqual(main(args), 1)
            report = json.loads(output.read_text())
            self.assertFalse(report['passed'])
            self.assertEqual(len(report['modules']), 2)
            self.assertIn('error', report['modules'][0])


if __name__ == '__main__':
    unittest.main()
