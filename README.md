# Linux download tools for SmoothCast

Static `aria2c`, `slirp4netns` and `bwrap` for computers that do not have them. SmoothCast fetches the
one it needs from an exact commit of this branch and checks its SHA-256. This branch is never merged.

- `x86_64/`, `aarch64/`: the programs, packed with xz, and the compiler packages used (`toolchain.txt`).
- `sources/`: the exact source archives, unchanged. `recipe/`: the scripts that control the build.
- `licences/`: the licence texts.

To build them again, run `python3 scripts/packaging/build_link_tools.py build OUT` in SmoothCast's repository.
It uses Docker, builds without network, and builds twice to show that the result is the same.

`aria2c` contains OpenSSL, c-ares and zlib. `slirp4netns` contains libslirp, glib, pcre2, libseccomp and
libcap. `bwrap` contains libcap. All contain musl, and `aria2c` also the GCC runtime (GPL with the GCC
Runtime Library Exception). libffi is only needed to build glib. No source is changed.

| Source | Version | Licence | SHA-256 | From |
| --- | --- | --- | --- | --- |
| aria2 | 1.37.0 | GPL-2.0-or-later, with an OpenSSL exception | `60a420ad7085eb616cb6e2bdf0a7206d68ff3d37fb5a956dc44242eb2f79b66b` | https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0.tar.xz |
| openssl | 3.5.10 | Apache-2.0 | `809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03` | https://github.com/openssl/openssl/releases/download/openssl-3.5.10/openssl-3.5.10.tar.gz |
| c-ares | 1.34.9 | MIT | `9364b70a12eb59a06830fb488d9357f90100dff0d98b23ea3593a183d43e6f2f` | https://github.com/c-ares/c-ares/releases/download/v1.34.9/c-ares-1.34.9.tar.gz |
| zlib | 1.4 | Zlib | `4f11c512053d7bab8d9e9b89bde3575add3e4c50a383b42ef6cb837035fc5a7c` | https://github.com/madler/zlib/releases/download/v1.4/zlib-1.4.tar.xz |
| slirp4netns | 1.3.8 | GPL-2.0-or-later | `d32420aef4e09a8f27c13deb65ad1c9549e3a43b2f8173fd2f751f8eb647baac` | https://github.com/rootless-containers/slirp4netns/archive/5687478a6e084fe0602c686b04c21344488811fa.tar.gz |
| libslirp | 4.9.10 | BSD-3-Clause and MIT | `6188fafbad68c8e26d6779dfd98efabbd87312d1b3f76542da4b04393fe26041` | https://gitlab.freedesktop.org/-/project/2767/uploads/805cd6019e4b664bf88d9f360045c804/libslirp-4.9.10.tar.xz |
| glib | 2.90.3 | LGPL-2.1-or-later | `03210c169b2e5f122fd7e12070c7423f4fbf9139cecdeb9c6a11ef4d46773574` | https://download.gnome.org/sources/glib/2.90/glib-2.90.3.tar.xz |
| pcre2 | 10.50 | BSD-3-Clause, with an exception | `7fab184d17d8f24f52deb4eb3782af7484541913cbc75295c5d292b1cf9e1a1d` | https://github.com/PCRE2Project/pcre2/releases/download/pcre2-10.50/pcre2-10.50.tar.bz2 |
| libffi | 3.8.3 | MIT | `ec4eced49619165c5a18a66b00a0a501250e74eb1b0e7b6547c8beabf95a98e2` | https://github.com/libffi/libffi/releases/download/v3.8.3/libffi-3.8.3.tar.gz |
| libseccomp | 2.6.2 | LGPL-2.1-only | `6b845d352c6d7887d8d134c43d86850d40f5dcee11ad1675c18197ae4d869d42` | https://github.com/seccomp/libseccomp/releases/download/v2.6.2/libseccomp-2.6.2.tar.gz |
| libcap | 2.78 | BSD-3-Clause or GPL-2.0-only | `0d621e562fd932ccf67b9660fb018e468a683d7b827541df27813228c996bb11` | https://mirrors.edge.kernel.org/pub/linux/libs/security/linux-privs/libcap2/libcap-2.78.tar.xz |
| bubblewrap | 0.13.1 | LGPL-2.0-or-later | `0e85c8702248b8dd64144f594147553650cdd0e4c951690345faace79c217c4d` | https://github.com/containers/bubblewrap/releases/download/v0.13.1/bubblewrap-0.13.1.tar.xz |
