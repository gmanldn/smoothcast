# Web and desktop feature coverage

This matrix tracks controls visible in the SmoothCast web room and GTK desktop app. “Partial” means a surface exposes only some of the desktop behavior. Presence in the UI does not prove device support; disabled controls and receiver capability checks still apply.

| Area | Web room | GTK desktop | Current evidence / remaining work |
| --- | --- | --- | --- |
| Playback and queue | Shared playback status, transport actions, seek, Up Next queue edits | Playback controls, seek, Up Next queue | Web actions use revision-fenced portal commands; continue verifying identical ordering and error feedback. |
| Chapters | Chapter selector on Now Playing when the current local media has chapters and seeking is available | Chapters submenu when media metadata provides chapters | Both are conditional; browser uses the fenced seek command. Receiver and native acceptance remain separate. |
| Audio tracks | Not exposed as a room control | Audio-track selection in playback settings | Gap: add host-authorized selection only after session/revision fencing is available. |
| Subtitles | Toggle and timing controls when supported | Subtitle selection, toggle, and timing controls | Partial: web exposes toggle and delay; track selection and richer state parity remain. |
| Picture adjustments | Not exposed as a room control | Picture adjustments in desktop settings | Gap: browser parity is not implemented. |
| Audio processing | Host settings expose audio profile and music autogain | Audio profile, gain, and processing meters | Partial: browser has host profile settings but no equivalent live meter or full gain controls. |
| Preview | Playback progress and seek preview | Desktop preview and position controls | Partial: seek preview exists in both flows; compare accessibility and update behavior on actual devices. |
| Host settings | Host-only browser settings for selected preferences | Full desktop preferences | Partial: browser catalog is intentionally narrower; compare `settings_catalog.HOST_SETTINGS` with desktop preferences before expanding it. |
| Target selection | Screens pane and current receiver status | Device list and selected target | Both surfaces expose target selection; qualification should cover discovery loss and receiver switching. |

## Qualification notes

- Source-level parity tests cover declared playback status fields and the shared section model. They do not prove that physical receivers support a control.
- Browser guest and host permissions differ. Any new browser control must retain host authorization, session/revision fencing, and disabled states when the receiver cannot perform the action.
- Keep this table synchronized with `src/state_parity.py`, `src/ui_tokens.py`, and the portal and GTK control surfaces when a parity slice ships.
