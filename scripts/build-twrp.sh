#!/usr/bin/env bash
set -euo pipefail
# Source builds belong exclusively to GitHub-hosted Actions, never the phone/local host.
if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_ENVIRONMENT:-} != github-hosted || ${GITHUB_REPOSITORY:-} != dbton/test_kernel ]]; then
  echo 'TWRP compilation is allowed only on this repository GitHub-hosted Actions runner.' >&2
  exit 64
fi
root=$(cd "$(dirname "$0")/.." && pwd)
export LC_ALL=C.UTF-8
export LANG=C.UTF-8
export TZ=UTC
export BUILD_USERNAME=builder
export BUILD_HOSTNAME=github-actions
export ALLOW_MISSING_DEPENDENCIES=true
mkdir -p "$root/dist/twrp" "$root/.build/twrp" "$root/.build/bin"
dist="$root/dist/twrp"
exec > >(tee "$dist/build.log") 2>&1
lock="$root/device/air/twrp-lock.json"
manifest_url=$(jq -r .manifest.url "$lock")
manifest_rev=$(jq -r .manifest.revision "$lock")
tree_url=$(jq -r .device_tree.url "$lock")
tree_rev=$(jq -r .device_tree.revision "$lock")
expected_dtb=$(jq -r .dtb_sha256 "$lock")
cp "$lock" "$dist/source-lock.json"
curl --fail --location --retry 5 --output "$root/.build/bin/repo" \
  https://raw.githubusercontent.com/GerritCodeReview/git-repo/e71a8c6dd85026c8861e675ed7ff468fc611df44/repo
chmod +x "$root/.build/bin/repo"
export PATH="$root/.build/bin:$PATH"
cd "$root/.build/twrp"
# The checked-in manifest includes remove-minimal.xml, not a full Android build.
repo init --depth=1 --no-clone-bundle -u "$manifest_url" -b "$manifest_rev" \
  --repo-url=https://gerrit.googlesource.com/git-repo --repo-rev=v2.61
for attempt in 1 2 3; do
  if repo sync -c --no-tags --no-clone-bundle --optimized-fetch -j4; then break; fi
  if [[ $attempt == 3 ]]; then exit 1; fi
  echo "Retrying source sync ($attempt/3)"
done
# Resolve every branch to its actual revision for provenance and reproduction.
repo manifest -r -o "$dist/resolved-manifest.xml"
mkdir -p device/xiaomi/air
git -C device/xiaomi/air init -q
git -C device/xiaomi/air remote add origin "$tree_url"
git -C device/xiaomi/air fetch --depth=1 origin "$tree_rev"
git -C device/xiaomi/air checkout --detach FETCH_HEAD
printf '%s  %s\n' "$expected_dtb" device/xiaomi/air/prebuilt/dtb | sha256sum -c -
python3 "$root/scripts/prepare_twrp.py" --tree device/xiaomi/air
cp device/xiaomi/air/BoardConfig.mk "$dist/BoardConfig.mk"
git -C device/xiaomi/air diff > "$dist/device-tree.patch"
# Android's envsetup references unset variables, so disable nounset only around it.
set +u
source build/envsetup.sh
lunch twrp_air-eng
# Limit memory pressure on the hosted runner. No kernel or user data is rebuilt.
m vendorbootimage -j4
set -u
cp out/target/product/air/vendor_boot.img "$dist/vendor_boot.img"
python3 "$root/scripts/check_twrp.py" --image "$dist/vendor_boot.img" \
  --dtb-sha256 "$expected_dtb" --report "$dist/image-check.json"
cat > "$dist/NOTICE.txt" <<'EOF'
Unofficial TWRP for Xiaomi air, Android 13 firmware V14.0.6.0.TGQCNXM.
Target: vendor_boot, header v4, 64 MiB partition. Not recovery/boot/init_boot.
Built from public sources on GitHub Actions. No private device backups included.
Stock DTB matched. No phone boot, touch or /data decryption acceptance performed.
This source tree is WIP and has FBE decryption disabled. This is NOT Xiaomi signed.
Do not flash without independent USB/fastboot rescue access and original backups.
No flashing, slot switching, rebooting, formatting or vbmeta change is automated.
EOF
python3 - "$dist/provenance.json" <<'PY'
import json, os, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({
    'repository': os.environ['GITHUB_REPOSITORY'],
    'commit': os.environ['GITHUB_SHA'],
    'run_id': os.environ['GITHUB_RUN_ID'],
    'build_target': 'vendorbootimage',
    'source_manifest': 'resolved-manifest.xml',
    'device_tree_changes': 'device-tree.patch',
    'hardware_check': 'image-check.json',
    'runtime_verified': False,
    'decryption_supported': False,
    'officially_signed': False,
}, indent=2) + '\n')
PY
cd "$dist"
find . -maxdepth 1 -type f ! -name SHA256SUMS ! -name build.log -printf '%f\n' | sort | xargs sha256sum > SHA256SUMS
sha256sum -c SHA256SUMS
