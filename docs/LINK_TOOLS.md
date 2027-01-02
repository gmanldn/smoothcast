# SmoothCast's own Linux download tools

Magnet downloads on Linux need `aria2c`, `slirp4netns` and `bwrap`. A source install uses the system's
`aria2c` and `bwrap` where there are any, and fetches ours otherwise (#9905). For `slirp4netns` ours comes
first, and the system's is used only where ours cannot be fetched. Packages get all three from the
distribution instead.

| What | Where |
| --- | --- |
| Exact sources, with size and SHA-256 | `packaging/link-tools/sources.json` |
| How they are built | `packaging/link-tools/Dockerfile` and `build.sh` |
| The programs, sources and licence texts | branch `link-tools` of this repository |
| The commit and hashes the app accepts | `scripts/link_tools.json` |

The branch has its own history and is never merged. It is not a release or a tag. The app fetches one
file from one exact commit, and refuses it unless its size and SHA-256 match.

## Change a version

1. Change `packaging/link-tools/sources.json`: version, address, size and SHA-256. Compare the SHA-256 with
   the one the project publishes.
2. Open a pull request. **Linux download tools** builds for both processor types, without network and
   twice, and fails if the two results differ.
   If an address no longer gives the pinned archive, the build takes the copy on the branch `link-tools`,
   which must have the same SHA-256. Never change a SHA-256 only to make a build pass.
3. Download both results (`gh run download RUN -D builds`) and make the branch's files:

   ```sh
   python3 scripts/packaging/build_link_tools.py pack tree builds/link-tools-x86_64 builds/link-tools-aarch64 > list.json
   ```

4. Commit `tree` on top of the branch `link-tools` and push that branch. Never rewrite it: installed
   copies still name its older commits.
5. Put the new commit in `list.json` and save it as `scripts/link_tools.json`.
   `python3 scripts/packaging/build_link_tools.py check` must pass.

## New versions

**Linux download tools** runs every Monday and fails when a pinned source, or the Alpine image that
builds them, has a newer stable release. OpenSSL stays on its long-term 3.5 series.
It also fails when MSYS2 has a newer release than `PINNED_MSYS2` in `setup/bootstrap.py`, which the
Windows setup uses when GitHub does not name the newest. Update its date and SHA-256 together.
