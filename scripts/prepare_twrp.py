#!/usr/bin/env python3
"""Small explicit overlay for the pinned air WIP tree, no device extraction."""
import argparse
import hashlib
from pathlib import Path

DTB_SHA256 = 'b1b8a19120e2bac731c6338f944efa7f31bc5c3f60b8fb50fdb80e92062f5ea2'


def prepare(tree):
    tree = Path(tree)
    if hashlib.sha256((tree / 'prebuilt/dtb').read_bytes()).hexdigest() != DTB_SHA256:
        raise ValueError('Device tree DTB does not match the target stock hardware')
    board_path = tree / 'BoardConfig.mk'
    board = board_path.read_text()
    required = [
        'TARGET_BOARD_PLATFORM := mt6835',
        'BOARD_BOOT_HEADER_VERSION := 4',
        'BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := 67108864',
        'BOARD_SUPER_PARTITION_SIZE := 7516192768',
        'BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true',
        'BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true',
    ]
    for value in required:
        if value not in board:
            raise ValueError('Pinned device tree layout changed: ' + value)
    # Do not fabricate future security patch levels or upstream maintainer identity.
    for old, new in [
        ('PLATFORM_SECURITY_PATCH := 2099-12-31', 'PLATFORM_SECURITY_PATCH := 2024-04-01'),
        ('VENDOR_SECURITY_PATCH := 2099-12-31', 'VENDOR_SECURITY_PATCH := 2024-04-01'),
        ('TW_DEVICE_VERSION := by_dream-7x', 'TW_DEVICE_VERSION := air-unofficial'),
    ]:
        if board.count(old) != 1:
            raise ValueError('Expected pinned configuration not found: ' + old)
        board = board.replace(old, new)
    # The recovery-only Android 12.1 builder cannot declare OEM mi_ext or
    # Android 13 system_dlkm as super image build targets. No super image is built.
    # Keep the phone layout in twrp-lock.json and its recovery fstab unchanged.
    partition_list = 'BOARD_MAIN_PARTITION_LIST := odm odm_dlkm product system system_ext vendor  vendor_dlkm mi_ext system_dlkm'
    if board.count(partition_list) != 1:
        raise ValueError('Expected pinned super partition configuration not found')
    board = board.replace(partition_list, 'BOARD_MAIN_PARTITION_LIST := odm odm_dlkm product system system_ext vendor vendor_dlkm')
    # Vendor modules from the public tree are used with the existing stock kernel.
    # Recovery lives in vendor_boot, not a non-existent recovery partition.
    board += '\n# Target-specific cloud build overlay\n'
    board += 'TARGET_RECOVERY_FSTAB := $(DEVICE_PATH)/recovery/root/system/etc/recovery.fstab\n'
    board += 'TW_LOAD_VENDOR_BOOT_MODULES := true\n'
    device_path = tree / 'device.mk'
    device = device_path.read_text()
    shipping = 'PRODUCT_SHIPPING_API_LEVEL := 33'
    if device.count(shipping) != 1:
        raise ValueError('Expected pinned shipping API configuration not found')
    # This standalone recovery uses the Android 12.1 framework/SDK 32.
    # The phone still shipped with Android 13/API 33, as recorded in the lock.
    device = device.replace(shipping, '# Recovery framework build compatibility only, phone shipping API is 33\nPRODUCT_SHIPPING_API_LEVEL := 32')
    # Correct slot metadata and remove a stale persist path absent on this model.
    flags_path = tree / 'recovery/root/system/etc/twrp.flags'
    flags = flags_path.read_text()
    lines = []
    for line in flags.splitlines():
        fields = line.split()
        if fields and fields[0] in ('/dtbo', '/vbmeta') and 'slotselect' not in line:
            line += ';slotselect'
        if fields and fields[0] == '/persist_image':
            continue
        lines.append(line)
    lines.append('/init_boot emmc /dev/block/by-name/init_boot flags=display="init_boot";slotselect;backup=1;flashimg=1')
    board_path.write_text(board)
    device_path.write_text(device)
    flags_path.write_text('\n'.join(lines) + '\n')
    return {'dtb_matches_stock': True, 'build_target': 'vendorbootimage',
            'crypto_enabled': False, 'runtime_verified': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', required=True)
    args = parser.parse_args()
    result = prepare(args.tree)
    print(result)


if __name__ == '__main__':
    main()
