"""Temporary device-tree overlay checks and fail-closed cloud guard tests."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_twrp', ROOT / 'scripts/prepare_twrp.py')
prepare_twrp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare_twrp)

BOARD = '''TARGET_BOARD_PLATFORM := mt6835
BOARD_BOOT_HEADER_VERSION := 4
BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := 67108864
BOARD_SUPER_PARTITION_SIZE := 7516192768
BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true
BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true
PLATFORM_SECURITY_PATCH := 2099-12-31
VENDOR_SECURITY_PATCH := 2099-12-31
TW_DEVICE_VERSION := by_dream-7x
BOARD_MAIN_PARTITION_LIST := odm odm_dlkm product system system_ext vendor  vendor_dlkm mi_ext system_dlkm
'''
FLAGS = '''/dtbo emmc /dev/block/by-name/dtbo flags=backup=1
/vbmeta emmc /dev/block/by-name/vbmeta flags=backup=1
/persist_image emmc /dev/block/by-name/persist flags=backup=1
/data ext4 /dev/block/by-name/userdata flags=backup=1
'''


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.tree = Path(self.temporary.name)
        (self.tree / 'prebuilt').mkdir()
        self.dtb = b'synthetic hardware DTB for overlay tests'
        (self.tree / 'prebuilt/dtb').write_bytes(self.dtb)
        self.board = self.tree / 'BoardConfig.mk'
        self.board.write_text(BOARD)
        self.device = self.tree / 'device.mk'
        self.device.write_text('PRODUCT_SHIPPING_API_LEVEL := 33\n')
        self.flags = self.tree / 'recovery/root/system/etc/twrp.flags'
        self.flags.parent.mkdir(parents=True)
        self.flags.write_text(FLAGS)
        patcher = mock.patch.object(prepare_twrp, 'DTB_SHA256', hashlib.sha256(self.dtb).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_successful_overlay(self):
        result = prepare_twrp.prepare(self.tree)
        self.assertEqual(result, {'dtb_matches_stock': True, 'build_target': 'vendorbootimage',
                                  'crypto_enabled': False, 'runtime_verified': False})
        board = self.board.read_text()
        self.assertIn('TARGET_RECOVERY_FSTAB := $(DEVICE_PATH)/recovery/root/system/etc/recovery.fstab', board)
        self.assertIn('TW_LOAD_VENDOR_BOOT_MODULES := true', board)
        self.assertIn('BOARD_BOOT_HEADER_VERSION := 4', board)
        self.assertIn('BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := 67108864', board)
        self.assertEqual((self.tree / 'prebuilt/dtb').read_bytes(), self.dtb)

    def test_compatible_recovery_super_build_targets(self):
        prepare_twrp.prepare(self.tree)
        self.assertIn('BOARD_MAIN_PARTITION_LIST := odm odm_dlkm product system system_ext vendor vendor_dlkm', self.board.read_text())
        self.assertNotIn('vendor_dlkm mi_ext system_dlkm', self.board.read_text())

    def test_unexpected_super_list_rejected(self):
        changed = BOARD.replace('vendor  vendor_dlkm mi_ext system_dlkm', 'vendor invalid')
        self.board.write_text(changed)
        with self.assertRaisesRegex(ValueError, 'super partition'):
            prepare_twrp.prepare(self.tree)
        self.assertEqual(self.board.read_text(), changed)
        self.assertEqual(self.device.read_text(), 'PRODUCT_SHIPPING_API_LEVEL := 33\n')

    def test_recovery_framework_api_compatibility(self):
        prepare_twrp.prepare(self.tree)
        self.assertIn('PRODUCT_SHIPPING_API_LEVEL := 32', self.device.read_text())
        self.assertIn('phone shipping API is 33', self.device.read_text())

    def test_unexpected_shipping_api_rejected_without_writes(self):
        self.device.write_text('PRODUCT_SHIPPING_API_LEVEL := 29\n')
        with self.assertRaisesRegex(ValueError, 'shipping API'):
            prepare_twrp.prepare(self.tree)
        self.assertEqual(self.board.read_text(), BOARD)
        self.assertEqual(self.flags.read_text(), FLAGS)

    def test_future_patches_and_identity_removed(self):
        prepare_twrp.prepare(self.tree)
        board = self.board.read_text()
        self.assertNotIn('2099-12-31', board)
        self.assertNotIn('by_dream-7x', board)
        self.assertIn('PLATFORM_SECURITY_PATCH := 2024-04-01', board)
        self.assertIn('VENDOR_SECURITY_PATCH := 2024-04-01', board)
        self.assertIn('TW_DEVICE_VERSION := air-unofficial', board)

    def test_slot_flags_and_stale_persist(self):
        prepare_twrp.prepare(self.tree)
        lines = self.flags.read_text().splitlines()
        for partition in ('/dtbo', '/vbmeta', '/init_boot'):
            matching = [line for line in lines if line.split()[0] == partition]
            self.assertEqual(len(matching), 1)
            self.assertIn(';slotselect', matching[0])
        init_boot = next(line for line in lines if line.startswith('/init_boot '))
        self.assertIn('/dev/block/by-name/init_boot', init_boot)
        self.assertIn('backup=1;flashimg=1', init_boot)
        self.assertFalse(any(line.startswith('/persist_image ') for line in lines))
        self.assertIn('/data ext4 /dev/block/by-name/userdata flags=backup=1', lines)

    def test_existing_slotselect_not_duplicated(self):
        self.flags.write_text(FLAGS.replace('flags=backup=1', 'flags=backup=1;slotselect'))
        prepare_twrp.prepare(self.tree)
        for line in self.flags.read_text().splitlines():
            if line.startswith(('/dtbo ', '/vbmeta ')):
                self.assertEqual(line.count('slotselect'), 1)

    def test_each_layout_change_rejected_without_writes(self):
        required = BOARD.splitlines()[:6]
        for line in required:
            with self.subTest(line=line):
                changed = BOARD.replace(line, '# removed pinned layout')
                self.board.write_text(changed)
                with self.assertRaisesRegex(ValueError, 'layout changed'):
                    prepare_twrp.prepare(self.tree)
                self.assertEqual(self.board.read_text(), changed)
                self.assertEqual(self.flags.read_text(), FLAGS)

    def test_wrong_dtb_rejected_without_writes(self):
        (self.tree / 'prebuilt/dtb').write_bytes(b'wrong hardware')
        with self.assertRaisesRegex(ValueError, 'DTB does not match'):
            prepare_twrp.prepare(self.tree)
        self.assertEqual(self.board.read_text(), BOARD)
        self.assertEqual(self.flags.read_text(), FLAGS)

    def test_unexpected_patch_configuration_rejected(self):
        changed = BOARD.replace('PLATFORM_SECURITY_PATCH := 2099-12-31',
                                'PLATFORM_SECURITY_PATCH := 2025-01-01')
        self.board.write_text(changed)
        with self.assertRaisesRegex(ValueError, 'Expected pinned configuration'):
            prepare_twrp.prepare(self.tree)
        self.assertEqual(self.board.read_text(), changed)
        self.assertEqual(self.flags.read_text(), FLAGS)


class CloudGuardTests(unittest.TestCase):
    def test_non_cloud_environments_exit_before_side_effects(self):
        environments = [
            {},
            {'GITHUB_ACTIONS': 'false'},
            {'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'self-hosted',
             'GITHUB_REPOSITORY': 'dbton/test_kernel'},
            {'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted',
             'GITHUB_REPOSITORY': 'someone/other'},
            {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'dbton/test_kernel'},
            {'RUNNER_ENVIRONMENT': 'github-hosted', 'GITHUB_REPOSITORY': 'dbton/test_kernel'},
        ]
        for environment in environments:
            with self.subTest(environment=environment), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                scripts = root / 'scripts'
                scripts.mkdir()
                script = scripts / 'build-twrp.sh'
                script.write_bytes((ROOT / 'scripts/build-twrp.sh').read_bytes())
                # Empty PATH ensures a guard regression cannot download or compile.
                # Do not inherit BASH_ENV or CI credentials from the test runner.
                empty_path = root / 'empty-bin'
                empty_path.mkdir()
                result = subprocess.run(['/bin/bash', str(script)], cwd=root,
                                        env={'PATH': str(empty_path), **environment},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 64)
                self.assertIn('allowed only', result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertFalse((root / '.build').exists())
                self.assertFalse((root / 'dist').exists())
                self.assertEqual(set(root.iterdir()), {scripts, empty_path})


if __name__ == '__main__':
    unittest.main()
