"""Self-hosted Media pane stylesheet; separated from interactive panel logic."""

STYLE = r"""
<style>
#mediaPanel #smartUploadBox{display:block;margin:var(--sc-space-xs) 0 var(--sc-space-sm);border:var(--hair);border-radius:var(--sc-radius-md);background:var(--input);min-width:0}
#mediaPanel #smartUploadHeading{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);padding:4px 8px;min-height:44px;cursor:pointer;list-style:none}
#mediaPanel #smartUploadHeading::-webkit-details-marker{display:none}
#mediaPanel #smartUploadHeading::after{content:"";width:8px;height:8px;border-right:2px solid currentColor;border-bottom:2px solid currentColor;transform:rotate(45deg);margin:0 4px 4px auto;flex:none;color:var(--muted)}
#mediaPanel #smartUploadBox[open]>summary::after{transform:rotate(225deg);margin-bottom:0}
/* Primary paint comes exclusively from the app-wide [data-entry-action] rule.
   Keep only Media-specific layout here; the disclosure remains a native summary. */
#mediaPanel .media-upload-trigger{white-space:nowrap;flex:none}
#mediaPanel #smartUploadHeading:focus-visible .media-upload-trigger{outline:3px solid var(--focus);outline-offset:2px}
#mediaPanel .media-upload-explainer{flex:1 1 14rem;min-width:0;font-size:.82rem;color:var(--muted)}
#mediaPanel .media-upload-active{display:none;color:var(--accent);font-size:.78rem}
#mediaPanel #smartUploadBox:not([open])[data-transfer=true] .media-upload-active,#mediaPanel #smartUploadBox:not([open])[data-pull=true] .media-upload-active{display:block}
#mediaPanel .media-upload-body{display:grid;gap:var(--sc-space-sm);padding:var(--sc-space-sm);border-top:var(--hair)}
#mediaPanel .smart-upload-body,#mediaPanel .media-share-tools{display:grid;gap:var(--sc-space-sm);min-width:0}
#mediaPanel .media-share-tools{border-top:var(--hair);padding-top:var(--sc-space-sm)}
#mediaPanel .media-share-tools>button{justify-self:start}
#mediaPanel .smart-share-import{display:grid;gap:var(--sc-space-xs);min-width:0}
#mediaPanel #smartShareImportUrl{min-width:0;width:100%;margin:0;min-height:44px}
#mediaPanel #smartShareImport,#mediaPanel #smartShareImportPause{justify-self:start}
@media(min-width:900px){#mediaPanel .smart-share-import{grid-template-columns:minmax(0,1fr) auto auto;align-items:center}#mediaPanel .smart-share-import label,#mediaPanel .smart-share-import p{grid-column:1/-1}}
#mediaPanel #smartUploadBox p{margin:0;overflow-wrap:anywhere}
#mediaPanel #smartUploadBox .smart-upload-actions{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm)}
#mediaPanel #smartUploadBox button,#mediaPanel #smartUploadFiles{min-height:44px;min-width:44px;max-width:100%;box-sizing:border-box}
#mediaPanel #smartUploadFiles{flex:1 1 14rem;width:100%;margin:0}
#mediaPanel #smartUploadProgress{width:100%;height:8px;accent-color:var(--accent)}
#mediaPanel #smartUploadBox [hidden]{display:none!important}
#mediaPanel .media-nodes{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0}
#mediaPanel .media-nodes:empty{display:none}
#mediaPanel .media-node{display:flex;align-items:center;gap:8px;padding:7px 12px;border:var(--hair);border-radius:var(--sc-radius-pill);background:var(--input);font-size:.84rem;min-width:0}
#mediaPanel .media-node strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:14rem}
#mediaPanel .media-node span{color:var(--muted);white-space:nowrap}
#mediaPanel .media-dot{flex:none;width:9px;height:9px;border-radius:50%;background:var(--ok)}
#mediaPanel .media-node.away .media-dot{background:transparent;border:2px solid var(--dim)}
#mediaPanel .media-bar{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0 var(--sc-space-xs)}
@media(min-width:760px){#mediaPanel .media-bar{grid-template-columns:auto minmax(0,1fr);align-items:center}}
#mediaPanel .media-tabs{display:flex;gap:2px;padding:4px;border:var(--hair);border-radius:var(--sc-radius-md);background:var(--input);overflow-x:auto;scrollbar-width:none}
#mediaPanel .media-tabs button{flex:1 0 auto;display:inline-flex;align-items:center;justify-content:center;gap:var(--sc-space-sm);min-height:44px;padding:0 var(--sc-space-md);font-weight:650;white-space:nowrap}
#mediaPanel .media-tabs .n{font-size:.74rem;font-variant-numeric:tabular-nums;padding:1px 7px;border-radius:var(--sc-radius-pill);background:var(--tint)}
#mediaPanel .media-tabs button[aria-selected="true"] .n{background:transparent;box-shadow:inset 0 0 0 1px currentColor}
@media(max-width:480px){#mediaPanel .media-tabs button{padding:0 8px;gap:5px;font-size:.88rem}}
#mediaPanel #mediaSearch{min-height:48px;margin:0}
#mediaPanel .media-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr));gap:var(--sc-space-sm);align-items:end;margin:var(--sc-space-sm) 0}
#mediaPanel .media-filters label{display:grid;gap:var(--sc-space-xs);min-width:0;font-size:.78rem;color:var(--muted)}
#mediaPanel .media-filters select{width:100%;min-height:44px;margin:0}
#mediaPanel .media-columns,#mediaPanel .media-item{display:grid;grid-template-columns:minmax(0,2.5fr) minmax(0,.6fr) minmax(0,.65fr) minmax(0,1fr) minmax(0,1.2fr) minmax(12.5rem,1.35fr);gap:var(--sc-space-sm);align-items:center}
#mediaPanel .media-columns{padding:4px 8px;color:var(--muted);font-size:.76rem;font-weight:650;border-bottom:var(--hair)}
#mediaPanel #mediaList{margin:0;padding:0;list-style:none}
#mediaPanel .media-item{padding:3px 8px;border-bottom:var(--hair);min-width:0;background:var(--input);font-size:.84rem}
#mediaPanel .media-item:hover,#mediaPanel .media-item:focus-within{background:var(--tint)}
#mediaPanel .media-title{display:flex;align-items:center;gap:8px;min-width:0}
#mediaPanel .media-title>div{min-width:0}
#mediaPanel .media-glyph{flex:none;display:grid;place-items:center;width:28px;height:28px;border-radius:var(--sc-radius-sm);background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent)}
#mediaPanel .media-glyph svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#mediaPanel .media-item strong{display:block;font-size:.88rem;line-height:1.3;overflow-wrap:anywhere}
#mediaPanel .media-meta,#mediaPanel .media-cell,#mediaPanel .media-state{font-size:.78rem;color:var(--muted);overflow-wrap:anywhere}
#mediaPanel .media-cell{font-variant-numeric:tabular-nums}
#mediaPanel .media-action{min-width:0;display:grid;grid-template-columns:minmax(0,1fr) 4.5rem;gap:var(--sc-space-xs);align-items:center}#mediaPanel .media-action>button{grid-column:1;width:100%;margin:0}#mediaPanel .media-action>button.media-delete{grid-column:2}
#mediaPanel .media-action>button.media-delete:not(:disabled){background:var(--card);color:var(--danger);border:1px solid var(--danger)}
#mediaPanel .media-item button,#mediaPanel .media-ask button{min-height:44px;min-width:44px;padding:6px 8px;font-size:.78rem;max-width:100%;white-space:normal;overflow-wrap:anywhere}
#mediaPanel .media-item.away{background:transparent}
#mediaPanel .media-item.away .media-glyph{background:var(--tint);color:var(--dim)}
#mediaPanel .media-item.back{box-shadow:inset 2px 0 var(--accent)}
#mediaPanel .media-label{display:none}
@media(max-width:850px){
#mediaPanel .media-columns{display:none}
#mediaPanel .media-item{grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:4px 8px;padding:8px}
#mediaPanel .media-title,#mediaPanel .media-state{grid-column:1/-1}
#mediaPanel .media-label{display:inline}
#mediaPanel .media-action{grid-column:1/-1;max-width:21rem;width:100%}
}
#mediaPanel .media-ask{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px 16px;margin:10px 0 0;border:1px solid var(--accent);border-radius:var(--r-md);background:color-mix(in srgb,var(--accent) 10%,transparent)}
#mediaPanel .media-ask p{margin:0;color:var(--text)}
#mediaPanel .media-ask div{display:flex;gap:8px}
#mediaPanel #mediaMore{display:block;margin:14px auto 0}
#mediaPanel #mediaBrowseFolders{min-width:44px;max-width:100%;vertical-align:middle}
@media(prefers-reduced-motion:no-preference){#mediaPanel .media-item{animation:mediain .18s ease-out both}}
@keyframes mediain{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
</style>"""
