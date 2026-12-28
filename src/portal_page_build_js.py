"""Page script: build-identity check and changed-build reaction (#8237).

Extracted from ``portal_page_js``. ``samePageBuild`` proves compatibility from the full
page hash plus ``CLIENT_SCHEMA``; ``reloadForChangedBuild`` decides between a silent roll
and the update notice (via ``paneUnchanged``, ``rollSilently``, ``showUpdateNotice``).
GTK-free and dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""// The release prefix is not executable content. Only the full page hash,
 // including its scripts and styles, plus the schema can prove compatibility.
// Separate the document identity (immutable for mutation headers) from the
// most recently observed compatible host identity (may advance without reload).
let lastCompatiblePageBuild=PAGE_BUILD;
function samePageBuild(data){
  if(typeof data?.build!=="string"||!data.build||data.client_schema!==CLIENT_SCHEMA)return false;
  if(data.build===PAGE_BUILD)return true;
  const pattern=/^[0-9]+\.[0-9]+\.[0-9]+-([0-9a-f]{12})$/;
  const current=pattern.exec(PAGE_BUILD),next=pattern.exec(data.build);
  return !!current&&!!next&&current[1]===next[1];
}
function reloadForChangedBuild(data){
  // Error responses without build metadata (including older hosts) are not
  // proof of a version change. A same-build expiry must still require login.
  if(typeof data?.build!=="string"||!data.build||!Number.isInteger(data.client_schema))return false;
  if(samePageBuild(data)){lastCompatiblePageBuild=data.build;return false}
  if(paneUnchanged(data)){rollSilently();return true}
  showUpdateNotice();return true;
}
"""
