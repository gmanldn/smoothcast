# Windows FFmpeg provenance (#529)

The Windows MSI and zip include one fixed FFmpeg build. The owner chose the GPL
route on 29 December 2026: a build with libx264, so every PC has a software
H.264 encoder.

**Approved for 2.9.0 by the owner on 30 December 2026:** the exact file and SHA-256
below, the source offer in `PROVENANCE.txt` (people can ask on the project's issues
page if a source link stops working), and the known gap described under "GPL duties".
Any other build needs a new approval. A build with fully documented sources is to be
looked for in 2.10.

`packaging/windows-ffmpeg.lock.json` is the source of truth. A test fails if this
page and the lock disagree.

## Lock record

| Field | Value |
|---|---|
| Distributor and maintainer | Gyan Doshi, <https://www.gyan.dev/ffmpeg/builds/>; one of the two Windows builders that ffmpeg.org links to |
| Immutable FFmpeg version | 9.1, released 20 November 2026 (SmoothCast needs 5.0 or newer) |
| Artifact | https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip |
| Size in bytes | 119,467,219 |
| SHA-256 | `b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd` |
| Where the checksum comes from | A real download, equal to the publisher's own file `https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip.sha256` |
| Signature route | None. The publisher signs neither the archive nor the programs. |
| Full configure flags | `--enable-gpl --enable-version3 --enable-static --disable-w32threads --disable-autodetect --enable-cairo --enable-fontconfig --enable-iconv --enable-gnutls --enable-libxml2 --enable-gmp --enable-bzlib --enable-lzma --enable-zlib --enable-libcurl --enable-libsrt --enable-libssh --enable-libzmq --enable-avisynth --enable-sdl2 --enable-vapoursynth --enable-libwebp --enable-libx264 --enable-libx265 --enable-libxvid --enable-libaom --enable-libopenjpeg --enable-libvpx --enable-mediafoundation --enable-libass --enable-libfreetype --enable-libfribidi --enable-libharfbuzz --enable-libvidstab --enable-libvmaf --enable-libzimg --enable-amf --enable-cuda-llvm --enable-cuvid --enable-dxva2 --enable-d3d11va --enable-d3d12va --enable-ffnvcodec --enable-libvpl --enable-nvdec --enable-nvenc --enable-vaapi --enable-openal --enable-libgme --enable-libopenmpt --enable-libopencore-amrwb --enable-libmp3lame --enable-libtheora --enable-libvo-amrwbenc --enable-libgsm --enable-libopencore-amrnb --enable-libopus --enable-libspeex --enable-libvorbis --enable-librubberband` (read from `ffmpeg.exe` without running it; no `--enable-nonfree`) |
| Licences | GPL-3.0-or-later as a whole. `THIRD_PARTY_NOTICES.txt` lists 63 included libraries with their licences. |
| Declared DLLs, including ffplay SDL and display libraries | None: the programs are static and import only Windows system DLLs |
| Source distribution path | https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz, SHA-256 `1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433`, commit `74e4393595cf2b5857f0da925c4e0dd74ea306e5`; its signature by the FFmpeg release key was checked |
| Size added | MSI 64 to 170 MB, zip 69 to 191 MB, installed app 117 to 451 MB (Windows run 52622784446) |
| Security-update process | See below |

GitHub does not mark the publisher's releases as immutable, so the publisher could
replace or delete the file. The build then fails; it can never pick up other bytes.
Releases back to 5.1 (2022) are still there.

## GPL duties and how each is met

| Duty | How |
|---|---|
| Give the licence text | `ffmpeg\LICENSE.txt`, the publisher's copy of GPL version 3 |
| Keep copyright and licence notices | `ffmpeg\THIRD_PARTY_NOTICES.txt` |
| Offer the exact source code | `ffmpeg\PROVENANCE.txt` names the FFmpeg source and says where to ask |
| Say what was changed | Nothing is changed; `PROVENANCE.txt` says so |
| Record library versions | `ffmpeg\BUILD-README.txt`, the publisher's build notes |

SmoothCast is GPL-3.0-or-later, so the two licences are compatible.

**Known gap.** GPL version 3 counts the source of the built-in libraries and the
build scripts as part of the source code. The publisher lists most library
versions but not all, and does not publish the build scripts. SmoothCast points to
each library's own source and offers help on request. This is not legal advice.

## How it is built in

1. `scripts/packaging/stage_windows_ffmpeg.py --out build/windows-ffmpeg` downloads
   the archive, checks size and SHA-256, and copies out only the listed files.
2. `scripts/build_windows_msi.py --media-dir build/windows-ffmpeg` puts them in the
   payload. It refuses to build if any file is missing, extra or different.
3. The zip is made from the same folder, so it has the same files.

The hosted Windows job then installs the MSI and runs
`SmoothCastCLI --_smoothcast-media-selftest` with no other FFmpeg on PATH. It makes
a short film, checks it and converts it with the real cast commands. The installed
app must then deliver a film to a fake receiver (`scripts/ci/packaged_cast.py`);
release evidence is refused without that. The job also removes one tool and expects
the app to name it.

## Security updates

FFmpeg 9.1 is a release, so later fixes are missing until the publisher builds
9.1.1 or newer. On 29 December 2026 the 9.1 branch had 69 newer changes, among
them several checks for damaged media files.

For each SmoothCast release, and when ffmpeg.org/security.html lists a problem in
9.1: take the publisher's newest release, update the lock and notices, run
`Package SmoothCast`, and get the owner's approval. An installed copy gets the new
FFmpeg only through a new SmoothCast installer.

## Builds considered

| Build | Result |
|---|---|
| Gyan 9.1 essentials, static | Chosen |
| BtbN `n9.1-…-win64-gpl` | Runner-up. Publishes its build scripts, which is better for the source duty. But it has only daily branch builds, no release version; dailies go after 14 days and month-end builds after two years. It is a 205 MB download against 119 MB. |
| Gyan 9.1 full, static | 264 MB download; the extra libraries are not used |
| Gyan 9.1 full, shared | 105 MB download and 267 MB installed, but ten programs and DLLs to track, and many more libraries to give notice for |
| Gyan 9.0.2 and 8.1.2 | Older than 9.1, so more fixes are missing |
