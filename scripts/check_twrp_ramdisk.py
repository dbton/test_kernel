#!/usr/bin/env python3
"""Offline vendor_boot v4 TWRP content acceptance. Never extracts or executes files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import stat
import struct
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zlib

MAX_IMAGE = 64 * 1024 * 1024
MAX_OUTPUT = 256 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(raw):
    require(b'\0' not in raw, 'invalid archive path')
    try:
        name = raw.decode('utf-8')
    except UnicodeError:
        raise ValueError('invalid archive path encoding') from None
    require(not name.startswith('/') and '\\' not in name and
            all(ord(c) >= 32 and ord(c) != 127 for c in name), 'unsafe archive path')
    while name.startswith('./'):
        name = name[2:]
    require(name and all(p not in ('', '.', '..') for p in name.split('/')),
            'unsafe archive path')
    return name


def decompress(data, limit=MAX_OUTPUT):
    if data.startswith((b'070701', b'070702')):
        require(len(data) <= limit, 'decompressed output limit exceeded')
        return data
    if data.startswith(b'\x1f\x8b'):
        output = bytearray()
        remaining = data
        while remaining:
            decoder = zlib.decompressobj(31)
            try:
                chunk = decoder.decompress(remaining, limit - len(output) + 1)
            except zlib.error:
                raise ValueError('invalid gzip stream') from None
            output.extend(chunk)
            require(len(output) <= limit, 'decompressed output limit exceeded')
            require(decoder.eof, 'truncated gzip stream or output limit exceeded')
            remaining = decoder.unused_data
            require(not remaining or remaining.startswith(b'\x1f\x8b'), 'gzip trailing data')
        return bytes(output)
    require(data.startswith((b'\x04\x22\x4d\x18', b'\x02\x21\x4c\x18')),
            'unsupported ramdisk compression')
    # Only compressed bytes enter a temporary file. No archive paths touch disk.
    with tempfile.TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        try:
            process = subprocess.Popen(['lz4', '-d', '-c'], stdin=source,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            raise ValueError('system lz4 unavailable') from None
        output = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                deadline = time.monotonic() + 30
                while True:
                    require(time.monotonic() < deadline, 'lz4 decompression timeout')
                    if not selector.select(timeout=min(1, max(0, deadline - time.monotonic()))):
                        continue
                    chunk = os.read(process.stdout.fileno(), min(65536, limit - len(output) + 1))
                    if not chunk:
                        break
                    output.extend(chunk)
                    require(len(output) <= limit, 'decompressed output limit exceeded')
            require(process.wait(timeout=max(0.01, deadline - time.monotonic())) == 0,
                    'invalid lz4 stream')
        except subprocess.TimeoutExpired:
            raise ValueError('lz4 decompression timeout') from None
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
        return bytes(output)


def parse_newc(data):
    files = {}
    offset = 0
    while True:
        require(offset + 110 <= len(data), 'truncated newc header')
        header = data[offset:offset + 110]
        require(header[:6] in (b'070701', b'070702') and
                re.fullmatch(b'[0-9a-fA-F]{104}', header[6:]), 'invalid newc header')
        fields = [int(header[i:i + 8], 16) for i in range(6, 110, 8)]
        _, mode, _, _, nlink, _, size, _, _, _, _, namesize, checksum = fields
        offset += 110
        require(1 <= namesize <= 4096 and offset + namesize <= len(data), 'invalid newc name bounds')
        raw = data[offset:offset + namesize]
        require(raw[-1:] == b'\0', 'unterminated newc name')
        offset = (offset + namesize + 3) & ~3
        require(offset + size <= len(data), 'invalid newc file bounds')
        content = data[offset:offset + size]
        offset = (offset + size + 3) & ~3
        require(offset <= len(data), 'truncated newc padding')
        require((header[:6] == b'070702' and sum(content) & 0xffffffff == checksum) or
                (header[:6] == b'070701' and checksum == 0), 'invalid newc checksum')
        if raw == b'TRAILER!!!\0':
            require(size == 0 and not any(data[offset:]), 'invalid newc trailer or trailing data')
            require(bool(files), 'empty newc archive')
            return files
        # Conventional root directory entry is not a file.
        if raw in (b'.\0', b'./\0'):
            require(stat.S_ISDIR(mode) and size == 0, 'invalid archive root')
            continue
        name = safe_path(raw[:-1])
        kind = stat.S_IFMT(mode)
        require(kind in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK) and mode & ~0o177777 == 0,
                'unsupported archive mode')
        require(nlink >= 1 and (kind != stat.S_IFREG or nlink == 1), 'unsupported archive hardlink')
        require(kind != stat.S_IFDIR or size == 0, 'directory contains data')
        if kind == stat.S_IFLNK:
            target = safe_path(content)
            require(bool(target), 'unsafe symlink target')
        require(name not in files, 'duplicate archive path')
        require(len(files) < 100000, 'archive entry limit exceeded')
        files[name] = (mode, content)


def validate_tree(files):
    for name in files:
        parts = name.split('/')
        for i in range(1, len(parts)):
            parent = '/'.join(parts[:i])
            require(parent not in files or stat.S_ISDIR(files[parent][0]),
                    'archive path descends through non-directory')


def aarch64_elf(data):
    if len(data) < 64 or data[:7] != b'\x7fELF\x02\x01\x01':
        return False
    kind, machine, version = struct.unpack_from('<HHI', data, 16)
    phoff, shoff = struct.unpack_from('<QQ', data, 32)
    ehsize, phsize, phnum, shsize, shnum = struct.unpack_from('<5H', data, 52)
    if not (kind in (2, 3) and machine == 183 and version == 1 and ehsize == 64 and
            phnum > 0 and phsize == 56 and phoff >= 64 and phoff + phnum * phsize <= len(data)):
        return False
    if shnum and (shsize != 64 or shoff < 64 or shoff + shnum * shsize > len(data)):
        return False
    entry = struct.unpack_from('<Q', data, 24)[0]
    executable = False
    for i in range(phnum):
        ptype, flags, start, address, _, size, memsize, alignment = struct.unpack_from('<II6Q', data, phoff + i * phsize)
        if ptype == 1 and (start + size > len(data) or size > memsize or
                          (alignment > 1 and (alignment & (alignment - 1) or
                                              start % alignment != address % alignment))):
            return False
        executable |= ptype == 1 and bool(flags & 1) and size > 0 and address <= entry < address + size
    return executable


def check_contents(files):
    validate_tree(files)
    regular = {p: c for p, (m, c) in files.items() if stat.S_ISREG(m)}
    recovery = next((p for p in ('system/bin/recovery', 'sbin/recovery')
                     if p in regular and aarch64_elf(regular[p]) and b'TWRP' in regular[p]
                     and files[p][0] & 0o111), None)
    require(recovery is not None, 'missing executable AArch64 ELF TWRP recovery')
    resources = []
    for path in ('twres/ui.xml', 'res/ui.xml'):
        if path not in regular:
            continue
        content = regular[path]
        require(len(content) <= 4 * 1024 * 1024 and b'<!DOCTYPE' not in content.upper() and
                b'<!ENTITY' not in content.upper(), 'unsafe or oversized TWRP resource XML')
        try:
            root = ET.fromstring(content)
        except ET.ParseError:
            raise ValueError('invalid TWRP resource XML') from None
        require(root.tag == 'recovery', 'invalid TWRP resource root')
        resources.append(path)
    require(bool(resources), 'missing TWRP resources')
    modules = {p for p, c in regular.items() if p.endswith('.ko') and c and
               (p.startswith('lib/modules/') or p.startswith('vendor/lib/modules/'))}
    require(len(modules) >= 197, 'fewer than 197 early modules')
    loads = [p for p in regular if p.endswith('/modules.load')]
    deps = [p for p in regular if p.endswith('/modules.dep')]
    require(loads and deps, 'missing module load or dependency lists')

    def text(path):
        try:
            return regular[path].decode('utf-8')
        except UnicodeError:
            raise ValueError('invalid module or fstab text') from None

    def module_path(base, value):
        name = safe_path(value.encode())
        candidate = base + '/' + name
        require(candidate in modules, 'module list references missing module')
        return candidate

    loaded, described, graph = set(), set(), {}
    for path in loads:
        base = path.rsplit('/', 1)[0]
        for line in text(path).splitlines():
            line = line.split('#', 1)[0].strip()
            if line:
                loaded.add(module_path(base, line))
    for path in deps:
        base = path.rsplit('/', 1)[0]
        for line in text(path).splitlines():
            if not line.strip():
                continue
            require(line.count(':') == 1, 'invalid module dependency line')
            head, tail = line.split(':')
            module = module_path(base, head.strip())
            require(module not in described, 'duplicate module dependency entry')
            described.add(module)
            graph[module] = {module_path(base, item) for item in tail.split()}
    require(loaded and modules <= described, 'incomplete module load or dependency lists')
    # Iterative topological walk also bounds work and avoids recursion on hostile lists.
    incoming = {p: len(graph[p]) for p in modules}
    dependents = {p: set() for p in modules}
    for module, dependencies in graph.items():
        for dependency in dependencies:
            dependents[dependency].add(module)
    ready = [p for p in modules if incoming[p] == 0]
    visited = 0
    while ready:
        module = ready.pop()
        visited += 1
        for dependent in dependents[module]:
            incoming[dependent] -= 1
            if incoming[dependent] == 0:
                ready.append(dependent)
    require(visited == len(modules), 'cyclic module dependencies')
    fstabs = [p for p, c in regular.items() if c and
              (p.rsplit('/', 1)[-1].startswith('fstab.') or p.rsplit('/', 1)[-1] == 'recovery.fstab')]
    require(fstabs, 'missing fstab')
    for path in fstabs:
        rows = [line.split() for line in text(path).splitlines()
                if line.strip() and not line.lstrip().startswith('#')]
        require(rows and all(len(row) >= 3 for row in rows), 'empty or malformed fstab')
    return {'recovery': recovery, 'resources': sorted(resources), 'module_count': len(modules),
            'module_load_lists': sorted(loads), 'module_dependency_lists': sorted(deps),
            'fstabs': sorted(fstabs)}


def check_image(data, limit=MAX_OUTPUT):
    require(2128 <= len(data) <= MAX_IMAGE and data[:8] == b'VNDRBOOT', 'invalid vendor_boot image')
    version, page = struct.unpack_from('<II', data, 8)
    require(version == 4 and 2128 <= page <= 65536 and page & (page - 1) == 0,
            'invalid v4 header or page size')
    ramdisk_size = struct.unpack_from('<I', data, 24)[0]
    header_size, dtb_size = struct.unpack_from('<II', data, 2096)
    table_size, count, entry_size, boot_size = struct.unpack_from('<4I', data, 2112)
    require(header_size == 2128 and 0 < count <= 4096 and entry_size == 108 and
            table_size == count * entry_size, 'invalid ramdisk table dimensions')
    align = lambda n: (n + page - 1) // page * page
    ram_start = align(header_size)
    table_start = align(align(ram_start + ramdisk_size) + dtb_size)
    require(table_start + table_size <= len(data) and
            align(table_start + table_size) + boot_size <= len(data), 'image section out of bounds')
    fragments, intervals, files = [], [], {}
    total = 0
    for i in range(count):
        start = table_start + i * entry_size
        size, offset, kind = struct.unpack_from('<III', data, start)
        require(size > 0 and offset + size <= ramdisk_size and kind in (0, 1, 2, 3),
                'invalid fragment bounds or type')
        require(b'\0' in data[start + 12:start + 44], 'unterminated fragment name')
        intervals.append((offset, offset + size))
        raw = data[ram_start + offset:ram_start + offset + size]
        decoded = decompress(raw, limit - total)
        total += len(decoded)
        # mkbootfs can emit no bytes for an empty PLATFORM ramdisk, and
        # legacy lz4 encodes that as its four-byte magic alone. This is not
        # a truncated cpio archive. Accept only this exact platform encoding,
        # never an empty recovery fragment or an arbitrary empty decoder result.
        empty_platform = kind == 1 and raw == b'\x02\x21\x4c\x18' and not decoded
        entries = {} if empty_platform else parse_newc(decoded)
        for path, value in entries.items():
            require(path not in files or files[path] == value, 'conflicting fragment paths')
            require(len(files) < 100000 or path in files, 'merged archive entry limit exceeded')
            files[path] = value
        fragments.append({'index': i, 'type': kind, 'board_id': list(struct.unpack_from('<16I', data, start + 44)),
                          'sha256': digest(raw), 'decompressed_bytes': len(decoded), 'file_count': len(entries)})
    cursor = 0
    for start, end in sorted(intervals):
        require(start == cursor, 'fragment overlap or gap')
        cursor = end
    require(cursor == ramdisk_size, 'incomplete ramdisk table')
    result = check_contents(files)
    result.update({'passed': True, 'image_sha256': digest(data), 'header_version': 4,
                   'fragments': fragments, 'files': [{'path': p, 'mode': oct(m), 'sha256': digest(c)}
                                                    for p, (m, c) in sorted(files.items())]})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(args.image.resolve() != args.report.resolve(), 'report must not overwrite image')
        with args.image.open('rb') as stream:
            report = check_image(stream.read(MAX_IMAGE + 1))
    except OSError:
        report = {'passed': False, 'error': 'image could not be read'}
    except ValueError as error:
        report = {'passed': False, 'error': str(error)}
    report.update({'boot_tested': False, 'crypto_verified': False, 'signature_verified': False,
                   'scope': 'Offline content acceptance only'})
    output = json.dumps(report, indent=2) + '\n'
    try:
        if args.image.resolve() == args.report.resolve():
            raise OSError()
        args.report.write_text(output)
    except OSError:
        print(json.dumps({'passed': False, 'error': 'report could not be written'}))
        return 1
    print(output, end='')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
