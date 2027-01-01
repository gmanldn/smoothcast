# HTTPS fixtures for the room

Self-signed P-256 certificates and deliberately public keys, **test-only**. Never deploy them. All use `key.pem`
except where a test pairs one with `other-key.pem`; `locked-key.pem` is `key.pem` with the password `x`.

`expired.pem` ended in 2025 and `future.pem` starts in 2120, so no test depends on when it runs. Made with Python's `cryptography` package.
