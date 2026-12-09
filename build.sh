#!/bin/bash
# Builds dist/ApkRun-<version>.run: one executable file holding the whole app.
# The version comes from VERSION in apkrun.py. Same sources give the same file.
set -euo pipefail
cd "$(dirname "$0")"

VERSION=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' apkrun.py)
[[ -n "$VERSION" ]] || { echo "build.sh: no VERSION in apkrun.py" >&2; exit 1; }
FILES=(apkrun.py apkrun-helper hwc-planes.s LICENSE icons/hicolor/scalable/apps/dev.apkrun.ApkRun.svg)

python3 -c 'import ast, sys; ast.parse(open("apkrun.py").read())'
bash -n apkrun-helper

OUT=dist/ApkRun-$VERSION.run
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# Reproducible tarball: fixed order, owner and mtime (newest source file).
STAMP=$(stat -c %Y "${FILES[@]}" | sort -n | tail -1)
chmod 755 apkrun.py apkrun-helper
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$STAMP" -cf - "${FILES[@]}" \
    | gzip -9n > "$WORK/payload.tgz"
SHA=$(sha256sum "$WORK/payload.tgz" | cut -d' ' -f1)

mkdir -p dist
sed -e "s/@VERSION@/$VERSION/g" -e "s/@PAYLOAD_SHA256@/$SHA/" packaging/stub.sh > "$OUT.tmp"
base64 -w 76 "$WORK/payload.tgz" >> "$OUT.tmp"
chmod 755 "$OUT.tmp"
mv -f "$OUT.tmp" "$OUT"
(cd dist && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")

echo "Built $OUT ($(du -h "$OUT" | cut -f1)), payload ${SHA:0:12}"
