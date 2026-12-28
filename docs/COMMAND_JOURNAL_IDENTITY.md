# Command journal identity across restart (#5765)

Status: design, docs only. No code change; no auth weakened.

## Gap

`portal_command_ack.stable_id` digests `(participant_key, client_id, command_id)`.
`participant_key` is `_Session.participant_id`, minted by `portal_room.join()` inside
`create_session()` (`src/portal.py`). `_sessions` is in memory only and each PIN login
creates a new participant. After a real restart:

1. The old cookie is unknown, so the browser must log in again and gets a new participant.
2. A retry of the same `command_id` therefore hashes to a different journal id.
3. `begin()` returns `new`, so the durable replay and `uncertain` answers are never reached
   by the person they were written for.

## What actually re-runs today

- Envelope commands (`expected_session_id` present): `CommandFence.session_id` is random per
  process and not persisted, so after restart the old `expected_session_id` fails
  `fence.check` with a stale 409 before the effect. The re-run is blocked, but the client
  gets "stale", not the original receipt or "outcome unknown".
- Legacy commands (`legacy_envelope`): they take the current fence snapshot and use
  `client_id = "legacy-" + session_key[:40]`, which is also per login. These re-run
  after restart. This is the real duplicate-effect path.
- Without restart the same-login retry is already replayed correctly (key matches).

## Constraints

- `client_id` and `command_id` are browser supplied and are not authentication
  (comment in `CommandDispatcher._execute`). Keying on them alone lets any guest who learns
  or guesses an id read another participant's stored receipt message or consume its
  replay slot.
- Participant scoping also drives the per-owner rate cap (`_client_pending`) and room
  activity; those must stay per authenticated participant.
- Must not persist cookie tokens or PINs. PIN rotation (`rotate_pin`) must still revoke.

## Options

A. Stable participant identity across restart. Persist participant ids (and the session
   hash) so the same cookie resumes the same participant.
   - Pro: key unchanged; strongest scoping.
   - Con: persists live session credentials to disk (a copied db is a login), conflicts
     with "restart ends all sessions", PIN rotation and revoke semantics must also be
     persisted, and `portal_room` state is not durable. Largest security surface.

B. Key on `(device_id, client_id, command_id)` where `device_id` is a server-issued
   random id bound to the browser by a separate HttpOnly SameSite cookie, issued at
   first PIN login and re-presented at later logins. Only the digest `HMAC(server_secret,
   device_id)` is stored. The id is accepted only together with a successful PIN login
   (or valid session), so it is an identity hint verified by a fresh authentication, never
   a bearer credential by itself.
   - Pro: survives restart and re-login; a guest cannot read another device's receipts
     without that device's cookie; no session token persisted; revoke clears the device
     binding.
   - Con: new cookie and secret to persist (secret survives restart or ids reset to
     today's behaviour, which fails safe); clearing cookies resets identity (fails safe);
     shared-cookie devices share receipts (same browser profile, acceptable).

C. Key on `(client_id, command_id)` only. Rejected: unauthenticated cross-participant
   receipt read and slot squatting, as above.

## Recommendation

Option B, staged. Fail-safe rule: no device cookie or bad MAC means fall back to the
current per-participant key (no replay across logins, unchanged behaviour). Slices:

1. Mint and verify the device cookie at login; add `device_key` beside `participant_key`
   in `PortalCommandAck` ids. Keep participant key for rate caps and room events.
2. Move legacy `client_id` off the session key onto the device key so legacy retries
   replay.
3. Return `command.not_confirmed` / uncertain for a stale-fence retry whose journal row
   exists, rather than a bare stale 409.

Tests for slice 1: same device, new participant, restart (reopen journal) replays
confirmed and answers `uncertain` for pre-restart pending; different device with same ids
is a fresh command; forged or missing cookie falls back to participant scope; PIN rotation
revokes the binding.

Why no small fix now: any change to the key is an identity decision (new cookie and
persisted secret). It needs owner sign-off on Option B before implementation.
