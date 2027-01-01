# The compiler only. The libraries linked into the programs are built from sources.json.
ARG IMAGE
FROM ${IMAGE}
RUN apk add --no-cache autoconf automake bash build-base file gperf libtool linux-headers meson musl-libintl perl pkgconf \
    py3-packaging python3 samurai xz && apk info -v | sort > /toolchain.txt
