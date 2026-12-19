# SmoothCast Companion — privacy policy draft

**Draft for owner review. Not published or approved.** Scope: SmoothCast
Companion 1.1.1 and its linked SmoothCast host. Before submission, the owner
must supply the responsible publisher's identity, contact address, effective
date, public policy URL and any applicable rights/contact information.
Review against the exact submitted package and deployed host configuration.

## Purpose and information handled

SmoothCast Companion helps identify media in a browser tab that you choose
to share with a SmoothCast room. It can report the selected player's title,
duration, position, paused state and playback rate. If you separately select
the optional audio-level estimate, it samples the selected player's audio
locally and reports four numerical stereo RMS/peak measurements. It does not
send an audio recording, microphone signal, source video URL, browsing history
or the contents of unrelated tabs. Protected or inaccessible audio may yield
no measurements.

To link with a host, the extension stores the SmoothCast origin locally in
browser extension storage. Active sharing uses browser session storage for
the selected tab and frame identifiers, pairing token, observed cast-session
identifier, sequence and retry state. Authentication uses the room session
and CSRF protection. This is operational information, not a browsing-history
collection feature. Permission requests for the host or embedded player are
made per origin; the manifest declares optional HTTP/S host patterns.

## Recipients and use

The extension reports to the SmoothCast host selected by the user. Shared
media details and optional level estimates can be visible to members of the
room. Only join and share with rooms you trust. The Companion is not a
receiver-control mechanism.

The linked host may perform online title/artwork/metadata lookup when that
room setting is enabled (enabled by default). A parsed title, year or episode
identifiers where available may be sent to catalogue providers; their own
privacy terms apply. The host may cache catalogue information or retain
confirmed media matches. The Companion itself does not send raw audio,
browsing history or source-page URLs to those providers. The room owner can
disable online title lookup in Shared room settings.

The extension does not implement advertising, sale of user data, or a
developer-operated analytics endpoint. This statement concerns the extension;
it does not assert that all network activity, diagnostics, room access or
data retention of the separately operated host is covered by this policy.

## Retention and control

The live sender bridge stores the latest report in memory. Audio level
estimates become unavailable after three seconds without a fresh report;
metadata becomes unavailable after ten seconds without a fresh report.
These are live-display/lease expiry periods, not promises of deletion from
all host caches, logs or other room members' devices. A pending binding
expires after thirty seconds without a report. Changing the cast session
revokes the old binding.

Use Stop sharing, close the shared tab or end the cast to stop sharing.
Use Change in the Companion to remove the saved host link; browser extension
settings let you revoke permissions or remove the extension and its local
storage. Previously cached or confirmed metadata may remain on the linked
host; contact the room owner about host-side retention or deletion.

## Store disclosure checklist (not a submitted declaration)

- Single purpose: selected-tab metadata and optional source-level estimates
  for SmoothCast room presentation.
- Data categories to review: media titles/activity, playback timing, optional
  audio-derived numbers, authentication/session information and linked host
  address; determine the exact dashboard categories for the current store.
- Disclose room-member visibility and host-side online catalogue enrichment,
  not just the initial extension-to-host connection.
- Explain activeTab, scripting, storage and optional per-origin HTTP/S access.
- Confirm handling of plaintext LAN HTTP; do not advertise universal HTTPS
  or encryption guarantees that the implementation cannot provide.
- Verify cache/diagnostic retention, data-control options, publisher contact,
  applicable privacy obligations and current Chrome Web Store declarations.
- Do not publish or claim store approval until #7990 is authorised and complete.
