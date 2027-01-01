#!/bin/sh
# Runs without network in the image of the Dockerfile. /sources holds the checked archives, /out gets
# the programs and the licence texts. Every program is static, so it runs on any Linux of its processor.
set -eu
trap 'chown -R "$(stat -c %u:%g /out)" /out' EXIT  # /out belongs to the person who builds
export SOURCE_DATE_EPOCH=1798761600 LC_ALL=C TZ=UTC
P=/prefix W=/work
mkdir -p "$P/lib/pkgconfig" "$P/include" "$W" /out/licences
export PATH="$P/bin:$PATH" PKG_CONFIG="pkg-config --static" PKG_CONFIG_PATH="$P/lib/pkgconfig:$P/share/pkgconfig"
export CFLAGS="-O2 -fPIE -fstack-protector-strong -D_FORTIFY_SOURCE=2 -I$P/include" LDFLAGS="-L$P/lib -Wl,-z,relro,-z,now"
export CXXFLAGS="$CFLAGS"
JOBS="$(nproc)"

enter() {  # NAME: unpack it and go there
    mkdir "$W/$1"
    tar -xf /sources/"$1"-[0-9]* -C "$W/$1" --strip-components=1
    cd "$W/$1"
}
meson_install() {
    meson setup build --wrap-mode=nodownload --prefix="$P" --libdir=lib --buildtype=plain --default-library=static -Dprefer_static=true "$@"
    meson install -C build
}

enter zlib
./configure --prefix="$P" --static && make -j"$JOBS" libz.a && make install
enter openssl
# no-module keeps the old ciphers that aria2 asks for inside the library, no-autoload-config the system's settings out.
./Configure no-shared no-module no-tests no-apps no-docs no-autoload-config --prefix="$P" --libdir=lib \
    --openssldir=/etc/ssl "linux-$(uname -m)" "$CFLAGS"
make -j"$JOBS" build_libs && make install_dev
enter c-ares
./configure --prefix="$P" --disable-shared --enable-static --disable-tests && make -j"$JOBS" && make install
enter aria2
./configure --prefix="$P" ARIA2_STATIC=yes --disable-nls --disable-metalink --disable-websocket --without-gnutls \
    --with-openssl --with-libcares --without-libxml2 --without-libexpat --without-sqlite3 --without-libssh2 \
    --without-libgmp --without-libnettle --without-libgcrypt --with-ca-bundle=/etc/ssl/certs/ca-certificates.crt \
    LDFLAGS="$LDFLAGS -static-pie"
make -j"$JOBS"
install -m 755 src/aria2c /out/aria2c

enter pcre2
./configure --prefix="$P" --disable-shared --enable-static && make -j"$JOBS" && make install
enter libffi
./configure --prefix="$P" --disable-shared --enable-static --disable-docs && make -j"$JOBS" && make install
enter glib
meson_install -Dtests=false -Dnls=disabled -Dselinux=disabled -Dlibmount=disabled -Dman-pages=disabled \
    -Dintrospection=disabled -Dsysprof=disabled -Dlibelf=disabled -Ddtrace=disabled -Dsystemtap=disabled -Dxattr=false
enter libslirp
meson_install
enter libseccomp
./configure --prefix="$P" --disable-shared --enable-static && make -j"$JOBS" && make install
enter libcap
make -C libcap -j"$JOBS" libcap.a COPTS="$CFLAGS"
cp libcap/libcap.a "$P/lib/" && cp -r libcap/include/sys "$P/include/"
printf 'Name: libcap\nDescription: capabilities\nVersion: 2.78\nLibs: -L%s/lib -lcap\nCflags: -I%s/include\n' \
    "$P" "$P" > "$P/lib/pkgconfig/libcap.pc"
enter slirp4netns
./autogen.sh && ./configure LDFLAGS="$LDFLAGS -static-pie" && make -j"$JOBS"
install -m 755 slirp4netns /out/slirp4netns
enter bubblewrap
LDFLAGS="$LDFLAGS -static-pie" meson setup build --wrap-mode=nodownload --buildtype=plain -Dprefer_static=true -Dselinux=disabled \
    -Dman=disabled -Dtests=false -Dbash_completion=disabled -Dzsh_completion=disabled
meson compile -C build
install -m 755 build/bwrap /out/bwrap

strip /out/aria2c /out/slirp4netns /out/bwrap
for program in aria2c slirp4netns bwrap; do
    file /out/"$program"
    file /out/"$program" | grep -q 'static-pie linked' || { echo "$program is not a static program" >&2; exit 1; }
done
python3 - <<'PY'
import json, pathlib, shutil
for source in json.loads(pathlib.Path("/recipe/sources.json").read_text())["sources"]:
    for name in source["notices"]:
        shutil.copyfile(f"/work/{source['name']}/{name}", f"/out/licences/{source['name']}-{name}")
PY
cp /usr/share/licenses/musl/* /out/licences/ 2>/dev/null || true
cp /toolchain.txt /out/toolchain.txt
