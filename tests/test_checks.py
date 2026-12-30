import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_config import check_configs, parse_config
from check_source import scan_kconfig


class ConfigTests(unittest.TestCase):
    def test_parse_all_types(self):
        self.assertEqual(parse_config('CONFIG_A=y\nCONFIG_N=23\nCONFIG_S="x y"\n# CONFIG_B is not set\n'),
                         {"CONFIG_A": "y", "CONFIG_N": "23", "CONFIG_S": '"x y"', "CONFIG_B": "n"})

    def test_duplicate_rejected(self):
        with self.assertRaises(ValueError):
            parse_config('CONFIG_A=y\n# CONFIG_A is not set\n')

    def test_empty_and_malformed_rejected(self):
        for text in ('# comments only\n', 'CONFIG_BROKEN\n'):
            with self.assertRaises(ValueError):
                parse_config(text)

    def test_stock_identity(self):
        stock = parse_config((ROOT / 'device/air/stock.config').read_text())
        self.assertTrue(check_configs(stock, stock, 'stock')['passed'])
        self.assertEqual(len(stock), 5543)

    def test_only_ksu_requested(self):
        stock = {"CONFIG_CFI_CLANG": "y"}
        actual = {**stock, "CONFIG_KSU": "y", "CONFIG_KSU_DEBUG": "n"}
        self.assertTrue(check_configs(stock, actual, 'kernelsu')['passed'])
        self.assertFalse(check_configs(stock, actual, 'stock')['passed'])

    def test_ksu_required_and_builtin(self):
        for mode in ('n', 'm'):
            self.assertFalse(check_configs({"CONFIG_A": "y"}, {"CONFIG_A": "y", "CONFIG_KSU": mode}, 'kernelsu')['passed'])

    def test_security_and_metadata_changes_rejected(self):
        for key in ('CONFIG_CFI_CLANG', 'CONFIG_LTO_CLANG_FULL', 'CONFIG_MODVERSIONS',
                    'CONFIG_MODULE_SIG_PROTECT', 'CONFIG_TRIM_UNUSED_KSYMS',
                    'CONFIG_CC_VERSION_TEXT', 'CONFIG_PAHOLE_VERSION'):
            self.assertFalse(check_configs({key: 'y'}, {key: 'n'}, 'stock')['passed'])

    def test_optional_ksu_extensions_rejected(self):
        for key in ('CONFIG_KSU_DEBUG', 'CONFIG_KSU_DISABLE_MANAGER', 'CONFIG_KSU_SUSFS'):
            result = check_configs({'CONFIG_A': 'y'}, {'CONFIG_A': 'y', 'CONFIG_KSU': 'y', key: 'y'}, 'kernelsu')
            self.assertFalse(result['passed'])

    def test_missing_enabled_and_new_enabled_rejected(self):
        self.assertFalse(check_configs({'CONFIG_A': 'y'}, {'CONFIG_B': 'y'}, 'stock')['passed'])
        self.assertTrue(check_configs({'CONFIG_A': 'n'}, {'CONFIG_B': 'n'}, 'stock')['passed'])

    def test_whitelist_relocation_must_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'abi_symbollist.raw'
            stock = {'CONFIG_UNUSED_KSYMS_WHITELIST': '"/original/abi_symbollist.raw"'}
            actual = {'CONFIG_UNUSED_KSYMS_WHITELIST': json.dumps(str(target))}
            self.assertFalse(check_configs(stock, actual, 'stock')['passed'])
            target.write_text('schedule\n')
            self.assertTrue(check_configs(stock, actual, 'stock')['passed'])
            target.write_text('')
            self.assertFalse(check_configs(stock, actual, 'stock')['passed'])

    def test_relative_whitelist_rejected(self):
        self.assertFalse(check_configs({'CONFIG_UNUSED_KSYMS_WHITELIST': '"/old/abi_symbollist.raw"'},
                                      {'CONFIG_UNUSED_KSYMS_WHITELIST': '"abi_symbollist.raw"'},
                                      'stock', validate_paths=False)['passed'])

    def test_cli_bad_config_returns_error(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / 'report.json'
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/check_config.py'), '--stock', '/nonexistent',
                                     '--actual', '/nonexistent', '--variant', 'stock', '--report', str(report)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(json.loads(report.read_text())['passed'])


class SourceTests(unittest.TestCase):
    def make_tree(self, directory, files):
        root = Path(directory)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return root

    def test_arch_expansion_and_recursive_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_tree(directory, {'Kconfig': 'source "arch/$(SRCARCH)/Kconfig"\n',
                                            'arch/arm64/Kconfig': 'config ARM64\n\tbool\nrsource "sub/Kconfig"\n',
                                            'arch/arm64/sub/Kconfig': 'menuconfig SUB\n\tbool\n'})
            result = scan_kconfig(root)
            self.assertEqual(set(result['symbols']), {'CONFIG_ARM64', 'CONFIG_SUB'})
            self.assertEqual(len(result['files']), 3)
            self.assertFalse(result['missing'])

    def test_missing_required_and_optional(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_tree(directory, {'Kconfig': 'source "missing"\nosource "optional"\n'})
            result = scan_kconfig(root)
            self.assertEqual(len(result['missing']), 1)
            self.assertEqual(result['missing'][0]['target'], 'missing')

    def test_help_text_not_definition_or_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_tree(directory, {'Kconfig': 'config REAL\n\tbool\n\thelp\n\t  config FALSE\n\t  source "absent"\nconfig NEXT\n\tbool\n'})
            result = scan_kconfig(root)
            self.assertEqual(set(result['symbols']), {'CONFIG_REAL', 'CONFIG_NEXT'})
            self.assertFalse(result['missing'])

    def test_unknown_macro_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_tree(directory, {'Kconfig': 'source "$(UNKNOWN)/Kconfig"\n'})
            self.assertEqual(len(scan_kconfig(root)['unresolved']), 1)

    def test_external_prefix_empty_and_repeated_definitions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_tree(directory, {'Kconfig': 'config SAME\n\tbool\nsource "$(KCONFIG_EXT_PREFIX)Kconfig.ext"\n',
                                            'Kconfig.ext': 'config SAME\n\tbool\n'})
            result = scan_kconfig(root)
            self.assertEqual(len(result['symbols']['CONFIG_SAME']), 2)
            self.assertFalse(result['unresolved'])

    def test_cyclic_source_terminates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_tree(directory, {'Kconfig': 'source "Kconfig.ext"\n',
                                            'Kconfig.ext': 'source "Kconfig"\n'})
            self.assertEqual(len(scan_kconfig(root)['files']), 2)

    def test_report_real_evidence_matches(self):
        report = json.loads((ROOT / 'device/air/source-check.json').read_text())
        import hashlib
        mapping = (ROOT / 'device/air' / report['symbol_mapping_file']).read_bytes()
        self.assertTrue(report['passed'])
        self.assertEqual(report['counts']['stock_symbols'], len(json.loads(mapping)))
        self.assertEqual(hashlib.sha256(mapping).hexdigest(), report['symbol_mapping_sha256'])


if __name__ == '__main__':
    unittest.main()
