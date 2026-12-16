#!/bin/bash
# Build the opt-in AGPLv3 dependency from an immutable upstream revision.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REV="6e117e140ca7cff4ff106bdefa18147552a0e592"
DEST="$ROOT/Vendor/EMProxy"
SOURCE="$DEST/source"
if [[ "${ACCEPT_EM_PROXY_AGPL:-}" != "1" ]]; then
  echo "em_proxy is AGPLv3, not covered by Locus's MIT license."
  echo "Review https://github.com/SideStore/em_proxy/blob/$REV/LICENSE"
  echo "For a local experiment, rerun with ACCEPT_EM_PROXY_AGPL=1."
  echo "Review combined-work/source-distribution obligations before distributing an IPA."
  exit 1
fi
mkdir -p "$DEST"
if [[ ! -d "$SOURCE/.git" ]]; then
  git clone https://github.com/SideStore/em_proxy.git "$SOURCE"
fi
if [[ -n "$(git -C "$SOURCE" status --porcelain)" ]]; then
  echo "Refusing to overwrite modified dependency source: $SOURCE" >&2
  exit 1
fi
git -C "$SOURCE" checkout --detach "$REV"
# The source checkout and license are retained for inspection and source compliance.
cp "$SOURCE/LICENSE" "$DEST/LICENSE"
printf '%s\n' "$REV" > "$DEST/REVISION"
SDK="$(xcrun --sdk iphoneos --show-sdk-path)"
(cd "$SOURCE" && BINDGEN_EXTRA_CLANG_ARGS="--sysroot=$SDK" IPHONEOS_DEPLOYMENT_TARGET=18.0 cargo build --locked --release --target aarch64-apple-ios)
mkdir -p "$DEST/include/EMProxy"
cp "$SOURCE/include/EMProxy/"* "$DEST/include/EMProxy/"
cp "$SOURCE/target/aarch64-apple-ios/release/libem_proxy.a" "$DEST/libem_proxy.a"
echo "Built device-only dependency at $DEST. No simulator support in this prototype."
