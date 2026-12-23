#!/usr/bin/env python3
"""Expose fuxi's versioned policy bundle under Kerfand's canonical build suffix.

Kerfand's build-sheng-source-storage.py discovers policies with
``scripts/policies/*<BUILD_ID>``.  The fuxi profile directory additionally has
a device-class suffix (for example ``-v57ap``), so it does not match that glob.
Copy only the signed per-window policy inputs into the canonical
``ipados-<version>-<build>`` directory consumed by the storage archive.

The full block hash tables remain local/userdata inputs; this script copies the
same small signed headers and verification metadata that CI already ships.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tomllib
from pathlib import Path

WINDOWS = ("OS", "SystemOS", "App")
REQUIRED = ("manifest.header.bin", "trusted-key.bin", "verification.json")


def fail(message: str) -> None:
    raise SystemExit(f"canonical policy preparation failed: {message}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", required=True, type=Path, help="device repository root")
    parser.add_argument("--profile", required=True, help="OS profile directory name")
    parser.add_argument(
        "--canonical",
        help="canonical policy directory; defaults to ipados-<version>-<build>",
    )
    args = parser.parse_args()

    device = args.device.resolve()
    profile_name = args.profile
    profile_toml = device / "os-profiles" / profile_name / "profile.toml"
    source = device / "scripts" / "policies" / profile_name

    if not profile_toml.is_file():
        fail(f"missing profile {profile_toml}")
    if not source.is_dir():
        fail(f"missing shipped policy directory {source}")

    try:
        profile = tomllib.loads(profile_toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        fail(f"cannot parse {profile_toml}: {exc}")

    ipsw = profile.get("ipsw", {})
    version = str(ipsw.get("version", "")).strip()
    build_id = str(ipsw.get("build", "")).strip()
    if not version or not build_id:
        fail(f"{profile_toml} has no [ipsw] version/build")

    canonical_name = args.canonical or f"ipados-{version}-{build_id}"
    if build_id not in canonical_name:
        fail(f"canonical directory {canonical_name!r} does not contain build {build_id}")

    destination = device / "scripts" / "policies" / canonical_name
    destination.mkdir(parents=True, exist_ok=True)

    root = profile.get("root", {})
    copied_windows: list[str] = []
    common_key_hash: str | None = None

    for window in WINDOWS:
        src_window = source / window
        if not src_window.is_dir():
            continue

        missing = [name for name in REQUIRED if not (src_window / name).is_file()]
        if missing:
            fail(f"{src_window} is missing {', '.join(missing)}")

        verification = json.loads((src_window / "verification.json").read_text(encoding="utf-8"))
        if not verification.get("real_c_signature_and_block_verification"):
            fail(f"{window}/verification.json is not fully verified")

        key = (src_window / "trusted-key.bin").read_bytes()
        if len(key) != 395:
            fail(f"{window}/trusted-key.bin has {len(key)} bytes, expected 395")
        key_hash = hashlib.sha256(key).hexdigest()
        recorded_key_hash = verification.get("trusted_key_sha256", "").lower()
        if recorded_key_hash != key_hash:
            fail(f"{window}/trusted-key.bin hash does not match verification.json")
        if common_key_hash is None:
            common_key_hash = key_hash
        elif common_key_hash != key_hash:
            fail("policy windows use different trusted keys")

        digest_key = f"{window.lower()}_image_sha256"
        uuid_key = f"{window.lower()}_volume_uuid"
        expected_digest = str(root.get(digest_key, "")).lower()
        expected_uuid = str(root.get(uuid_key, "")).upper()
        actual_digest = str(verification.get("image_sha256", "")).lower()
        actual_uuid = str(verification.get("volume_uuid", "")).upper()
        if expected_digest != actual_digest:
            fail(f"{window} image digest does not match [root].{digest_key}")
        if expected_uuid != actual_uuid:
            fail(f"{window} volume UUID does not match [root].{uuid_key}")

        header = src_window / "manifest.header.bin"
        header_bytes = header.read_bytes()
        if len(header_bytes) != 544:
            fail(f"{window}/manifest.header.bin has {len(header_bytes)} bytes, expected 544")
        if header_bytes[56:88].hex() != actual_digest:
            fail(f"{window}/manifest.header.bin does not describe the pinned image digest")

        dst_window = destination / window
        dst_window.mkdir(parents=True, exist_ok=True)
        for name in REQUIRED:
            shutil.copy2(src_window / name, dst_window / name)

        # build-sheng-source-storage.py also accepts a full manifest; preserve it
        # when present. The small header is the normal CI-shipped artifact.
        full_manifest = src_window / "manifest.bin"
        if full_manifest.is_file():
            shutil.copy2(full_manifest, dst_window / "manifest.bin")

        copied_windows.append(window)

    if not copied_windows:
        fail(f"no OS/SystemOS/App policy windows found under {source}")

    # Re-run the exact suffix discovery used by Kerfand's storage builder.
    matches = list((device / "scripts" / "policies").glob(f"*{build_id}"))
    directories = [path for path in matches if path.is_dir()]
    if destination not in directories or len(directories) != 1:
        names = ", ".join(str(path.name) for path in directories)
        fail(f"canonical discovery is ambiguous: [{names}]")

    selected = [
        name
        for name in ("OS", "SystemOS")
        if (destination / name).is_dir()
    ]
    if not selected or not (destination / selected[0] / "trusted-key.bin").is_file():
        fail(f"{destination} has no selectable policy window")

    print(
        f"canonical policies: {source.name} -> {destination.name} "
        f"({', '.join(copied_windows)}; key {common_key_hash[:12]})"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # Keep CI error output short and actionable.
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
