#!/usr/bin/env bash
# Build ffmpeg.exe, ffprobe.exe and ffplay.exe for 64-bit Windows from the pinned sources (#10494).
# Runs on Ubuntu 24.04 with the packages named in .github/workflows/ffmpeg-build.yml.
#   build-windows.sh SOURCES_FOLDER OUTPUT_FOLDER
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
sources=$(realpath "$1")
mkdir -p "$2"
out=$(realpath "$2")
host=x86_64-w64-mingw32
# A fixed folder: FFmpeg writes its build options, with their paths, into the programs.
work=/tmp/smoothcast-ffmpeg-build
mkdir "$work"
trap 'rm -rf "$work"' EXIT
prefix=$work/prefix
jobs=$(nproc)

# The same sources must give the same bytes: no clock.
export SOURCE_DATE_EPOCH=1763596800
export TZ=UTC LC_ALL=C
export PKG_CONFIG_LIBDIR=$prefix/lib/pkgconfig PKG_CONFIG_PATH=
flags="-O2 -ffile-prefix-map=$work=/build -fno-ident"
export CC=$host-gcc-posix CXX=$host-g++-posix AR=$host-gcc-ar-posix RANLIB=$host-gcc-ranlib-posix
export NM=$host-gcc-nm-posix STRIP=$host-strip WINDRES=$host-windres
export CFLAGS=$flags CXXFLAGS=$flags LDFLAGS="-static -Wl,--no-insert-timestamp"

cat > "$work/cross.ini" <<EOF
[binaries]
c = '$CC'
cpp = '$CXX'
ar = '$AR'
strip = '$STRIP'
windres = '$WINDRES'
pkg-config = 'pkg-config'
nasm = 'nasm'
[properties]
pkg_config_libdir = '$PKG_CONFIG_LIBDIR'
[host_machine]
system = 'windows'
cpu_family = 'x86_64'
cpu = 'x86_64'
endian = 'little'
EOF

unpack() { # NAME: a fresh folder holding that source, and its licence kept beside the build
  python3 -I - "$here/sources.json" "$sources" "$work/$1" "$out/licences" "$1" <<'EOF'
import json, pathlib, shutil, sys, tarfile
listing, sources, target, licences, name = sys.argv[1:]
item = next(s for s in json.load(open(listing))["sources"] if s["name"] == name)
target = pathlib.Path(target)
with tarfile.open(pathlib.Path(sources) / item["file"]) as archive:
    archive.extractall(target, filter="data")
root, = target.iterdir()
root.rename(target / "src")
if item["license_file"]:
    pathlib.Path(licences).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(target / "src" / item["license_file"], pathlib.Path(licences) / f"{name}.txt")
EOF
  cd "$work/$1/src"
}
stage() { echo "::group::$1"; date -u +%H:%M:%S; }
meson_build() {
  meson setup build --cross-file "$work/cross.ini" --prefix "$prefix" --libdir lib \
    --buildtype release --default-library static --wrap-mode nofallback "$@"
  ninja -C build -j "$jobs" install
  echo "::endgroup::"
}
make_install() { make -j "$jobs"; make install; echo "::endgroup::"; }

stage zlib; unpack zlib
CHOST=$host ./configure --static --prefix="$prefix"
make -j "$jobs" libz.a; make install; echo "::endgroup::"

stage freetype; unpack freetype
./configure --host=$host --prefix="$prefix" --disable-shared --enable-static \
  --with-zlib=yes --with-png=no --with-bzip2=no --with-brotli=no --with-harfbuzz=no
make_install

stage fribidi; unpack fribidi
meson_build -Ddocs=false -Dbin=false -Dtests=false

stage harfbuzz; unpack harfbuzz
meson_build -Dauto_features=disabled -Dfreetype=enabled -Dtests=disabled -Ddocs=disabled -Dutilities=disabled

stage libass; unpack libass
./configure --host=$host --prefix="$prefix" --disable-shared --enable-static --disable-fontconfig --enable-directwrite
make_install

stage zimg; unpack zimg
./autogen.sh
./configure --host=$host --prefix="$prefix" --disable-shared --enable-static
make_install

stage dav1d; unpack dav1d
meson_build -Denable_tools=false -Denable_tests=false

stage x264; unpack x264
AS=nasm ./configure --host=$host --cross-prefix=$host- --prefix="$prefix" --enable-static --disable-cli \
  --extra-cflags="$flags"
make_install

stage sdl2; unpack sdl2
./configure --host=$host --prefix="$prefix" --disable-shared --enable-static
make_install

stage headers; unpack nv-codec-headers
make install PREFIX="$prefix"
unpack amf-headers
cp -R AMF "$prefix/include/"
echo "::endgroup::"

stage libvpl; unpack libvpl
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_SYSTEM_NAME=Windows \
  -DCMAKE_SYSTEM_PROCESSOR=x86_64 -DCMAKE_C_COMPILER="$CC" -DCMAKE_CXX_COMPILER="$CXX" \
  -DCMAKE_RC_COMPILER="$WINDRES" -DCMAKE_INSTALL_PREFIX="$prefix" -DCMAKE_INSTALL_LIBDIR=lib \
  -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTS=OFF -DBUILD_EXAMPLES=OFF -DINSTALL_EXAMPLES=OFF
ninja -C build -j "$jobs" install
echo "::endgroup::"

stage ffmpeg; unpack ffmpeg
configure=(--prefix=/build/ffmpeg --target-os=mingw32 --arch=x86_64 "--cross-prefix=$host-" --enable-cross-compile
  --cc="$CC" --cxx="$CXX" --ar="$AR" --ranlib="$RANLIB" --nm="$NM" --pkg-config=pkg-config --pkg-config-flags=--static
  --extra-cflags="-ffile-prefix-map=$work=/build -fno-ident -I$prefix/include"
  --extra-ldflags="-L$prefix/lib $LDFLAGS" --extra-libs=-lstdc++
  --disable-autodetect --disable-debug --disable-doc --disable-shared --enable-static --enable-gpl
  --enable-zlib --enable-libfreetype --enable-libfribidi --enable-libharfbuzz --enable-libass --enable-libzimg
  --enable-libdav1d --enable-libx264 --enable-sdl2 --enable-schannel --enable-mediafoundation
  --enable-ffnvcodec --enable-cuda --enable-cuvid --enable-nvdec --enable-nvenc --enable-amf --enable-libvpl
  --enable-d3d11va --enable-dxva2)
env -u CFLAGS -u CXXFLAGS -u LDFLAGS ./configure "${configure[@]}" || { tail -60 ffbuild/config.log; exit 1; }
make -j "$jobs" ffmpeg.exe ffprobe.exe ffplay.exe
$STRIP --strip-all ffmpeg.exe ffprobe.exe ffplay.exe
cp ffmpeg.exe ffprobe.exe ffplay.exe "$out/"
echo "::endgroup::"

# The programs may need Windows itself and nothing else.
$host-objdump -p "$out"/*.exe | sed -n 's/.*DLL Name: //p' | sort -fu > "$out/windows-dlls.txt"
cp "$here/sources.json" "$out/"
# Parts of the compiler and of mingw-w64 are linked into the programs too.
cp /usr/share/doc/gcc-mingw-w64-x86-64-posix/copyright "$out/licences/gcc-runtime.txt"
cp /usr/share/doc/mingw-w64-x86-64-dev/copyright "$out/licences/mingw-w64.txt"
{
  echo "Built from the files in sources.json by packaging/ffmpeg-build/build-windows.sh."
  echo; echo "Tools and the parts of them that are inside the programs:"
  dpkg-query -W -f '${Package} ${Version}\n' 'gcc-mingw-w64-x86-64*' 'g++-mingw-w64-x86-64*' \
    'binutils-mingw-w64-x86-64' 'mingw-w64-x86-64-dev' 'mingw-w64-common' nasm meson cmake ninja-build \
    autoconf automake libtool | sort
} > "$out/BUILD-INFO.txt"
(cd "$out" && sha256sum ffmpeg.exe ffprobe.exe ffplay.exe > SHA256SUMS && cat SHA256SUMS windows-dlls.txt && du -h ./*.exe)
