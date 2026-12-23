"""Role-specific visual evidence for the approved Audio reference (#7553)."""
from __future__ import annotations

VIEWPORTS = ((1672, 941), (820, 900), (390, 844))
THEMES = ("dark", "light")
ROLES = ("host", "guest")
ROLE_STATE = """() => {
    const byId = id => document.getElementById(id);
    const shown = id => {
        const el = byId(id);
        return !!el && el.checkVisibility();
    };
    const controls = byId('hostSettingsControls');
    const shaping = byId('audioShaping'), rest = byId('audioShapingRest');
    return {
        authorized: !!controls && !controls.hidden,
        shaping: !!shaping && !shaping.hidden,
        rest: !!rest && !rest.hidden,
        eq: shown('audioEqPlot'),
        compressor: shown('audioVoiceHeading'),
        master: shown('audioNowHeading'),
        guest_note: shown('audioShapingGuest'),
    };
}"""


def _error_sink(errors):
    """Playwright inspects handler arity, so bind via a closure, not lambda defaults."""
    return lambda error: errors.append(str(error))


def _same_origin_only(origin):
    """Route handler: allow only requests to ``origin``; closure keeps arity at one."""
    return lambda route: (route.continue_() if route.request.url.startswith(origin + "/")
                          else route.abort())


def scenarios():
    return tuple((width, height, theme, role,
                  f"web-{width}x{height}-{theme}-audioPanel-{role}")
                 for width, height in VIEWPORTS for theme in THEMES for role in ROLES)


def expected_state(role):
    if role not in ROLES:
        raise ValueError(f"unknown Audio reference role: {role}")
    host = role == "host"
    return dict(authorized=host, shaping=host, rest=host, eq=host,
                compressor=host, master=True, guest_note=not host)


def capture(browser, rig, out, freeze_css):
    """Real login and role fences; never unhide controls or fake meter readings."""
    original = rig.server.is_host_client
    origin = f"http://{rig.host}"
    try:
        for width, height, theme, role, name in scenarios():
            rig.server.is_host_client = lambda client, is_host=role == "host": is_host
            ctx = browser.new_context(viewport={"width": width, "height": height},
                                      device_scale_factor=1, color_scheme=theme,
                                      reduced_motion="reduce", service_workers="block",
                                      locale="en-GB", timezone_id="UTC")
            try:
                page = ctx.new_page()
                errors = []
                page.on("pageerror", _error_sink(errors))
                page.route("**/*", _same_origin_only(origin))
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Reference " + role)
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for()
                page.wait_for_function("() => document.getElementById('title').textContent === 'Big Buck Bunny'")
                if role == "host":
                    page.locator('#dashboard > nav a[href="#advancedPanel"]').click()
                    page.wait_for_function("() => { const c = document.getElementById('hostSettingsControls');"
                                           " return c && !c.hidden && !c.querySelector('[id^=hostSetting-]:disabled'); }")
                page.locator('#dashboard > nav a[href="#audioPanel"]').click()
                page.wait_for_function("() => document.getElementById('dashboard').dataset.roomBlade === 'audioPanel'")
                expected = expected_state(role)
                page.wait_for_function("(expected) => { const actual = (" + ROLE_STATE + ")();"
                                       " return Object.keys(expected).every(key => actual[key] === expected[key]); }",
                                       arg=expected)
                page.mouse.move(0, 0)
                page.evaluate("document.activeElement?.blur();scrollTo(0,0)")
                assert page.evaluate(ROLE_STATE) == expected, name
                assert not errors, errors
                page.screenshot(path=str(out / f"{name}.png"), animations="disabled",
                                caret="hide", style=freeze_css,
                                mask=[page.locator("#scVersion"), page.locator("#roomLinkText")])
                assert not errors, errors
            finally:
                ctx.close()
    finally:
        rig.server.is_host_client = original
