#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reproducible standalone APK builder for packages/YuROMUpdater (com.yurom.updater).

Implements the 8-step pure-Java host Android SDK build chain:
  1. aapt2 compile
  2. aapt2 link (--min-sdk-version 31 --target-sdk-version 36)
  3. javac --release 8
  4. d8 (--min-api 31)
  5. Append classes.dex with ZIP_STORED
  6. zipalign -f -p 4
  7. apksigner sign --v4-signing-enabled false (security/aosp_testkey.pk8/.x509.pem)
  8. apksigner verify --verbose + zipalign -c -p 4
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "packages/YuROMUpdater"
DEFAULT_SDK = ROOT / "out/host-tools/android-sdk-36"
DEFAULT_ANDROID_JAR = DEFAULT_SDK / "platform/android-36-ext19/android.jar"
DEFAULT_BUILD_TOOLS = DEFAULT_SDK / "build-tools/android-16"
DEFAULT_KEY = ROOT / "security/aosp_testkey.pk8"
DEFAULT_CERT = ROOT / "security/aosp_testkey.x509.pem"
DEFAULT_WIN_EXPORT = Path("/mnt/d/WSL/S10Port-Ubuntu24.04/releases/r37/YuROM_Updater_v1.0.0.apk")
DEFAULT_STAGE_COPY = Path("/var/tmp/yurom-updater-build/YuROMUpdater.apk")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_sha256_sidecar(apk_path: Path, digest: str) -> Path:
    sidecar = Path(str(apk_path) + ".sha256")
    sidecar.write_text(f"{digest}  {apk_path.name}\n", encoding="utf-8", newline="\n")
    return sidecar


def run_step(step_name: str, cmd: list) -> str:
    str_cmd = [str(c) for c in cmd]
    res = subprocess.run(str_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"[{step_name}] failed (rc={res.returncode}):\n{res.stdout}")
    return res.stdout


def build_apk(
    output_apk: Path,
    version_code: int = 10000,
    version_name: str = "1.0.0",
    android_jar: Path = DEFAULT_ANDROID_JAR,
    build_tools: Path = DEFAULT_BUILD_TOOLS,
    key_pk8: Path = DEFAULT_KEY,
    cert_pem: Path = DEFAULT_CERT,
    export_copies: list = None,
) -> dict:
    aapt2 = build_tools / "aapt2"
    d8_jar = build_tools / "lib/d8.jar"
    zipalign = build_tools / "zipalign"
    apksigner_jar = build_tools / "lib/apksigner.jar"

    for required in (APP_DIR / "AndroidManifest.xml", APP_DIR / "res", android_jar, aapt2, d8_jar, zipalign, apksigner_jar, key_pk8, cert_pem):
        if not required.exists():
            raise FileNotFoundError(f"Required build input missing: {required}")

    output_apk = output_apk.resolve()
    output_apk.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="yurom-updater-build-") as td:
        tmp = Path(td)
        res_zip = tmp / "res.zip"
        gen_dir = tmp / "gen"
        classes_dir = tmp / "classes"
        dex_dir = tmp / "dex"
        unsigned_apk = tmp / "unsigned.apk"
        aligned_apk = tmp / "aligned.apk"
        for d in (gen_dir, classes_dir, dex_dir):
            d.mkdir(parents=True, exist_ok=True)

        # Step 1: aapt2 compile
        run_step("1/8 aapt2 compile", [aapt2, "compile", "--dir", APP_DIR / "res", "-o", res_zip])

        # Step 2: aapt2 link
        run_step("2/8 aapt2 link", [
            aapt2, "link",
            "-I", android_jar,
            "--manifest", APP_DIR / "AndroidManifest.xml",
            "--java", gen_dir,
            "--min-sdk-version", "31",
            "--target-sdk-version", "36",
            "--version-code", str(version_code),
            "--version-name", version_name,
            "-o", unsigned_apk,
            res_zip,
        ])

        # Step 3: javac --release 8
        gen_java = sorted(gen_dir.rglob("*.java"))
        src_java = sorted((APP_DIR / "src").rglob("*.java"))
        if not gen_java or not src_java:
            raise RuntimeError("Missing generated R.java or Java source files")
        run_step("3/8 javac", [
            "javac", "--release", "8", "-encoding", "UTF-8",
            "-classpath", str(android_jar),
            "-d", str(classes_dir),
            *gen_java, *src_java,
        ])

        # Step 4: d8
        class_files = sorted(classes_dir.rglob("*.class"))
        run_step("4/8 d8", [
            "java", "-cp", str(d8_jar), "com.android.tools.r8.D8",
            "--min-api", "31",
            "--lib", str(android_jar),
            "--output", str(dex_dir),
            *class_files,
        ])
        classes_dex = dex_dir / "classes.dex"
        if not classes_dex.is_file():
            raise RuntimeError("d8 did not emit classes.dex")

        # Step 5: Append classes.dex as ZIP_STORED with deterministic timestamp
        dex_bytes = classes_dex.read_bytes()
        with zipfile.ZipFile(unsigned_apk, "a") as zf:
            zi = zipfile.ZipInfo("classes.dex", date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, dex_bytes)

        # Step 6: zipalign -f -p 4
        run_step("6/8 zipalign", [zipalign, "-f", "-p", "4", unsigned_apk, aligned_apk])

        # Step 7: apksigner sign --v4-signing-enabled false
        run_step("7/8 apksigner sign", [
            "java", "-jar", str(apksigner_jar), "sign",
            "--v4-signing-enabled", "false",
            "--key", str(key_pk8),
            "--cert", str(cert_pem),
            "--out", str(output_apk),
            str(aligned_apk),
        ])

        # Step 8: apksigner verify --verbose + zipalign -c -p 4
        verify_out = run_step("8a/8 apksigner verify", [
            "java", "-jar", str(apksigner_jar), "verify", "--verbose", str(output_apk),
        ])
        run_step("8b/8 zipalign check", [zipalign, "-c", "-p", "4", str(output_apk)])

    digest = sha256_file(output_apk)
    sidecar = write_sha256_sidecar(output_apk, digest)

    copied = []
    for dest in (export_copies or []):
        dest_path = Path(dest)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.resolve() != output_apk:
            shutil.copy2(output_apk, dest_path)
        write_sha256_sidecar(dest_path, digest)
        copied.append(str(dest_path))

    return {
        "apk": str(output_apk),
        "sha256": digest,
        "bytes": output_apk.stat().st_size,
        "sidecar": str(sidecar),
        "copies": copied,
        "verify_output": verify_out.strip(),
    }


def main():
    parser = argparse.ArgumentParser(description="Build standalone YuROMUpdater APK.")
    parser.add_argument(
        "--output", type=Path,
        default=ROOT / "out/yurom-updater/YuROM_Updater_v1.0.0.apk",
        help="Primary output APK path",
    )
    parser.add_argument("--version-code", type=int, default=10000)
    parser.add_argument("--version-name", default="1.0.0")
    parser.add_argument("--android-jar", type=Path, default=DEFAULT_ANDROID_JAR)
    parser.add_argument("--build-tools", type=Path, default=DEFAULT_BUILD_TOOLS)
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY)
    parser.add_argument("--cert", type=Path, default=DEFAULT_CERT)
    parser.add_argument("--export", action="append", default=[], help="Additional destination APK path(s)")
    parser.add_argument("--no-default-exports", action="store_true", help="Do not copy to default Windows workspace or /var/tmp staging paths")
    args = parser.parse_args()

    copies = list(args.export)
    if not args.no_default_exports:
        if DEFAULT_WIN_EXPORT.parent.exists():
            copies.append(str(DEFAULT_WIN_EXPORT))
        copies.append(str(DEFAULT_STAGE_COPY))

    result = build_apk(
        output_apk=args.output,
        version_code=args.version_code,
        version_name=args.version_name,
        android_jar=args.android_jar,
        build_tools=args.build_tools,
        key_pk8=args.key,
        cert_pem=args.cert,
        export_copies=copies,
    )
    print(f"Built:   {result['apk']} ({result['bytes']} bytes)")
    print(f"SHA-256: {result['sha256']}")
    print(f"Sidecar: {result['sidecar']}")
    for c in result["copies"]:
        print(f"Copied:  {c} (+ .sha256)")
    print("Verify:  PASSED (apksigner verify + zipalign -c -p 4)")


if __name__ == "__main__":
    main()
