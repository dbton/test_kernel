#!/usr/bin/env python3
"""Validate built artifacts and exported symbol CRCs. Not a complete ABI test."""
import argparse
import gzip
import hashlib
import json
import os
import struct
import subprocess
from pathlib import Path


def read_symvers(path):
    symbols = {}
    for line in path.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 4:
            symbols[fields[1]] = {"crc": fields[0], "module": fields[2], "export": fields[3],
                                  "namespace": fields[4] if len(fields) > 4 else ""}
    if not symbols:
        raise ValueError('Empty Module.symvers')
    return symbols


def compare_symbols(stock, actual):
    missing = sorted(stock.keys() - actual.keys())
    changed = [{"symbol": key, "stock": stock[key], "actual": actual[key]}
               for key in sorted(stock.keys() & actual.keys()) if stock[key] != actual[key]]
    return {"passed": not (missing or changed), "stock_count": len(stock), "actual_count": len(actual),
            "missing_stock_exports": missing, "changed_stock_exports": changed,
            "added_exports": sorted(actual.keys() - stock.keys()),
            "limits": "CRC comparison between two rebuilds is not full ABI or running-device vendor-module validation"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist', type=Path, required=True)
    parser.add_argument('--variant', choices=('stock', 'kernelsu'), required=True)
    parser.add_argument('--baseline', default='')
    args = parser.parse_args()
    lock = json.loads((args.dist / 'source-lock.json').read_text())
    image = (args.dist / 'Image').read_bytes()
    if len(image) < 64 or image[56:60] != b'ARM\x64':
        raise ValueError('Missing arm64 Linux Image magic')
    # image_size is the effective in-memory size, which can include BSS and
    # exceed the raw file length. It is NOT required to equal stat(Image).
    effective_size = struct.unpack_from('<Q', image, 16)[0]
    if effective_size < 64 or effective_size > 1024 * 1024 * 1024:
        raise ValueError('Invalid arm64 Image effective size')
    if gzip.decompress((args.dist / 'Image.gz').read_bytes()) != image:
        raise ValueError('Image.gz does not contain the same Image')
    decompressed = subprocess.run(['lz4', '-dc', str(args.dist / 'Image.lz4')], check=True, capture_output=True).stdout
    if decompressed != image:
        raise ValueError('Image.lz4 does not contain the same Image')
    actual = read_symvers(args.dist / 'Module.symvers')
    if args.variant == 'kernelsu':
        if not args.baseline:
            raise ValueError('KernelSU acceptance requires successful stock baseline artifact')
        baseline = Path(args.baseline)
        if json.loads((baseline / 'source-lock.json').read_text()) != lock:
            raise ValueError('Baseline does not use the same pinned sources and toolchain')
        if (baseline / 'abi_symbollist.raw').read_bytes() != (args.dist / 'abi_symbollist.raw').read_bytes():
            raise ValueError('KMI whitelist content differs from stock baseline')
        abi = compare_symbols(read_symvers(baseline / 'Module.symvers'), actual)
        (args.dist / 'symbol-crc-report.json').write_text(json.dumps(abi, indent=2) + '\n')
        if not abi['passed']:
            raise ValueError('Existing exported symbol CRCs changed or vanished. Do not flash.')
    provenance = {"variant": args.variant, "kernel_commit": lock['kernel']['commit'],
        "kernelsu_commit": lock['kernelsu']['commit'] if args.variant == 'kernelsu' else None,
        "run_url": f'https://github.com/{os.environ.get("GITHUB_REPOSITORY", "")}/actions/runs/{os.environ.get("GITHUB_RUN_ID", "")}',
        "workflow_commit": os.environ.get('GITHUB_SHA'), "image_bytes": len(image),
        "effective_image_size": effective_size,
        "image_sha256": hashlib.sha256(image).hexdigest(), "rebuilt_not_official_binary": True,
        "release_identity": (args.dist / 'kernelrelease.txt').read_text().strip(),
        "release_identity_reason": "Keep vendor module vermagic, NOT a claim of official binary authenticity",
        "official_private_key_available": False, "boot_tested": False,
        "limits": ["Not a boot.img or a flashable ZIP", "CRC baseline is a rebuild, not extracted official Module.symvers",
                   "Do not replace vendor modules or system_dlkm modules with newly signed ones without further checks",
                   "Device boot, vendor module compatibility and KernelSU operation need separate acceptance"]}
    (args.dist / 'provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
    print(json.dumps(provenance, indent=2))


if __name__ == '__main__':
    main()
