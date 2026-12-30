#!/usr/bin/env python3
"""Download verified source and prepare KMI/config. Does not compile anything."""
import argparse
import hashlib
import json
import re
import shutil
import tarfile
import urllib.request
from pathlib import Path

from check_config import parse_config
from check_source import kmi_files


def prepare(root, variant):
    lock = json.loads(Path('device/air/source-lock.json').read_text())
    stock = Path('device/air/stock.config').read_bytes()
    if hashlib.sha256(stock).hexdigest() != lock['stock_config_sha256']:
        raise ValueError('Stock configuration no longer matches device capture')
    root.mkdir(parents=True, exist_ok=True)
    archive = root / 'common.tar.gz'
    if not archive.exists():
        urllib.request.urlretrieve(lock['kernel']['archive_url'], archive)
    digest = hashlib.file_digest(archive.open('rb'), 'sha256').hexdigest()
    if digest != lock['kernel']['archive_sha256']:
        raise ValueError('Kernel source archive checksum mismatch')
    source = root / 'common'
    if not source.exists():
        with tarfile.open(archive) as stream:
            stream.extractall(root, filter='data')
        (root / ('kernel_common-' + lock['kernel']['commit'])).rename(source)
    out = root / 'out'
    out.mkdir(exist_ok=True)
    records, missing = kmi_files(source)
    if missing:
        raise ValueError('Missing KMI symbol lists: ' + ', '.join(missing))
    symbols = set()
    for record in records:
        for line in (source / record['file']).read_text().splitlines():
            symbol = line.split('#', 1)[0].strip()
            if symbol and not symbol.startswith('['):
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', symbol):
                    raise ValueError('Unexpected KMI list format: ' + symbol)
                symbols.add(symbol)
    if not symbols:
        raise ValueError('Empty KMI symbol whitelist')
    whitelist = out / 'abi_symbollist.raw'
    whitelist.write_text('\n'.join(sorted(symbols)) + '\n')
    # Retain release identity for existing vendor modules, not build authenticity.
    # The build user and provenance explicitly identify this as a rebuild.
    (source / '.scmversion').write_text(lock['kernel']['scmversion'])
    config = stock.decode()
    values = parse_config(config)
    old = 'CONFIG_UNUSED_KSYMS_WHITELIST=' + values['CONFIG_UNUSED_KSYMS_WHITELIST']
    new = 'CONFIG_UNUSED_KSYMS_WHITELIST=' + json.dumps(str(whitelist.resolve()))
    if config.count(old) != 1:
        raise ValueError('Unexpected stock whitelist config count')
    config = config.replace(old, new)
    if variant == 'kernelsu':
        ksu = root / 'KernelSU/kernel'
        if not (ksu / 'Kconfig').exists() or not (ksu / 'Kbuild').exists():
            raise ValueError('Pinned KernelSU checkout not present')
        link = source / 'drivers/kernelsu'
        link.symlink_to('../../KernelSU/kernel')
        with (source / 'drivers/Makefile').open('a') as stream:
            stream.write('\nobj-$(CONFIG_KSU) += kernelsu/\n')
        with (source / 'drivers/Kconfig').open('a') as stream:
            stream.write('\nsource "drivers/kernelsu/Kconfig"\n')
        config += '\nCONFIG_KSU=y\n'
    (out / '.config').write_text(config)
    dist = Path('dist') / variant
    dist.mkdir(parents=True, exist_ok=True)
    shutil.copy2('device/air/stock.config', dist / 'stock.config')
    shutil.copy2('device/air/source-lock.json', dist / 'source-lock.json')
    shutil.copy2(whitelist, dist / whitelist.name)
    (dist / 'kmi-lists.json').write_text(json.dumps({'files': records, 'symbols': len(symbols),
        'whitelist_sha256': hashlib.sha256(whitelist.read_bytes()).hexdigest()}, indent=2) + '\n')
    return source, out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--variant', choices=('stock', 'kernelsu'), required=True)
    args = parser.parse_args()
    source, out = prepare(args.root.resolve(), args.variant)
    print(json.dumps({'source': str(source), 'out': str(out)}))


if __name__ == '__main__':
    main()
