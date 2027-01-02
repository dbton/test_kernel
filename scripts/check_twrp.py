#!/usr/bin/env python3
"""Offline structural checks for the target vendor_boot v4 image, not a boot test."""
import argparse
import hashlib
import json
import re
import struct
from pathlib import Path

PARTITION_SIZE = 67108864
PAGE_SIZE = 4096
HEADER_SIZE = 2128
DTB_SHA256 = 'b1b8a19120e2bac731c6338f944efa7f31bc5c3f60b8fb50fdb80e92062f5ea2'
CMDLINE = 'bootopt=64S3,32N2,64N2'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def align(value):
    return (value + PAGE_SIZE - 1) // PAGE_SIZE * PAGE_SIZE


def check_image(data, dtb_sha256=DTB_SHA256):
    """Check bytes without accessing sources or exposing input paths/strings."""
    require(bool(re.fullmatch(r'[0-9a-fA-F]{64}', dtb_sha256)), 'invalid expected DTB SHA256')
    require(HEADER_SIZE <= len(data) <= PARTITION_SIZE, 'image size outside header/partition bounds')
    require(data[:8] == b'VNDRBOOT', 'invalid vendor boot magic')
    version, page = struct.unpack_from('<II', data, 8)
    require(version == 4 and page == PAGE_SIZE, 'expected header v4 and page size 4096')
    ramdisk_size = struct.unpack_from('<I', data, 24)[0]
    header_size, dtb_size = struct.unpack_from('<II', data, 2096)
    table_size, count, entry_size, bootconfig_size = struct.unpack_from('<4I', data, 2112)
    require(header_size == HEADER_SIZE, 'invalid v4 header size')
    require(data[28:2076].split(b'\0', 1)[0] == CMDLINE.encode(), 'unexpected hardware cmdline')
    require(ramdisk_size > 0, 'empty vendor ramdisk')
    require(dtb_size >= 40, 'empty or truncated DTB')
    require(count > 0 and entry_size == 108 and table_size == count * entry_size,
            'invalid ramdisk table dimensions')
    offset = align(header_size)
    sections = {}
    for name, size in [('ramdisk', ramdisk_size), ('dtb', dtb_size),
                       ('table', table_size), ('bootconfig', bootconfig_size)]:
        require(offset % PAGE_SIZE == 0, 'section is not page aligned')
        end = offset + size
        require(end <= len(data) and align(end) <= len(data), name + ' bounds or padding exceed image')
        sections[name] = {'offset': offset, 'size': size, 'padded_end': align(end)}
        offset = align(end)
    dtb = data[sections['dtb']['offset']:sections['dtb']['offset'] + dtb_size]
    magic, total, off_struct, off_strings, off_reserve, version_fdt, compatible, _, strings_size, struct_size = struct.unpack_from('>10I', dtb)
    require(magic == 0xd00dfeed, 'invalid DTB magic')
    require(40 <= total <= dtb_size, 'DTB total size outside section')
    require(version_fdt >= 17 and compatible <= 17, 'unsupported DTB version')
    require(off_struct >= 40 and off_struct % 4 == 0 and off_struct + struct_size <= total,
            'DTB structure bounds/alignment invalid')
    require(off_strings >= 40 and off_strings + strings_size <= total, 'DTB strings bounds invalid')
    require(off_reserve >= 40 and off_reserve % 8 == 0 and off_reserve + 16 <= total,
            'DTB reserve bounds/alignment invalid')
    digest = hashlib.sha256(dtb).hexdigest()
    require(digest == dtb_sha256.lower(), 'DTB SHA256 mismatch')
    entries = []
    intervals = []
    for index in range(count):
        start = sections['table']['offset'] + index * entry_size
        size, ramdisk_offset, kind = struct.unpack_from('<III', data, start)
        require(kind in (0, 1, 2, 3), 'invalid ramdisk type')
        require(size > 0 and ramdisk_offset + size <= ramdisk_size, 'ramdisk entry outside ramdisk')
        require(b'\0' in data[start + 12:start + 44], 'unterminated ramdisk entry name')
        intervals.append((ramdisk_offset, ramdisk_offset + size))
        entries.append({'size': size, 'offset': ramdisk_offset, 'type': kind,
                        'board_id': list(struct.unpack_from('<16I', data, start + 44))})
    cursor = 0
    for start, end in sorted(intervals):
        require(start == cursor, 'ramdisk entries overlap or leave gaps')
        cursor = end
    require(cursor == ramdisk_size, 'ramdisk entries do not cover ramdisk')
    footer = len(data) >= 64 and data[-64:-60] == b'AVBf'
    return {'passed': True, 'header_version': version, 'page_size': page,
            'partition_size': PARTITION_SIZE, 'image_bytes': len(data),
            'image_sha256': hashlib.sha256(data).hexdigest(), 'dtb_sha256': digest,
            'hardware_cmdline': CMDLINE, 'sections': sections, 'ramdisk_entries': entries,
            'avb_footer_present': footer, 'avb_signature_verified': False,
            'boot_tested': False,
            'limits': ['Offline hardware/hash/structure checks only',
                       'AVB signatures are not verified', 'Device boot is not tested']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--dtb-sha256', default=DTB_SHA256)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        # Bound allocation even for oversized inputs.
        with args.image.open('rb') as stream:
            data = stream.read(PARTITION_SIZE + 1)
        report = check_image(data, args.dtb_sha256)
    except OSError:
        report = {'passed': False, 'error': 'image could not be read',
                  'avb_signature_verified': False, 'boot_tested': False}
    except ValueError as error:
        report = {'passed': False, 'error': str(error),
                  'avb_signature_verified': False, 'boot_tested': False}
    output = json.dumps(report, indent=2) + '\n'
    try:
        args.report.write_text(output)
    except OSError:
        print(json.dumps({'passed': False, 'error': 'report could not be written'}))
        return 1
    print(output, end='')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
