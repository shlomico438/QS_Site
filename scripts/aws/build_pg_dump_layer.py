#!/usr/bin/env python3
"""Build a Lambda layer that contains Amazon Linux 2023 pg_dump.

The zip layout is:
  bin/pg_dump
  lib/*.so*

Requires Docker. The image is Amazon Linux 2023, matching Lambda Python 3.12.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_ZIP = HERE / "pg_dump_layer.zip"
IMAGE = "amazonlinux:2023"
# Newest client dumps current and older servers. Supabase is on 15/17.
PG_PACKAGE = os.environ.get("PG_DUMP_PACKAGE") or "postgresql17"


def log(msg: str) -> None:
    print(msg, flush=True)


def _docker() -> str:
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker is required to build the pg_dump Lambda layer")
    return docker


def build_layer(zip_path: Path) -> Path:
    docker = _docker()
    work = HERE / "_pg_dump_layer_build"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    mount = str(work)
    # Docker Desktop on Windows accepts the absolute path.
    script = f"""
set -euo pipefail
dnf install -y {PG_PACKAGE} zip findutils
mkdir -p /out/bin /out/lib
cp -a /usr/bin/pg_dump /out/bin/pg_dump
chmod 755 /out/bin/pg_dump
# Bundle libpq and any non-glibc libs pg_dump needs that Lambda may not ship.
ldd /usr/bin/pg_dump | awk '/=> \\// {{print $3}}' | while read -r lib; do
  base=$(basename "$lib")
  case "$base" in
    libc.so.*|libm.so.*|libdl.so.*|libpthread.so.*|librt.so.*|ld-linux*.so.*) continue ;;
  esac
  cp -aL "$lib" "/out/lib/$base"
done
# libpq itself pulls ssl/crypto/ldap on some builds.
if [ -e /usr/lib64/libpq.so.5 ]; then
  ldd /usr/lib64/libpq.so.5 | awk '/=> \\// {{print $3}}' | while read -r lib; do
    base=$(basename "$lib")
    case "$base" in
      libc.so.*|libm.so.*|libdl.so.*|libpthread.so.*|librt.so.*|ld-linux*.so.*) continue ;;
    esac
    cp -aL "$lib" "/out/lib/$base"
  done
fi
/out/bin/pg_dump --version
"""
    log(f"build pg_dump layer with {IMAGE} package={PG_PACKAGE}")
    subprocess.run(
        [
            docker,
            "run",
            "--rm",
            "-v",
            f"{mount}:/out",
            IMAGE,
            "bash",
            "-lc",
            script,
        ],
        check=True,
    )
    dump_bin = work / "bin" / "pg_dump"
    if not dump_bin.is_file():
        raise SystemExit("pg_dump was not copied into the layer build directory")
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(work.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(work).as_posix())
    shutil.rmtree(work)
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    log(f"wrote {zip_path} ({size_mb:.1f} MB)")
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_ZIP))
    args = parser.parse_args()
    build_layer(Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
