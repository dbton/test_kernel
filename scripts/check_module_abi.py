#!/usr/bin/env python3
"""Offline, read-only vendor module ABI guard (not a signature trust verifier)."""
import argparse
import json
import struct
from pathlib import Path

SIGNATURE_MAGIC = b'~Module signature appended~\n'


def bounded(data, offset, size, label):
    if offset < 0 or size < 0 or offset > len(data) or size > len(data) - offset:
        raise ValueError(f'truncated/out-of-bounds {label}')
    return data[offset:offset + size]


def cstring(data, offset, label):
    if offset >= len(data):
        raise ValueError(f'invalid {label} offset')
    end = data.find(b'\0', offset)
    if end < 0:
        raise ValueError(f'unterminated {label}')
    try:
        return data[offset:end].decode('ascii')
    except UnicodeDecodeError as exc:
        raise ValueError(f'non-ASCII {label}') from exc


def signature_state(data):
    state = {'present': False, 'trust_verified': False}
    if not data.endswith(SIGNATURE_MAGIC):
        return data, state
    trailer_end = len(data) - len(SIGNATURE_MAGIC)
    trailer = bounded(data, trailer_end - 12, 12, 'signature trailer')
    algo, hash_id, id_type, signer_len, key_id_len = trailer[:5]
    if trailer[5:8] != b'\0\0\0':
        raise ValueError('nonzero signature trailer padding')
    sig_len = struct.unpack('>I', trailer[8:])[0]
    if not sig_len:
        raise ValueError('empty appended signature')
    start = trailer_end - 12 - signer_len - key_id_len - sig_len
    bounded(data, start, signer_len + key_id_len + sig_len, 'signature payload')
    state.update(present=True, algorithm=algo, hash_id=hash_id, id_type=id_type,
                 signer_length=signer_len, key_id_length=key_id_len,
                 signature_length=sig_len,
                 signer_hex=data[start:start + signer_len].hex())
    return data[:start], state


def parse_module(data):
    data, signature = signature_state(data)
    header = bounded(data, 0, 64, 'ELF header')
    if header[:7] != b'\x7fELF\x02\x01\x01':
        raise ValueError('expected ELF64 little-endian version 1')
    fields = struct.unpack('<16sHHIQQQIHHHHHH', header)
    _, elf_type, machine, version, _, _, shoff, _, ehsize, _, _, shentsize, shnum, shstrndx = fields
    if elf_type != 1 or machine != 183 or version != 1 or ehsize != 64:
        raise ValueError('expected relocatable AArch64 ELF with valid header')
    if shentsize != 64 or not shnum or not 0 < shstrndx < shnum:
        raise ValueError('invalid/unsupported ELF section table')
    table = bounded(data, shoff, shnum * 64, 'section table')
    sections = [struct.unpack_from('<IIQQQQIIQQ', table, i * 64) for i in range(shnum)]
    strings_header = sections[shstrndx]
    if strings_header[1] != 3:
        raise ValueError('section name table is not STRTAB')
    strings = bounded(data, strings_header[4], strings_header[5], 'section names')
    selected = {}
    exports = {}
    for section in sections:
        name = cstring(strings, section[0], 'section name')
        if section[1] != 8:  # NOBITS has no file payload.
            payload = bounded(data, section[4], section[5], f'section {name}')
        else:
            payload = None
        if name in ('__versions', '.modinfo'):
            if name in selected or section[1] != 1:
                raise ValueError(f'duplicate or non-PROGBITS {name}')
            selected[name] = payload
    for section in sections:
        if section[1] != 2:  # SHT_SYMTAB, Elf64_Sym entries.
            continue
        if section[9] != 24 or section[5] % 24 or not 0 < section[6] < shnum:
            raise ValueError('malformed symbol table')
        strings_section = sections[section[6]]
        if strings_section[1] != 3:
            raise ValueError('symbol table link is not STRTAB')
        symbol_strings = bounded(data, strings_section[4], strings_section[5], 'symbol strings')
        payload = bounded(data, section[4], section[5], 'symbol table')
        for offset in range(0, len(payload), 24):
            name_offset, info, _, index, value, _ = struct.unpack_from('<IBBHQQ', payload, offset)
            name = cstring(symbol_strings, name_offset, 'symbol name')
            if not name.startswith('__crc_'):
                continue
            if index != 0xfff1 or info >> 4 not in (1, 2):
                raise ValueError(f'unsupported non-ABS/global exported CRC {name}')
            name = name[6:]
            if not name or value > 0xffffffff:
                raise ValueError('invalid exported CRC symbol')
            if name in exports and exports[name] != value:
                raise ValueError(f'conflicting exported CRC {name}')
            exports[name] = value
    if '__versions' not in selected or '.modinfo' not in selected:
        raise ValueError('missing __versions or .modinfo, ABI cannot be verified')
    versions = selected['__versions']
    if not versions or len(versions) % 64:
        raise ValueError('empty or malformed __versions entries')
    imports = {}
    for offset in range(0, len(versions), 64):
        crc = struct.unpack_from('<Q', versions, offset)[0]
        raw = versions[offset + 8:offset + 64]
        name = cstring(raw, 0, 'version symbol')
        if not name or any(char.isspace() for char in name):
            raise ValueError('empty or invalid version symbol')
        if name in imports:
            raise ValueError(f'duplicate version symbol {name}')
        imports[name] = crc
    modinfo = selected['.modinfo']
    if not modinfo or not modinfo.endswith(b'\0'):
        raise ValueError('empty or unterminated .modinfo')
    metadata = {}
    for entry in modinfo.split(b'\0'):
        if not entry:
            continue
        try:
            text = entry.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError('invalid .modinfo encoding') from exc
        if '=' not in text or not text.split('=', 1)[0]:
            raise ValueError('malformed .modinfo entry')
        key, value = text.split('=', 1)
        metadata.setdefault(key, []).append(value)
    vermagic = metadata.get('vermagic', [])
    if len(vermagic) != 1 or not vermagic[0].strip():
        raise ValueError('missing, duplicate or empty vermagic')
    return {'exports': exports, 'imports': imports, 'vermagic': vermagic[0], 'signature': signature,
            'metadata': metadata}


def read_symvers(path):
    symbols = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) not in (4, 5) or not fields[0].startswith('0x'):
            raise ValueError(f'invalid Module.symvers line {number}')
        try:
            crc = int(fields[0], 16)
        except ValueError as exc:
            raise ValueError(f'invalid CRC on line {number}') from exc
        if not 0 <= crc <= 0xffffffffffffffff or (fields[1] in symbols and symbols[fields[1]] != crc):
            raise ValueError(f'invalid CRC or duplicate symbol on line {number}')
        symbols[fields[1]] = crc
    if not symbols:
        raise ValueError('empty Module.symvers')
    return symbols


def merge_providers(symbols, modules):
    """Merge only export truth, never an importer's expected CRC."""
    merged = dict(symbols)
    providers = {name: ['Module.symvers'] for name in symbols}
    conflicts = []
    for path, module in modules:
        for name, crc in sorted(module['exports'].items()):
            if name in merged and merged[name] != crc:
                conflicts.append({'symbol': name, 'provider': str(path),
                                  'expected_crc': f'0x{merged[name]:08x}',
                                  'provider_crc': f'0x{crc:08x}'})
            else:
                merged[name] = crc
            providers.setdefault(name, []).append(str(path))
    return merged, providers, conflicts


def compare_module(module, symbols, kernelrelease, vermagic_flags=None,
                   allow_modversions_release_mismatch=False, target_symbols=None):
    missing = sorted(name for name in module['imports'] if name not in symbols)
    changed = [{'symbol': name, 'module_crc': f'0x{crc:016x}',
                'kernel_crc': f'0x{symbols[name]:016x}'}
               for name, crc in sorted(module['imports'].items())
               if name in symbols and crc != symbols[name]]
    tokens = module['vermagic'].split()
    release_matches = tokens[0] == kernelrelease
    flags_matches = vermagic_flags is None or tokens[1:] == vermagic_flags.split()
    target = symbols if target_symbols is None else target_symbols
    layout_missing = 'module_layout' not in module['imports'] or 'module_layout' not in target
    layout_changed = (not layout_missing and
                      module['imports']['module_layout'] != target['module_layout'])
    release_ignored = (not release_matches and allow_modversions_release_mismatch
                       and vermagic_flags is not None and flags_matches
                       and 'modversions' in tokens[1:] and bool(module['imports'])
                       and not layout_missing and not layout_changed)
    vermagic_matches = flags_matches and (release_matches or release_ignored)
    return {'passed': not missing and not changed and not layout_missing
                      and not layout_changed and vermagic_matches,
            'missing_imports': missing, 'changed_imports': changed,
            'module_layout_changed': layout_changed, 'module_layout_missing': layout_missing,
            'vermagic_matches': vermagic_matches, 'vermagic_release_matches': release_matches,
            'vermagic_flags_matches': flags_matches, 'vermagic_release_ignored': release_ignored,
            'vermagic': module['vermagic'],
            'signature': module['signature'], 'import_count': len(module['imports']),
            'export_count': len(module.get('exports', {}))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--modules', required=True, type=Path)
    parser.add_argument('--symvers', required=True, type=Path)
    parser.add_argument('--kernelrelease', required=True, help='kernel release string, not a filename')
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--vermagic-flags', help='expected vermagic tail, e.g. SMP preempt mod_unload modversions aarch64')
    parser.add_argument('--allow-modversions-release-mismatch', action='store_true',
                        help='ignore release only with matching target module_layout CRC and explicit flags')
    args = parser.parse_args(argv)
    report = {'passed': False, 'kernelrelease': args.kernelrelease, 'modules': [],
              'limitations': ['CRC and release checks do not establish runtime compatibility.',
                              'Appended signatures are detected, never verified or trusted.',
                              'Provider presence does not prove load ordering, GPL/namespace access or runtime compatibility.']}
    try:
        if not args.kernelrelease or len(args.kernelrelease.split()) != 1:
            raise ValueError('kernelrelease must be a nonempty single token')
        if args.allow_modversions_release_mismatch and not args.vermagic_flags:
            raise ValueError('release mismatch override requires --vermagic-flags')
        if args.vermagic_flags is not None and not args.vermagic_flags.split():
            raise ValueError('vermagic flags must be nonempty')
        if not args.modules.is_dir():
            raise ValueError('modules directory does not exist')
        symbols = read_symvers(args.symvers)
        paths = sorted(args.modules.rglob('*.ko'))
        if not paths:
            raise ValueError('no .ko modules found')
        parsed = []
        for path in paths:
            result = {'path': str(path)}
            try:
                module = parse_module(path.read_bytes())
                parsed.append((path, module))
            except (ValueError, OSError) as exc:
                result.update(passed=False, error=str(exc))
            report['modules'].append(result)
        merged, providers, conflicts = merge_providers(symbols, parsed)
        report['provider_conflicts'] = conflicts
        report['providers'] = providers
        by_path = dict(parsed)
        for result in report['modules']:
            module = by_path.get(Path(result['path']))
            if module is not None:
                result.update(compare_module(module, merged, args.kernelrelease,
                                             args.vermagic_flags,
                                             args.allow_modversions_release_mismatch, symbols))
                result['dependencies'] = {name: providers[name] for name in module['imports']
                                          if name in providers}
        report['passed'] = not conflicts and all(item['passed'] for item in report['modules'])
    except (ValueError, OSError) as exc:
        report['error'] = str(exc)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'report': str(args.report)}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
