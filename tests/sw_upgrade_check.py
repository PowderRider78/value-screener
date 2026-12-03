"""Seeds a browser with the OLD (v8) site + service worker on a local server (/tmp/srv/current switches site dirs), then deploys the fixed site and checks the page upgrades itself, shows fresh data, and only says Offline when the network is cut. Dev-only; see git history for context."""
import tempfile,sys,json
from playwright.sync_api import sync_playwright
U="http://localhost:8899/"
def sw(pg): return pg.evaluate("navigator.serviceWorker.getRegistration().then(r=>r&&r.active&&r.active.scriptURL)")
with sync_playwright() as p:
    ctx=p.chromium.launch_persistent_context(tempfile.mkdtemp(),channel="chrome",headless=True)
    pg=ctx.new_page(); logs=[]; pg.on("console",lambda m:logs.append(m.text))
    def st(t): print(f"{t:38}", pg.inner_text("#updated"),"|",pg.inner_text("#netBadge"))
    # --- seed with OLD v8 site
    pg.goto(U); pg.wait_for_timeout(2500); pg.reload(); pg.wait_for_timeout(3000); st("OLD v8 (reproduce bug), online")
    print("  cache version:",pg.evaluate("caches.keys()"))
    open('/tmp/srv/current','w').write('/tmp/site_new')   # deploy fixed site + fresh data
    scenario=sys.argv[1]
    if scenario=="reload":
        pg.reload(); pg.wait_for_timeout(5000); pg.reload(); pg.wait_for_timeout(4000); st("after ONE+ normal reload(s)")
    elif scenario=="noreload":
        pg.evaluate("navigator.serviceWorker.getRegistration().then(r=>r.update())"); pg.wait_for_timeout(70000); st("old tab, no reload, +70s")
    print("  active SW:",sw(pg),"| caches:",pg.evaluate("caches.keys()"))
    # genuine offline still shown, then recovery
    ctx.set_offline(True); pg.evaluate("loadData()"); pg.wait_for_timeout(3000); st("network cut")
    ctx.set_offline(False); pg.evaluate("loadData()"); pg.wait_for_timeout(3000); st("network back")
