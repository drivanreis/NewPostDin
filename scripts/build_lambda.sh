#!/usr/bin/env bash
set -Eeuo pipefail

usage() {
  printf 'Usage: %s newpostdin-lambda-<name>\n' "${0##*/}" >&2
}

if [[ $# -ne 1 ]]; then
  usage
  exit 2
fi

build_name=$1
if [[ ! $build_name =~ ^newpostdin-lambda-[A-Za-z0-9._-]+$ ]]; then
  printf 'Invalid build name: %s\n' "$build_name" >&2
  usage
  exit 2
fi

for command_name in uv python3; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    printf 'Required command not found: %s\n' "$command_name" >&2
    exit 127
  fi
done

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
project_root=$(cd -- "$script_dir/.." && pwd -P)
requirements_file="$project_root/requirements-lambda.txt"
build_parent="$project_root/.aws-build"
build_root="$build_parent/$build_name"
package_root="$build_root/package"
zip_path="$build_root/newpostdin-lambda.zip"

for required_path in "$requirements_file" "$project_root/src/lambda_handler.py" "$project_root/config/editorial_voz.md" "$project_root/.gitignore"; do
  if [[ ! -f $required_path ]]; then
    printf 'Required project file not found: %s\n' "$required_path" >&2
    exit 1
  fi
done

if [[ -L $build_parent ]]; then
  printf 'Refusing to use symlinked build directory: %s\n' "$build_parent" >&2
  exit 1
fi
mkdir -p -- "$build_parent"
if [[ -e $build_root || -L $build_root ]]; then
  printf 'Build folder already exists: %s. Choose a new build name or remove only this generated folder before rebuilding.\n' "$build_root" >&2
  exit 1
fi
mkdir -- "$build_root"
mkdir -- "$package_root"

UV_CACHE_DIR="$build_root/uv-cache" uv pip install \
  --target "$package_root" \
  --python-version 3.12 \
  --python-platform x86_64-manylinux2014 \
  --only-binary=:all: \
  -r "$requirements_file"

cp -a -- "$project_root/src" "$project_root/config" "$project_root/.gitignore" "$package_root/"
find "$package_root" -type d -name '__pycache__' -prune -exec rm -rf -- {} +
find "$package_root" -type f -name '*.pyc' -delete

python3 - "$package_root" "$zip_path" <<'PY'
from pathlib import Path
import hashlib
import sys
import zipfile

package_root = Path(sys.argv[1]).resolve()
zip_path = Path(sys.argv[2])
forbidden_roots = {".git", "tests"}

with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
    for path in sorted(package_root.rglob("*")):
        if path.is_symlink():
            raise SystemExit(f"Refusing to package symlink: {path}")
        if not path.is_file():
            continue
        relative_path = path.relative_to(package_root)
        if relative_path.parts[0] in forbidden_roots:
            raise SystemExit(f"Refusing to package excluded path: {relative_path}")
        if path.name == ".env" or path.name.startswith(".env."):
            raise SystemExit(f"Refusing to package environment file: {relative_path}")
        if path.suffix == ".pyc" or "__pycache__" in relative_path.parts:
            continue
        archive.write(path, relative_path.as_posix())

with zipfile.ZipFile(zip_path) as archive:
    entries = set(archive.namelist())
    required_entries = {"src/lambda_handler.py", "config/editorial_voz.md"}
    missing = required_entries - entries
    if missing:
        raise SystemExit(f"Required archive entries missing: {', '.join(sorted(missing))}")

digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
print(f"Package ZIP: {zip_path}")
print(f"Size (bytes): {zip_path.stat().st_size}")
print(f"SHA-256: {digest}")
print("Handler: src/lambda_handler.py")
print("Editorial config: config/editorial_voz.md")
PY
