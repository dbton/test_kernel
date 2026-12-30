#!/usr/bin/env python3
"""Static source-content inspection, NOT Kconfig dependency evaluation or build."""
import argparse
import hashlib
import json
import re
from pathlib import Path

from check_config import parse_config

CONFIG = re.compile(r'^\s*(?:menu)?config\s+([A-Za-z0-9_]+)\b')
SOURCE = re.compile(r'^\s*(source|rsource|osource|orsource)\s+"([^"]+)"')
VARIABLE = re.compile(r'\$\(([^)]+)\)|\$\{([^}]+)\}|\$([A-Za-z_][A-Za-z0-9_]*)')
EXPECTED_VERSION = "5.15.123"


def scan_kconfig(root):
    root = Path(root).resolve()
    symbols, visited, missing, unresolved = {}, set(), [], []
    variables = {"SRCARCH": "arm64", "ARCH": "arm64", "srctree": str(root),
                 "KCONFIG_EXT_PREFIX": ""}  # No external Kconfig project in stock GKI.

    def expand(match):
        name = next(part for part in match.groups() if part is not None)
        return variables.get(name, match.group(0))

    def visit(path):
        path = path.resolve()
        if path in visited:
            return
        visited.add(path)
        help_indent = None
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            stripped = line.strip()
            indent = len(line.expandtabs()) - len(line.expandtabs().lstrip())
            if help_indent is not None:
                if not stripped or indent > help_indent:
                    continue
                help_indent = None
            if stripped in ("help", "---help---"):
                help_indent = indent
                continue
            match = CONFIG.match(line)
            if match:
                key = "CONFIG_" + match.group(1)
                symbols.setdefault(key, []).append({"file": str(path.relative_to(root)), "line": number})
            match = SOURCE.match(line)
            if not match:
                continue
            kind, target = match.groups()
            target = VARIABLE.sub(expand, target)
            record = {"file": str(path.relative_to(root)), "line": number, "target": target}
            if "$" in target:
                unresolved.append(record)
                continue
            base = path.parent if kind in ("rsource", "orsource") else root
            files = sorted(base.glob(target)) if not Path(target).is_absolute() else [Path(target)]
            files = [candidate for candidate in files if candidate.is_file()]
            if not files and kind not in ("osource", "orsource"):
                missing.append(record)
            for candidate in files:
                if not candidate.resolve().is_relative_to(root):
                    unresolved.append({**record, "reason": "Reference outside pinned source"})
                    continue
                visit(candidate)

    if not (root / "Kconfig").is_file():
        return {"symbols": {}, "files": [], "missing": [{"target": "Kconfig"}], "unresolved": []}
    visit(root / "Kconfig")
    return {"symbols": symbols, "files": sorted(str(p.relative_to(root)) for p in visited),
            "missing": missing, "unresolved": unresolved}


def kmi_files(root):
    text = (root / "build.config.gki.aarch64").read_text()
    primary = re.search(r'^KMI_SYMBOL_LIST=(\S+)', text, re.M)
    extra = re.search(r'ADDITIONAL_KMI_SYMBOL_LISTS="(.*?)"', text, re.S)
    paths = ([primary.group(1)] if primary else []) + (extra.group(1).split() if extra else [])
    if not primary or not extra:
        raise ValueError("Missing official KMI symbol list declarations")
    records, missing = [], []
    for name in paths:
        path = root / name
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(name)
            continue
        data = path.read_bytes()
        records.append({"file": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return records, missing


def inspect_source(root, stock_path):
    root, stock_path = Path(root).resolve(), Path(stock_path)
    stock_bytes = stock_path.read_bytes()
    stock = parse_config(stock_bytes.decode())
    scan = scan_kconfig(root)
    undefined = sorted(set(stock) - set(scan["symbols"]))
    enabled_undefined = [key for key in undefined if stock[key] != "n"]
    makefile = (root / "Makefile").read_text()
    parts = [re.search(r'^' + key + r'\s*=\s*(\d+)', makefile, re.M).group(1)
             for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL")]
    version = ".".join(parts)
    constants = (root / "build.config.constants").read_text()
    common = (root / "build.config.common").read_text()
    build_values = {"BRANCH": "android13-5.15", "CLANG_VERSION": "r450784e", "KMI_GENERATION": "8"}
    invalid = [key for key, expected in build_values.items()
               if not re.search(r'^' + key + '=' + re.escape(expected) + r'\s*$', constants + common, re.M)]
    lists, missing_lists = kmi_files(root)
    mapping = [{"symbol": key, "value": value, "definitions": scan["symbols"].get(key, [])}
               for key, value in sorted(stock.items())]
    counts = {"stock_symbols": len(stock), "enabled_y": sum(v == "y" for v in stock.values()),
              "module_m": sum(v == "m" for v in stock.values()),
              "disabled_n": sum(v == "n" for v in stock.values()),
              "other_values": sum(v not in ("y", "m", "n") for v in stock.values()),
              "reachable_kconfig_files": len(scan["files"]), "source_symbol_definitions": len(scan["symbols"]),
              "undefined_symbols": len(undefined), "kmi_symbol_lists": len(lists)}
    prerequisites = [
        {"item": "CONFIG_UNUSED_KSYMS_WHITELIST", "stock": stock.get("CONFIG_UNUSED_KSYMS_WHITELIST"),
         "classification": "Generated file at Google's original absolute build path",
         "required_action": "Regenerate from all pinned official KMI lists and relocate only this path"},
        {"item": "CONFIG_MODULE_SIG_KEY", "stock": stock.get("CONFIG_MODULE_SIG_KEY"),
         "classification": "Build-generated signing private key, NOT omitted public source",
         "required_action": "Keep module signing enabled, do not claim Google private-key or binary reproduction"},
        {"item": "clang-r450784e and pahole 1.23", "classification": "External build tools",
         "required_action": "Acquire pinned toolchain on Actions, preserve auto-generated version symbols"},
        {"item": "MediaTek vendor modules", "classification": "Not part of GKI common source",
         "required_action": "Reuse installed vendor modules, verify exported symbol CRCs against stock baseline before flash"}]
    passed = not (undefined or scan["missing"] or scan["unresolved"] or missing_lists or invalid) and version == EXPECTED_VERSION
    report = {"passed": passed, "check_kind": "static-content-only", "kernel_version": version,
              "expected_kernel_version": EXPECTED_VERSION, "build_values": build_values,
              "invalid_build_values": invalid, "stock_sha256": hashlib.sha256(stock_bytes).hexdigest(),
              "counts": counts, "undefined_symbols": undefined, "enabled_undefined_symbols": enabled_undefined,
              "missing_kconfig_files": scan["missing"], "unresolved_kconfig_sources": scan["unresolved"],
              "kmi_files": lists, "missing_kmi_files": missing_lists, "build_prerequisites": prerequisites,
              "limits": ["Does not run make, a compiler, Kconfig shell probes, or olddefconfig",
                         "Presence of definitions does not prove dependency satisfiability or unchanged olddefconfig output",
                         "Does not validate C includes, every dynamic Kbuild object, link success, KMI/ABI or device boot",
                         "No vendor module binaries or official signing private keys are bundled"],
              "kconfig_variables": {"SRCARCH": "arm64", "ARCH": "arm64", "KCONFIG_EXT_PREFIX": ""},
              "kconfig_files": scan["files"]}
    return report, mapping


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--stock", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        report, mapping = inspect_source(args.source, args.stock)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        mapping_path = args.report.with_name(args.report.stem + "-symbols.json")
        mapping_path.write_text(json.dumps(mapping, indent=2) + "\n")
        report["symbol_mapping_file"] = mapping_path.name
        report["symbol_mapping_sha256"] = hashlib.sha256(mapping_path.read_bytes()).hexdigest()
    except (OSError, ValueError, AttributeError) as error:
        report = {"passed": False, "check_kind": "static-content-only", "error": str(error)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    summary = {key: value for key, value in report.items() if key not in ("kconfig_files", "kmi_files")}
    print(json.dumps(summary, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
