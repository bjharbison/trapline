"""Synthetic endpoint privacy regression; every model request is intercepted."""
import sys
from playwright.sync_api import sync_playwright
from harness import PAGE, check, failures, route_vendor

REMOTE = "https://model.synthetic.invalid/v1/chat/completions"
OTHER = "https://other.synthetic.invalid/v1/chat/completions"
LOCAL = "http://localhost:11434/v1/chat/completions"
KEY = "synthetic-key-no-provider"
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS"}

with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context()
    seen = []
    requests = []
    def intercept(route):
        req = route.request
        if req.url.startswith("file:"):
            return route.continue_()
        seen.append((req.url, req.method, req.headers.get("authorization")))
        if req.method == "OPTIONS":
            return route.fulfill(status=204, headers=CORS)
        if req.url in (REMOTE, REMOTE.replace("/chat/completions", "/models"), LOCAL):
            return route.fulfill(status=307, headers={**CORS, "Location": OTHER})
        return route.abort()
    ctx.route("**/*", intercept)
    route_vendor(ctx)
    pg = ctx.new_page()
    pg.on('request', lambda req: requests.append(req.url))
    pg.goto(PAGE)
    pg.wait_for_function("typeof d3 !== 'undefined' && typeof nlp !== 'undefined'")
    pg.click("#pill-llm")
    accept = [False]
    prompts = []
    pg.on("dialog", lambda d: (prompts.append(d.message), d.accept() if accept[0] else d.dismiss()))
    for url, expected in [
        (LOCAL, "local"), ("http://127.255.0.1:9000/v1/chat/completions", "local"),
        ("http://[::1]:9000/v1/chat/completions", "local"),
        ("https://127.synthetic.invalid/v1/chat/completions", "custom"),
        ("https://sub.localhost/v1/chat/completions", "custom"),
        ("file://localhost/tmp/example", "custom"),
        ("https://user:pass@model.synthetic.invalid/v1/chat/completions", "custom"),
    ]:
        pg.fill("#llm-url", url)
        check(pg.evaluate("providerFromUrl", url) == expected, "classifies " + url)
    pg.fill("#llm-url", REMOTE)
    pg.fill("#llm-key", KEY)
    pg.check("#llm-key-keep")
    pg.fill("#llm-url", REMOTE.replace("/v1/", "/v2/"))
    check(pg.input_value("#llm-key") == KEY, "same-origin path preserves bound key")
    pg.fill("#llm-url", OTHER)
    check(pg.input_value("#llm-key") == "", "origin change clears key")
    check(pg.evaluate("sessionStorage.getItem('trapline_llm_key')") is None, "origin change forgets stored key")

    pg.fill("#llm-url", REMOTE)
    pg.fill("#llm-key", KEY)
    pg.dispatch_event("#llm-url", "change")
    pg.reload()
    pg.wait_for_function("typeof d3 !== 'undefined' && typeof nlp !== 'undefined'")
    pg.click("#pill-llm")
    check(pg.input_value("#llm-key") == KEY, "same origin reload restores opted-in key")
    pg.evaluate("(u) => localStorage.setItem('trapline_llm_url', u)", OTHER)
    pg.reload()
    pg.wait_for_function("typeof d3 !== 'undefined' && typeof nlp !== 'undefined'")
    pg.click("#pill-llm")
    check(pg.input_value("#llm-key") == "", "changed stored origin cannot restore old key")
    pg.evaluate("sessionStorage.setItem('trapline_llm_key', 'legacy-unbound-key')")
    pg.reload()
    pg.wait_for_function("typeof d3 !== 'undefined' && typeof nlp !== 'undefined'")
    pg.click("#pill-llm")
    check(pg.input_value("#llm-key") == "", "legacy unbound key discarded")

    pg.fill("#llm-url", REMOTE)
    pg.fill("#llm-model", "synthetic")
    pg.fill("#llm-key", KEY)
    pg.fill("#text-input", "Synthetic Alice met Synthetic Bob in a fictional city. " * 10)
    seen.clear()
    pg.click("#btn-test")
    pg.wait_for_function("!document.getElementById('btn-test').disabled")
    check(not seen and prompts and REMOTE.split('/v1')[0] in prompts[-1], "declined test sends nothing")
    pg.click("#btn-models")
    pg.wait_for_function("document.getElementById('conn-status').textContent.includes('cancelled')")
    pg.click("#btn-analyse")
    pg.wait_for_function("!document.getElementById('btn-analyse').disabled")
    check(not seen and len(prompts) >= 3, "declined list and analysis send nothing")

    accept[0] = True
    seen.clear()
    pg.click("#btn-test")
    pg.wait_for_function("!document.getElementById('btn-test').disabled")
    check(any(u == REMOTE and m == "POST" for u, m, _ in seen), "approved request reaches mock origin")
    check(all(u != OTHER for u, _, _ in seen), "307 redirect never reaches second origin")
    check(any(a == "Bearer " + KEY for _, _, a in seen), "credential reaches only its bound origin")
    seen.clear()
    pg.click("#btn-models")
    pg.wait_for_function("document.getElementById('conn-status').textContent.startswith('✗')")
    check(any(u.endswith("/models") and m == "GET" for u, m, _ in seen), "approved list reaches mock origin")
    check(all(u != OTHER for u, _, _ in seen), "list redirect blocked")
    seen.clear()
    pg.click("#btn-analyse")
    pg.wait_for_function("!document.getElementById('btn-analyse').disabled")
    check(any(u == REMOTE and m == "POST" for u, m, _ in seen), "approved analysis reaches mock origin")
    check(all(u != OTHER for u, _, _ in seen), "analysis redirect blocked")
    seen.clear()
    pg.fill("#llm-url", LOCAL)
    pg.click("#btn-test")
    pg.wait_for_function("!document.getElementById('btn-test').disabled")
    check(any(u == LOCAL and m == "POST" and not a for u, m, a in seen), "local request has no previous key")
    check(all(u != OTHER for u, _, _ in seen), "local redirect blocked")
    check(OTHER not in requests, "browser never issued a redirected request")
    ctx.close()
    browser.close()

sys.exit(1 if failures() else 0)
