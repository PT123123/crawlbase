import json, subprocess, sys

JS = r"""
(async () => {
  const urls = [...new Set(
    Array.from(document.querySelectorAll('script[src]')).map(s => s.src)
      .concat(performance.getEntriesByType('resource').map(e => e.name))
      .filter(u => /\.js(\?|$)/.test(u))
  )];
  const needles = ['lastOrderTime', 'mttouch', 'orderlist', 'order/list', 'categoryId', 'loadMore', 'moreOrder'];
  const out = [];
  for (const u of urls) {
    let t;
    try { t = await (await fetch(u)).text(); } catch (e) { continue; }
    const ctx = {};
    for (const n of needles) {
      const idxs = [];
      let i = t.indexOf(n);
      while (i > -1 && idxs.length < 4) { idxs.push(i); i = t.indexOf(n, i + 1); }
      if (idxs.length) ctx[n] = idxs.map(k => t.slice(Math.max(0, k - 90), k + 130).replace(/\s+/g, ' '));
    }
    out.push({u: u.split('/').pop(), bytes: t.length, ctx});
  }
  return JSON.stringify(out);
})()
"""

req = {"tier": 2, "action": "eval", "params": {"await_promise": True, "expression": JS}}
p = subprocess.run(["./.venv/Scripts/python.exe", "tier2_real_browser_cdp/cli.py", "--request", "-"],
                   input=json.dumps(req), capture_output=True, text=True, encoding="utf-8", errors="replace")
d = json.loads(p.stdout)
r = d.get("data", {}).get("result")
if not isinstance(r, str):
    print(json.dumps(d, ensure_ascii=False)[:1500]); sys.exit(1)
for e in json.loads(r):
    if not e["ctx"]:
        continue
    print("=== %s (%d bytes)" % (e["u"], e["bytes"]))
    for k, v in e["ctx"].items():
        print("  [%s]" % k)
        for s in v[:2]:
            print("    ", s[:230])
