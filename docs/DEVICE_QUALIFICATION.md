# Recording real-device qualification

`scripts/qualify_device.py` turns a human-observed test session into the YAML
record consumed by `scripts/generate_compatibility.py`. It does not scan,
discover, or control a receiver, start playback, or run a test in the
background. Run it only after you have completed scenarios against the named
device and can report the actual results.

For an interactive session, run:

```sh
python3 scripts/qualify_device.py \
  --id living-room-chromecast \
  --model "Chromecast with Google TV (HD)" \
  --protocol cast \
  --firmware "1.56.290" \
  --version "2.3.567 (commit SHA)" \
  --os "Debian 13" \
  --tester "your chosen public tester name"
```

If firmware is unknown, use `--firmware ""`.

For scripted record creation, pass one or more observed outcomes with repeated
`--scenario NAME=RESULT` arguments. Valid results are `passed`, `failed`, and
`not_tested`; omitted scenarios remain `not_tested`. The tool refuses to save a
record when every scenario is untested.

The standard list covers direct play, transcode, pause, long pause, seek,
volume, subtitles, speed, track changes, end of media, and queue advance.
Records are saved atomically under `data/devices/<id>.yaml`; an existing record
is preserved unless `--overwrite` is supplied. Avoid names, notes, or other
details that identify a household, network address, media title, or local file.
Then check and regenerate the compatibility page:

```sh
python3 scripts/generate_compatibility.py --check
python3 scripts/generate_compatibility.py
```

This workflow only records the evidence you enter. A test record is still
community-reported until a maintainer verifies it on the stated receiver.
