# Loopback TLS fixtures

These two self-signed P-256 identities and their deliberately public keys are **test-only**. Never deploy or trust them outside isolated loopback tests. They are valid from 2020-01-01 through 2045-01-01, with distinct keypairs and certificate fingerprints. The test uses the approved certificate as its trust anchor and verifies that a replacement certificate is rejected before HTTP content is sent. Static fixture material avoids platform-specific OpenSSL executable dependencies and random key-generation delays; no production TLS checks are changed.
