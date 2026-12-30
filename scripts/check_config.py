#!/usr/bin/env python3
"""Strict effective-config comparison. Never invokes make or a compiler."""
import argparse
import hashlib
import json
import re
from pathlib import Path

ASSIGN = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$")
DISABLED = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")
WHITELIST = "CONFIG_UNUSED_KSYMS_WHITELIST"


def parse_config(text):
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        match = ASSIGN.fullmatch(line)
        off = DISABLED.fullmatch(line)
        if match:
            key, value = match.groups()
        elif off:
            key, value = off.group(1), "n"
        else:
            if line.startswith("CONFIG_"):
                raise ValueError(f"Malformed configuration on line {number}")
            continue
        if key in values:
            raise ValueError(f"Duplicate configuration {key} on line {number}")
        values[key] = value
    if not values:
        raise ValueError("Empty kernel configuration")
    return values


def check_configs(stock, actual, variant, validate_paths=True):
    if variant not in ("stock", "kernelsu"):
        raise ValueError(f"Unknown variant: {variant}")
    allowed, rejected = [], []
    for key in sorted(stock.keys() | actual.keys()):
        before, after = stock.get(key, "n"), actual.get(key, "n")
        if before == after:
            continue
        change = {"symbol": key, "stock": before, "actual": after}
        if key == "CONFIG_KSU" and variant == "kernelsu" and before == "n" and after == "y":
            change["reason"] = "Requested built-in KernelSU, no optional extensions"
            allowed.append(change)
        elif key == WHITELIST and before.startswith('"') and after.startswith('"'):
            path = Path(after[1:-1])
            valid = path.is_absolute() and path.name == "abi_symbollist.raw"
            if validate_paths:
                valid = valid and path.is_file() and path.stat().st_size > 0
            if valid:
                change["reason"] = "Relocation of generated KMI whitelist, not a feature change"
                allowed.append(change)
            else:
                change["reason"] = "KMI whitelist must be a nonempty absolute abi_symbollist.raw file"
                rejected.append(change)
        else:
            change["reason"] = "Unrequested configuration change"
            rejected.append(change)
    expected = "y" if variant == "kernelsu" else "n"
    if actual.get("CONFIG_KSU", "n") != expected:
        rejected.append({"symbol": "CONFIG_KSU", "actual": actual.get("CONFIG_KSU", "n"),
                         "expected": expected, "reason": "Wrong KernelSU build mode"})
    # New disabled KSU options are semantically the same as absent. Enabling any
    # manager/debug/policy toggle is deliberately NOT an allowed exception.
    return {"passed": not rejected, "variant": variant,
            "stock_symbols": len(stock), "actual_symbols": len(actual),
            "allowed_changes": allowed, "rejected_changes": rejected,
            "comparison": "All symbols, absence and explicit n equivalent",
            "limits": ["Configuration equality does not prove ABI, link or boot compatibility",
                       "KMI whitelist content is checked separately against pinned source"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock", required=True, type=Path)
    parser.add_argument("--actual", required=True, type=Path)
    parser.add_argument("--variant", required=True, choices=("stock", "kernelsu"))
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    try:
        stock_bytes, actual_bytes = args.stock.read_bytes(), args.actual.read_bytes()
        report = check_configs(parse_config(stock_bytes.decode()),
                               parse_config(actual_bytes.decode()), args.variant)
        report["stock_sha256"] = hashlib.sha256(stock_bytes).hexdigest()
        report["actual_sha256"] = hashlib.sha256(actual_bytes).hexdigest()
    except (OSError, UnicodeError, ValueError) as error:
        report = {"passed": False, "error": str(error), "variant": args.variant}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
