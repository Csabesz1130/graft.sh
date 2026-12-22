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


def check_wheel(folder):
    """Require the installed distribution to contain every asset the server uses."""
    code = """
from importlib.metadata import distribution
from pathlib import Path
from graft import studio
dist = distribution("graft-sh")
if Path(studio.__file__).resolve() != Path(dist.locate_file("graft/studio.py")).resolve():
    raise RuntimeError("Studio came from outside the installed wheel")
installed = {str(f) for f in dist.files}
assets = {name for name, _ in studio.ASSETS.values()}
for name in assets:
    if "graft/web/" + name not in installed or not studio.STATIC.joinpath(name).read_bytes():
        raise RuntimeError("missing packaged asset: " + name)
print(len(assets))
"""
    count = int(subprocess.check_output([sys.executable, "-I", "-c", code], cwd=folder, timeout=15))
    check(count == 12, "incomplete Studio distribution")
    return count


def download(page, folder, trigger, name):
    with page.expect_download() as save:
        page.locator(trigger).click()
    check(save.value.suggested_filename == name, "wrong filename")
    save.value.save_as(folder / name)
    raw = (folder / name).read_bytes()
    return json.loads(raw) if name.endswith(".json") else raw.decode("ascii").strip()


def export(page, folder):
    folder.mkdir()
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


def inspect_refunds(page, folder):
    expect(page.locator("#rows .badge")).to_have_text(["DENIED", "CONFIRMED", "DENIED"])
    page.locator('[data-view="policy"]').click()
    source = page.locator("#source")
    draft = json.loads(source.input_value())
    draft["limit"] = 45000
    source.fill(json.dumps(draft))
    page.locator("#run").click()
    expect(page.locator("#metrics")).to_contain_text("$400.00")
    expect(page.locator("#diff")).to_contain_text('"migration_required": true')
    page.locator('[data-view="recovery"]').click()
    page.locator('[data-fault="race"]').click()
    decisions = page.locator("#experiment .decisions .badge")
    expect(decisions).to_have_count(2)
    check(sorted(decisions.all_text_contents()) == ["CONFIRMED", "DENIED"], "wrong race outcome")
    page.locator('[data-fault="lost-reply"]').click()
    expect(decisions).to_have_text(["RECONCILIATION_REQUIRED", "BLOCKED", "REPLAY", "CONFIRMED"])
    expect(page.locator("#experiment .proof-bar.valid")).to_be_visible()
    folder.mkdir()
    download(page, folder, '#experiment button:text-is("Save chain")', "chain.json")
    download(page, folder, '#experiment button:text-is("Save test trust")', "trust.json")
    root = download(page, folder, '#experiment button:text-is("Save root")', "root.txt")
    result = subprocess.check_output([
        GRAFT, "verify-chain", "chain.json", "--trust", "trust.json", "--tenant", "acme",
        "--root", root, "--confirmed",
    ], cwd=folder, timeout=15)
    report = json.loads(result)
    check(report["valid"] and report["records"] == 4, "recovery chain did not verify")


def inspect_store(page, images):
    """A price rise after approval stops the agent. The same agent buys once the price is back within the limit."""
    page.get_by_role("button", name="Approve").click()
    expect(page.locator("#approval")).to_contain_text("$50.00")
    page.get_by_role("button", name="Change price").click()
    expect(page.locator("#current")).to_contain_text("$79.00")
    page.locator("#agent").click()
    expect(page.locator("#records .badge")).to_have_text(["STOPPED"])
    expect(page.locator("#charges")).to_have_text("0 charges made")
    page.get_by_role("button", name="Open record for order-1").click()
    page.locator("#verify").click()
    expect(page.locator("#verdict")).to_have_text("Genuine and unchanged")
    page.screenshot(path=images / "store.png", full_page=True)
    source = page.locator("#source")
    original = source.input_value()
    amount, order = '"amount": 79000000', '"order": "order-1"'
    for old, new in ((amount, '"amount": 49000000'), (order, order + ', "note": "added"')):
        check(old in original, "store record changed shape")
        source.fill(original.replace(old, new))
        page.locator("#verify").click()
        expect(page.locator("#verdict")).to_contain_text("Do not trust this record")
    page.locator("#price").fill("48")
    page.get_by_role("button", name="Change price").click()
    page.locator("#agent").click()
    expect(page.locator("#records .badge")).to_have_text(["STOPPED", "PAID"])
    expect(page.locator("#charges")).to_have_text("1 charge made")
    check_layout(page, images, "store")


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
            export(page, folder / mode)
        page.evaluate("window.scrollTo(0,0)")
    page.goto(url + "studio")
    inspect_refunds(page, folder / "recovery")
    page.goto(url + "pilot")
    for _ in range(3):
        page.locator("#advance").click()
    expect(page.locator("#items .badge")).to_have_text(["DENIED", "CONFIRMED", "DENIED"])
    expect(page.locator("#balance")).to_have_text("$50.00 remaining")
    page.goto(url + "store")
    inspect_store(page, images)
    check(not errors, str(errors))


def main():
    scratch = Path(os.environ["TMPDIR"])
    images = scratch / "screens"
    images.mkdir(mode=0o700)
    os.environ.pop("PYTHONPATH", None)
    os.environ.pop("PYTHONHOME", None)
    os.environ["PYTHONSAFEPATH"] = "1"
    env = dict(os.environ, HOME=str(scratch), XDG_CONFIG_HOME=str(scratch / "config"))
    binary = shutil.which("google-chrome") or shutil.which("chromium")
    check(binary, "a local Chrome install is required")
    with tempfile.TemporaryDirectory() as tmp:
        asset_count = check_wheel(tmp)
        process = subprocess.Popen([GRAFT, "studio"], stdout=subprocess.PIPE, text=True, env=env, cwd=tmp)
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
                    "chrome": browser.version, "modes": list(CASES), "exports_verified": 3, "widths": len(WIDTHS),
                    "packaged_assets": asset_count, "recovery": ["race", "lost-reply"], "pilot_decisions": 3,
                    "store_decisions": 2,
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
