"""Independent local picture policy, exercised without a physical receiver."""
import re
import shutil
import subprocess

import pytest

import picture_adjustments
import portal_local_preview as local


def test_local_picture_ranges_match_canonical_policy():
    for name in ("Brightness", "Contrast", "Saturation", "Hue"):
        key = "picture_" + name.lower()
        match = re.search(r'id="localPicture' + name + r'" min="([^"]+)" max="([^"]+)" step="[^"]+" value="([^"]+)"', local.HTML)
        assert match
        assert tuple(map(float, match.groups()[:2])) == picture_adjustments.BOUNDS[key]
        assert float(match.group(3)) == picture_adjustments.DEFAULTS[key]


HARNESS = r"""
const assert=require("node:assert/strict");
const nodes={};
const document={getElementById:id=>nodes[id]??(nodes[id]={
  value:"",textContent:"",listeners:{},addEventListener(k,fn){this.listeners[k]=fn}
})};
let source={kind:"video"},metadataReady=true;
const attrs={},video={videoWidth:160,style:{},setAttribute(k,v){attrs[k]=v}};
"""
SCENARIO = r"""
resetPicture();
assert.equal(video.style.filter,"");assert.equal(attrs["data-fit"],"contain");
assert.equal(attrs["data-aspect"],"16:9");
fit.value="cover";aspect.value="21:9";
for(const [i,value] of ["0.25","1.5","0","-45"].entries())pictureFields[i].input.value=value;
applyPicture();
assert.equal(video.style.filter,"brightness(1.25) contrast(1.5) saturate(0) hue-rotate(-45deg)");
assert.equal(attrs["data-fit"],"cover");assert.equal(attrs["data-aspect"],"21:9");
assert.equal(pictureFields[0].output.textContent,"25%");
assert.equal(pictureFields[3].output.textContent,"-45°");
source={kind:"audio"};applyPicture();
assert.equal(video.style.filter,"");assert.equal(attrs["data-fit"],"contain");
source={kind:"video"};metadataReady=false;applyPicture();
assert.equal(video.style.filter,"");metadataReady=true;applyPicture();
assert.equal(attrs["data-fit"],"cover");
fit.value="bad";aspect.value="bad";
for(const [i,value] of ["NaN","99","-1",""].entries())pictureFields[i].input.value=value;
applyPicture();assert.equal(video.style.filter,"");
assert.equal(fit.value,"contain");assert.equal(aspect.value,"16:9");
for(const field of pictureFields)assert.equal(Number(field.input.value),field.neutral);
source=null;resetPicture();assert.equal(video.style.filter,"");
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_picture_validation_reset_and_audio_isolation():
    script = local.SCRIPT
    block = script[script.index("const picture=document"):script.index("function localReady(){")]
    result = subprocess.run(["node", "-e", HARNESS + block + SCENARIO],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout
