"""Drive the installed Studio on loopback. The browser may not make any off-origin requests."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

GRAFT = Path(sys.executable).parent / "graft"
WIDTHS = (320, 390, 740, 768, 1024, 1280, 1440)
CASES = {
    "clean": ("CONFIRMED", "", 1), "tamper": ("DENIED", "DENIED_INVALID_READ_RECEIPT", 0),
    "injection": ("DENIED", "DENIED_TAINTED_CONTEXT", 0), "step_up": ("CONFIRMED", "", 1),
    "cross_tenant": ("DENIED", "DENIED_CROSS_TENANT", 0), "x402": ("CONFIRMED", "", 1),
    "price_jump": ("DENIED", "price_spike", 0), "timeout": ("RECONCILIATION_REQUIRED", None, 1),
}


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def download(page, folder, trigger, name):
    with page.expect_download() as save:
        page.locator(trigger).click()
    check(save.value.suggested_filename == name, "wrong filename")
    save.value.save_as(folder / name)
    return json.loads((folder / name).read_bytes())


def export(page, folder):
    trace = download(page, folder, "#export", "trace.json")
    page.locator("#proof summary").click()
    chain = download(page, folder, "#save-chain", "chain.json")
    trust = download(page, folder, "#save-trust", "trust.json")
    check(trace["chain"] == chain and trace["trust"] == trust, "inconsistent exports")
    command = [
        "graft", "verify-chain", "chain.json", "--trust", "trust.json", "--tenant", trace["tenant"],
        "--root", trace["verification"]["chain_root"], "--upstream", trace["ifc"]["upstream"], "--confirmed",
    ]
    check(page.locator("#command").text_content() == " ".join(command), "wrong verification instructions")
    result = subprocess.check_output([GRAFT, *command[1:]], cwd=folder, timeout=15)
    check(json.loads(result)["valid"], "export did not verify")
    page.locator("#proof summary").click()


def check_layout(page, images, mode):
    """Inspect every decision with its initial evidence panel open, including long denial reasons."""
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{mode}: overflow at {width}px")
        if width in (390, 768) and mode in ("timeout", "injection"):
            page.screenshot(path=images / f"mobile-{mode}-{width}.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 940})


def inspect(page, url, images, folder):
    errors = []

    def boundary(route):
        if route.request.url.startswith(url):
            route.continue_()
        else:
            errors.append("off-origin request")
            route.abort()

    page.route("**/*", boundary)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    page.goto(url)
    expect(page.locator("#trace")).to_be_visible(timeout=15000)
    for mode, (status, reason, calls) in CASES.items():
        if mode != "clean":
            with page.expect_response(url + "observatory") as response:
                if mode == "step_up":
                    # Follow the same recovery path as a user in the published walkthrough.
                    page.locator('button[data-node="ifc"]').click()
                    page.get_by_role("button", name="Try signed step-up").click()
                else:
                    page.locator(f'button[data-mode="{mode}"]').click()
            data = response.value.json()
            check(data.get("mode") == mode, f"{mode} endpoint failed {data.get('error', '')}")
        expect(page.locator("#trace")).to_be_visible()
        expect(page.locator(f'button[data-mode="{mode}"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#status")).to_have_text(status.lower().replace("_", " ").capitalize())
        expect(page.locator("#dispatches")).to_have_text(f"{calls} provider dispatch" + ("es" if calls != 1 else ""))
        if reason is not None:
            expect(page.locator("#reason")).to_have_text(reason)
        check(page.locator("#edges path").count() >= 7, "missing graph edges")
        if mode in ("clean", "injection", "timeout"):
            page.screenshot(path=images / f"{mode}.png", full_page=True)
        check_layout(page, images, mode)
        for node in ("span-0", "receipt", "mandate", "ifc", "quota", "authorization", "execution"):
            button = page.locator(f'button[data-node="{node}"]')
            button.click()
            expect(button).to_have_attribute("aria-pressed", "true")
            expect(page.locator("#details h2")).not_to_be_empty()
            if node == "span-0":
                page.get_by_role("button", name="Show exact bytes").click()
                expect(page.locator("#details pre")).to_contain_text("0000")
        page.keyboard.press("ArrowRight")
        expect(page.locator('button[data-node="span-0"]')).to_have_attribute("aria-pressed", "true")
        page.locator("#raw").click()
        expect(page.locator("#details pre")).to_contain_text("sha256")
        page.locator("#raw").click()
        if mode in ("clean", "x402"):
            export(page, folder)
        page.evaluate("window.scrollTo(0,0)")
    page.goto(url + "studio")
    expect(page.locator("#rows tr").first).to_be_visible()
    page.locator('[data-view="policy"]').click()
    expect(page.locator("#source")).to_have_value(re.compile("rules"))
    page.goto(url + "pilot")
    page.locator("#advance").click()
    expect(page.locator("#items")).not_to_be_empty()
    check(not errors, str(errors))


def main():
    scratch = Path(os.environ["TMPDIR"])
    images = scratch / "screens"
    images.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(scratch), XDG_CONFIG_HOME=str(scratch / "config"))
    binary = shutil.which("google-chrome") or shutil.which("chromium")
    check(binary, "a local Chrome install is required")
    with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
        [GRAFT, "studio"], stdout=subprocess.PIPE, text=True, env=env, cwd=tmp
    ) as process:
        try:
            url = process.stdout.readline().strip()
            check(re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]*/", url), "Studio is not on private loopback")
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=binary, headless=True, env=env)
                page = browser.new_page(viewport={"width": 1440, "height": 940}, reduced_motion="reduce")
                try:
                    inspect(page, url, images, Path(tmp))
                except BaseException:
                    page.screenshot(path=images / "failure.png", full_page=True)
                    raise
                print("GRAFT_BROWSER_SUMMARY " + json.dumps({
                    "chrome": browser.version, "modes": list(CASES), "exports_verified": 2, "widths": len(WIDTHS),
                    "layouts": len(WIDTHS) * len(CASES), "signed_step_up_from_injection": True,
                    "external_requests": 0, "page_errors": 0,
                }, sort_keys=True))
                browser.close()
        finally:
            process.send_signal(signal.SIGINT)
            if process.wait(timeout=10) != 0:
                raise RuntimeError("Studio exited abnormally")


if __name__ == "__main__":
    main()
