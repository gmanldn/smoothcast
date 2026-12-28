"""Hermetic worker capability negotiation; exercise the actual packaged JavaScript."""
import json
import shutil
import subprocess

import pytest
import sender_companion_files

HARNESS = r"""
const assert = require("node:assert/strict");
const chrome = { runtime: { onMessage: { addListener() {} } },
  tabs: { onRemoved: { addListener() {} } } };
const HOST = "http://smoothcast.test";
const reportPath = "/api/sender/report";
const payload = { token: "lease", sequence: 7, title: "Film", duration: 100, position: 20,
  paused: false, rate: 1, levels: {l: -10, r: -20, peak_l: -5, peak_r: -15} };
const pending = [], requests = [];
const enqueue = (status, data) => pending.push({status, data});
global.fetch = async (url, init) => {
  requests.push({url, body: init.body ? JSON.parse(init.body) : null, headers: init.headers});
  const response = pending.shift();
  if (!response) throw new Error("unexpected fetch");
  return {status: response.status, json: async () => response.data};
};
const run = async (work) => {
  await work();
  assert.equal(pending.length, 0);
};
"""


def _node_checked(scenario):
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    result = subprocess.run(["node", "-"], input=HARNESS + sender_companion_files.WORKER_JS
                            + "\nrun(async () => {\n" + scenario + "\n}).catch(error => { console.error(error); process.exitCode = 1; });\n",
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("features", [None, [], "levels_v1", {"levels_v1": True}, ["future_feature"]])
def test_legacy_or_unrecognised_host_receives_baseline_report(features):
    _node_checked("""
enqueue(200, {csrf: "old", sender_features: %s});
enqueue(200, {});
assert.equal((await post(HOST, reportPath, payload)).status, 200);
assert.deepEqual(requests[1].body, Object.fromEntries(Object.entries(payload).filter(([k]) => k !== "levels")));
assert.equal(requests[1].headers["X-CSRF-Token"], "old");
assert.ok(payload.levels);
""" % json.dumps(features))


def test_supported_levels_and_downgrade_on_authentication_retry():
    _node_checked("""
enqueue(200, {csrf: "new", sender_features: ["levels_v1"]});
enqueue(200, {});
assert.equal((await post(HOST, reportPath, payload)).status, 200);
assert.deepEqual(requests[1].body, payload);
enqueue(401, {});
enqueue(200, {csrf: "old"});
enqueue(200, {});
assert.equal((await post(HOST, reportPath, payload)).status, 200);
assert.ok(requests[2].body.levels);
assert.equal(requests[4].body.levels, undefined);
assert.equal(requests[4].body.title, payload.title);
assert.equal(requests[4].headers["X-CSRF-Token"], "old");
""")


def test_new_bind_renegotiates_without_changing_lease_expectation():
    _node_checked("""
enqueue(200, {csrf: "old"});
enqueue(200, {});
assert.equal((await post(HOST, reportPath, payload)).status, 200);
enqueue(200, {csrf: "new", sender_features: ["levels_v1"]});
enqueue(200, {token: "new-lease", session: "same"});
assert.equal((await post(HOST, "/api/sender/bind", {expect: "same"})).status, 200);
assert.deepEqual(requests[3].body, {expect: "same"});
enqueue(200, {});
assert.equal((await post(HOST, reportPath, {...payload, token: "new-lease"})).status, 200);
assert.deepEqual(requests[4].body.levels, payload.levels);
""")


def test_malformed_authentication_never_posts_a_report():
    _node_checked("""
enqueue(200, {csrf: null, sender_features: ["levels_v1"]});
assert.equal((await post(HOST, reportPath, payload)).status, 0);
assert.equal(requests.length, 1);
""")
