#!/bin/sh
# Build libgpiod v2 into a local prefix, for CI and for dev machines whose
# distribution only has v1 (Ubuntu 24.04 ships 1.6). Raspberry Pi OS has v2:
# there, use  sudo apt install libgpiod-dev  instead.
#
#     tools/build-libgpiod.sh /tmp/gpiod
#     PKG_CONFIG_PATH=/tmp/gpiod/lib/pkgconfig cmake -S . -B build
#
# The C sources come from the gpiod package on PyPI, which bundles them.
set -eu
PREFIX=$(mkdir -p "${1:?usage: build-libgpiod.sh PREFIX}" && cd "$1" && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
python3 -m pip download "gpiod>=2.1,<2.3" --no-binary :all: --no-deps -q -d "$WORK"
tar -xzf "$WORK"/gpiod-*.tar.gz -C "$WORK"
SRC=$(echo "$WORK"/gpiod-*/)
VERSION=$(cat "$SRC/libgpiod-version.txt")
mkdir -p "$PREFIX/lib/pkgconfig" "$PREFIX/include" "$WORK/obj"
for f in "$SRC"/lib/*.c; do
    cc -O2 -fPIC -D_GNU_SOURCE -DGPIOD_VERSION_STR="\"$VERSION\"" -I"$SRC/include" -I"$SRC/lib" \
       -c "$f" -o "$WORK/obj/$(basename "$f" .c).o"
done
ar rcs "$PREFIX/lib/libgpiod.a" "$WORK"/obj/*.o
cp "$SRC/include/gpiod.h" "$PREFIX/include/"
cat > "$PREFIX/lib/pkgconfig/libgpiod.pc" <<PC
prefix=$PREFIX
libdir=\${prefix}/lib
includedir=\${prefix}/include
Name: libgpiod
Description: libgpiod $VERSION (built by tools/build-libgpiod.sh)
Version: $VERSION
Libs: -L\${libdir} -lgpiod
Cflags: -I\${includedir}
PC
echo "libgpiod $VERSION in $PREFIX"
