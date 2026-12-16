#!/usr/bin/env python3
"""Build an isolated NB10 IPA with pinned patched FFI, without replacing Vendor.

Run patch-idevice-relay.py and cargo build in the external pinned checkout first.
Usage: python3 scripts/build-netbird-relay-ipa.py /absolute/path/to/idevice
"""
from pathlib import Path
import hashlib
import shutil
import subprocess
import sys

repo = Path(__file__).resolve().parent.parent
source = Path(sys.argv[1]).resolve()
revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
if revision != "49e95846aede47a819177fcd51fcfbf92f1087a1":
    raise SystemExit("Unexpected idevice revision")
archive = source / "target/aarch64-apple-ios/release/libidevice_ffi.a"
header = source / "ffi/idevice.h"
if "tunnel_create_rppairing_relay(" not in header.read_text():
    raise SystemExit("Patched FFI header missing")
staging = repo / "build/netbird-relay-ffi"
staging.mkdir(parents=True, exist_ok=True)
for item in (archive, header):
    shutil.copy2(item, staging / item.name)
shutil.copy2(repo / "Vendor/idevice/module.modulemap", staging / "module.modulemap")
derived = repo / "build/netbird-relay-nb10"
command = [
    "xcodebuild", "-project", "Locus.xcodeproj", "-scheme", "Locus",
    "-configuration", "Release", "-destination", "generic/platform=iOS",
    "-derivedDataPath", str(derived), "CODE_SIGNING_ALLOWED=NO",
    "SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) LOCUS_NETBIRD_RELAY",
    f"LIBRARY_SEARCH_PATHS={staging}", f"SWIFT_INCLUDE_PATHS={staging}",
    f"HEADER_SEARCH_PATHS={staging}", "build",
]
with (repo / "build/diagnostic-nb10-build.log").open("w") as log:
    subprocess.run(command, cwd=repo, stdout=log, stderr=subprocess.STDOUT, check=True)
payload = repo / "build/netbird-relay-package/Payload"
payload.mkdir(parents=True, exist_ok=True)
app = payload / "Locus.app"
if app.exists():
    shutil.rmtree(app)
shutil.copytree(derived / "Build/Products/Release-iphoneos/Locus.app", app)
out = repo / "outputs/Locus-NetBird-Relay-NB10.ipa"
subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(payload), str(out)], check=True)
print(out)
print("Patched archive SHA-256:", hashlib.sha256(archive.read_bytes()).hexdigest())
