/**
 * 第四档的 Node 侧执行器：常驻 Puppeteer 进程。
 *
 * 协议：stdin 一行一个 JSON 请求，stdout 一行一个 JSON 响应。
 *   -> {"id":1,"op":"goto","args":{"url":"https://example.com"}}
 *   <- {"id":1,"ok":true,"result":{"url":"...","status":200}}
 *
 * 为什么要常驻而不是每次重启：
 *   启动一次 Node + Chromium 要 1~3 秒，批量抓取时这个开销会吃掉全部收益。
 *   常驻之后每个操作都是毫秒级往返。
 *
 * 设计取舍：第四档**不藏**任何东西 —— 不带 stealth 插件、不改 navigator.webdriver。
 *   它服务的是反爬弱的站点；要伪装请用第三档。
 */

const readline = require("readline");

let puppeteer = null;
let browser = null;
let page = null;
let pageErrors = [];

function requirePuppeteer() {
  if (puppeteer) return puppeteer;
  try {
    puppeteer = require("puppeteer");
  } catch (e) {
    const err = new Error(
      "puppeteer 未安装。请在 tier4_standard_automation/node 下执行：\n" +
        "  npm install --registry=https://registry.npmmirror.com\n" +
        "原始错误：" + e.message
    );
    err.code = "MISSING_DEPENDENCY";
    throw err;
  }
  return puppeteer;
}

function requirePage() {
  if (!page) {
    const err = new Error("还没有活动的页面，请先调用 launch");
    err.code = "SESSION_NOT_FOUND";
    throw err;
  }
  return page;
}

function normalizeWaitUntil(w) {
  return ["load", "domcontentloaded", "networkidle0", "networkidle2", "commit"].includes(w)
    ? w
    : "load";
}

const handlers = {
  async ping() {
    return { pong: true, puppeteer: (() => {
      try { return require("puppeteer/package.json").version; } catch (e) { return null; }
    })() };
  },

  async launch(args = {}) {
    const p = requirePuppeteer();
    if (browser) {
      return { reused: true, version: await browser.version() };
    }
    const opts = {
      headless: args.headless === false ? false : "new",
      defaultViewport: args.viewport || { width: 1280, height: 800 },
      args: ["--no-first-run", "--no-default-browser-check", ...(args.args || [])],
    };
    if (args.executablePath) opts.executablePath = args.executablePath;
    if (args.userDataDir) opts.userDataDir = args.userDataDir;
    if (args.proxy) {
      const server = typeof args.proxy === "string" ? args.proxy : args.proxy.server;
      if (server) opts.args.push(`--proxy-server=${server}`);
    }

    browser = await p.launch(opts);
    page = await browser.newPage();
    pageErrors = [];
    page.on("pageerror", (e) => pageErrors.push(String(e && e.message ? e.message : e)));
    const pages = await browser.pages();
    if (pages.length && pages[0] !== page) {
      // 保留 puppeteer 自动打开的 about:blank 作为工作页
    }
    return { reused: false, version: await browser.version() };
  },

  async newPage(args = {}) {
    requirePuppeteer();
    if (!browser) throw new Error("先 launch");
    page = await browser.newPage();
    if (args.url && args.url !== "about:blank") {
      await page.goto(args.url, { waitUntil: "load", timeout: 60000 });
    }
    return { ok: true, url: page.url() };
  },

  async goto(args = {}) {
    const pg = requirePage();
    const resp = await pg.goto(args.url, {
      waitUntil: normalizeWaitUntil(args.waitUntil),
      timeout: args.timeout || 60000,
    });
    return {
      url: pg.url(),
      status: resp ? resp.status() : null,
      title: await pg.title(),
    };
  },

  async content(args = {}) {
    const pg = requirePage();
    if (args.selector) {
      const el = await pg.$(args.selector);
      if (!el) {
        const err = new Error(`找不到元素 ${args.selector}`);
        err.code = "TARGET_NOT_FOUND";
        throw err;
      }
      return args.outer === false
        ? await el.evaluate((n) => n.innerHTML)
        : await el.evaluate((n) => n.outerHTML);
    }
    return await pg.content();
  },

  async eval(args = {}) {
    const pg = requirePage();
    return await pg.evaluate(args.expression);
  },

  async screenshot(args = {}) {
    const pg = requirePage();
    const type = args.type === "jpeg" ? "jpeg" : "png";
    if (args.selector) {
      const el = await pg.$(args.selector);
      if (!el) {
        const err = new Error(`找不到元素 ${args.selector}`);
        err.code = "TARGET_NOT_FOUND";
        throw err;
      }
      const buf = await el.screenshot({ type });
      return { data: buf.toString("base64") };
    }
    const buf = await pg.screenshot({ fullPage: !!args.fullPage, type });
    return { data: buf.toString("base64") };
  },

  async click(args = {}) {
    const pg = requirePage();
    if (args.selector) {
      await pg.click(args.selector, {
        button: args.button || "left",
        clickCount: args.clickCount || 1,
        timeout: args.timeout || 30000,
      });
      return { ok: true, selector: args.selector };
    }
    throw new Error("click 需要 selector");
  },

  async mouseClick(args = {}) {
    const pg = requirePage();
    await pg.mouse.click(args.x, args.y, {
      button: args.button || "left",
      clickCount: args.clickCount || 1,
    });
    return { ok: true, at: [args.x, args.y] };
  },

  async type(args = {}) {
    const pg = requirePage();
    await pg.type(args.selector, args.text || "", { delay: args.delay || 0 });
    return { ok: true, chars: (args.text || "").length };
  },

  async keyboardType(args = {}) {
    const pg = requirePage();
    await pg.keyboard.type(args.text || "", { delay: args.delay || 0 });
    return { ok: true, chars: (args.text || "").length };
  },

  async press(args = {}) {
    const pg = requirePage();
    await pg.keyboard.press(args.keys);
    return { ok: true, combo: args.keys };
  },

  async scroll(args = {}) {
    const pg = requirePage();
    if (args.selector) {
      await pg.$eval(
        args.selector,
        (el, d) => el.scrollBy(d[0], d[1]),
        [args.deltaX || 0, args.deltaY || 0]
      );
      return { ok: true, mode: "element" };
    }
    await pg.mouse.wheel({ deltaX: args.deltaX || 0, deltaY: args.deltaY || 0 });
    return { ok: true, mode: "wheel" };
  },

  async waitForSelector(args = {}) {
    const pg = requirePage();
    await pg.waitForSelector(args.selector, {
      timeout: args.timeout || 15000,
      state: args.state || "visible",
    });
    return { found: true, selector: args.selector };
  },

  async waitForFunction(args = {}) {
    const pg = requirePage();
    try {
      const handle = await pg.waitForFunction(`() => (${args.expression})`, {
        timeout: args.timeout || 15000,
      });
      return await handle.jsonValue();
    } catch (e) {
      return null;
    }
  },

  async cookies() {
    const pg = requirePage();
    return await pg.cookies();
  },

  async setCookies(args = {}) {
    const pg = requirePage();
    const list = args.cookies || [];
    await pg.setCookie(...list);
    return list.length;
  },

  async pdf(args = {}) {
    const pg = requirePage();
    const buf = await pg.pdf({
      landscape: !!args.landscape,
      printBackground: true,
      format: "A4",
    });
    return { data: buf.toString("base64") };
  },

  async frames() {
    const pg = requirePage();
    return pg.frames().map((f) => ({ url: f.url(), name: f.name() }));
  },

  async targets() {
    if (!browser) return [];
    const pages = await browser.pages();
    const out = [];
    for (const p of pages) {
      out.push({ id: "page", type: "page", title: await p.title().catch(() => ""), url: p.url() });
    }
    return out;
  },

  async viewport(args = {}) {
    const pg = requirePage();
    await pg.setViewport({
      width: args.width || 1280,
      height: args.height || 800,
      deviceScaleFactor: args.deviceScaleFactor || 1,
    });
    return { ok: true, width: args.width, height: args.height };
  },

  async pageErrors() {
    return { errors: pageErrors };
  },

  async close() {
    if (browser) {
      await browser.close().catch(() => {});
      browser = null;
      page = null;
    }
    return { closed: true };
  },
};

function respond(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

async function handle(req) {
  const { id, op, args } = req;
  const fn = handlers[op];
  if (!fn) {
    respond({ id, ok: false, error: `未知操作 ${op}`, code: "BAD_REQUEST" });
    return;
  }
  try {
    const result = await fn(args || {});
    respond({ id, ok: true, result });
  } catch (e) {
    respond({
      id,
      ok: false,
      error: e && e.message ? e.message : String(e),
      code: e && e.code ? e.code : "RUNTIME_ERROR",
    });
  }
}

const rl = readline.createInterface({ input: process.stdin, terminal: false });
rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let req;
  try {
    req = JSON.parse(trimmed);
  } catch (e) {
    respond({ id: null, ok: false, error: `请求不是合法 JSON：${e.message}`, code: "INVALID_JSON" });
    return;
  }
  handle(req);
});

rl.on("close", async () => {
  if (browser) {
    await browser.close().catch(() => {});
  }
  process.exit(0);
});

// 启动即报到，Python 侧用 ping 确认 handshake
respond({ id: 0, ok: true, result: { ready: true, pid: process.pid } });
