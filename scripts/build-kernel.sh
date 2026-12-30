#!/usr/bin/env bash
set -euo pipefail

# Fail BEFORE any download, configure, tool build, or kernel compilation.
if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_ENVIRONMENT:-} != github-hosted ||
      ${RUNNER_OS:-} != Linux || ${GITHUB_REPOSITORY:-} != dbton/test_kernel ]]; then
  echo 'Refusing: kernel builds are allowed only on GitHub-hosted Actions for dbton/test_kernel.' >&2
  exit 64
fi
variant=${1:-}
if [[ $variant != stock && $variant != kernelsu ]]; then
  echo 'Usage: build-kernel.sh stock|kernelsu' >&2
  exit 64
fi
cd "${GITHUB_WORKSPACE:?}"
lock=device/air/source-lock.json
root="${RUNNER_TEMP:?}/air-kernel"
dist="$GITHUB_WORKSPACE/dist/$variant"
mkdir -p "$root" "$dist"
exec > >(tee "$dist/runner-build.log") 2>&1

checkout_pin() {
  local directory=$1 repository=$2 revision=$3 sparse=${4:-}
  git init "$directory"
  git -C "$directory" remote add origin "$repository"
  if [[ -n $sparse ]]; then
    git -C "$directory" sparse-checkout init --cone
    git -C "$directory" sparse-checkout set "$sparse"
    git -C "$directory" -c http.version=HTTP/1.1 fetch --filter=blob:none --depth=1 origin "$revision"
  else
    git -C "$directory" -c http.version=HTTP/1.1 fetch --depth=1 origin "$revision"
  fi
  git -C "$directory" checkout --detach FETCH_HEAD
  [[ $(git -C "$directory" rev-parse HEAD) == "$revision" ]]
}

echo '::group::Pinned original compiler and pahole'
clang_dir=$(jq -r .clang.directory "$lock")
checkout_pin "$root/clang" "$(jq -r .clang.repository "$lock")" "$(jq -r .clang.commit "$lock")" "$clang_dir"
[[ $(git -C "$root/clang" rev-parse "HEAD:$clang_dir") == "$(jq -r .clang.tree "$lock")" ]]
export PATH="$root/clang/$clang_dir/bin:$PATH"
clang --version | tee "$dist/clang-version.txt"
grep -F 'Android (8508608, based on r450784e) clang version 14.0.7' "$dist/clang-version.txt"
checkout_pin "$root/pahole-src" "$(jq -r .pahole.repository "$lock")" "$(jq -r .pahole.commit "$lock")"
checkout_pin "$root/pahole-src/lib/bpf" "$(jq -r .pahole.libbpf_repository "$lock")" "$(jq -r .pahole.libbpf_commit "$lock")"
cmake -S "$root/pahole-src" -B "$root/pahole-build" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$root/pahole" -D__LIB=lib -DLIBBPF_EMBEDDED=ON -DGIT_SUBMODULE=OFF
cmake --build "$root/pahole-build" --parallel 2
cmake --install "$root/pahole-build"
export PATH="$root/pahole/bin:$PATH"
export LD_LIBRARY_PATH="$root/pahole/lib:${LD_LIBRARY_PATH:-}"
[[ $(pahole --version) == v1.23 ]]
pahole --version > "$dist/pahole-version.txt"
echo '::endgroup::'

if [[ $variant == kernelsu ]]; then
  checkout_pin "$root/KernelSU" "$(jq -r .kernelsu.repository "$lock")" "$(jq -r .kernelsu.commit "$lock")"
  # Official Kbuild computes manager version from complete reachable history.
  git -C "$root/KernelSU" fetch --unshallow origin
  [[ $(git -C "$root/KernelSU" rev-parse HEAD) == "$(jq -r .kernelsu.commit "$lock")" ]]
  git -C "$root/KernelSU" rev-list --count HEAD > "$dist/kernelsu-git-count.txt"
fi
python3 scripts/prepare_source.py --root "$root" --variant "$variant"
source_dir="$root/common"
out="$root/out"

# Check the complete pristine source content before integrating KSU for this
# variant. KSU adds an external symlink, so use the retained checked-in report
# and exact source checksum plus a fresh source scan in the stock prerequisite.
if [[ $variant == stock ]]; then
  python3 scripts/check_source.py --source "$source_dir" --stock device/air/stock.config \
    --report "$dist/source-check.json"
fi
export ARCH=arm64 LLVM=1 LLVM_IAS=1 CROSS_COMPILE=aarch64-linux-gnu-
export BRANCH=android13-5.15 KMI_GENERATION=8
export BUILD_NUMBER=10974680 KBUILD_BUILD_USER=dbton KBUILD_BUILD_HOST=github-actions
export KBUILD_BUILD_VERSION=1 KBUILD_BUILD_TIMESTAMP='Thu Oct 19 09:32:08 UTC 2023'
export KCFLAGS=-D__ANDROID_COMMON_KERNEL__
make_args=(-C "$source_dir" O="$out" ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  CROSS_COMPILE=aarch64-linux-gnu- PAHOLE="$root/pahole/bin/pahole")

echo '::group::Normalize official configuration and reject every unrequested change'
make "${make_args[@]}" olddefconfig
cp "$out/.config" "$dist/normalized.config"
python3 scripts/check_config.py --stock device/air/stock.config --actual "$out/.config" \
  --variant "$variant" --report "$dist/config-report.json"
release=$(make -s "${make_args[@]}" kernelrelease | tail -n 1)
[[ $release == "$(jq -r .kernel.stock_release "$lock")" ]]
printf '%s\n' "$release" > "$dist/kernelrelease.txt"
echo '::endgroup::'

echo '::group::Build Image, compressed Images and modules, without disabling stock CFI/LTO/trim'
jobs=$(nproc)
# Full LTO link is kept intact. Extra swap helps instead of lowering features.
if ! swapon --show | grep -q air-kernel; then
  sudo fallocate -l 12G "$root/air-kernel.swap"
  sudo chmod 600 "$root/air-kernel.swap"
  sudo mkswap "$root/air-kernel.swap"
  sudo swapon "$root/air-kernel.swap"
fi
make "${make_args[@]}" -j"$jobs" Image Image.gz Image.lz4 modules 2>&1 | tee "$dist/build.log"
echo '::endgroup::'
cp "$out/arch/arm64/boot/"{Image,Image.gz,Image.lz4} "$dist/"
cp "$out/Module.symvers" "$out/System.map" "$out/modules.order" "$dist/"
cp "$out/.config" "$dist/built.config"
python3 scripts/check_config.py --stock device/air/stock.config --actual "$out/.config" \
  --variant "$variant" --report "$dist/built-config-report.json"
python3 scripts/check_artifacts.py --dist "$dist" --variant "$variant" --baseline "${2:-}"
(cd "$dist" && sha256sum Image Image.gz Image.lz4 built.config normalized.config Module.symvers \
  abi_symbollist.raw config-report.json built-config-report.json source-lock.json provenance.json > SHA256SUMS)
echo 'Images are build artifacts only. No boot image packing or device flashing was performed.'
