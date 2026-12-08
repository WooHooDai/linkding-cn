import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { parseHTML } from "linkedom";

import { refreshSidebarCounts } from "./sidebar-refresh.js";

let currentWindow;
let currentDocument;
let originalWindow;
let originalDocument;
let originalCss;
let originalCustomEvent;

function installDom(body) {
  const { window } = parseHTML(`<html><body>${body}</body></html>`);
  currentWindow = window;
  currentDocument = window.document;
  globalThis.window = window;
  globalThis.document = window.document;
  globalThis.CustomEvent = window.CustomEvent;
}

beforeEach(() => {
  originalWindow = globalThis.window;
  originalDocument = globalThis.document;
  originalCss = globalThis.CSS;
  originalCustomEvent = globalThis.CustomEvent;
  globalThis.CSS = { escape: (value) => value };
});

afterEach(() => {
  globalThis.window = originalWindow;
  globalThis.document = originalDocument;
  globalThis.CSS = originalCss;
  globalThis.CustomEvent = originalCustomEvent;
});

test("refreshSidebarCounts 用当前筛选条件刷新各模块计数", async () => {
  installDom(`
    <div data-ctx="active"></div>
    <aside class="sidebar">
      <div data-sidebar-module="bundles">
        <span class="count" id="bundle-total-1">5</span>
      </div>
      <div data-sidebar-module="tags">
        <div id="tag-cloud-container"><span class="count">9</span></div>
      </div>
    </aside>
  `);
  currentWindow.location = { search: "?q=song&unread=yes&page=2&layout=table" };

  let requestedUrl;
  globalThis.fetch = async (url) => {
    requestedUrl = url;
    return new Response(
      `<div data-sidebar-module="bundles">
         <span class="count" id="bundle-total-1">2</span>
       </div>
       <div data-sidebar-module="tags">
         <div id="tag-cloud-container"><span class="count">3</span></div>
       </div>`,
      { status: 200 },
    );
  };

  assert.equal(await refreshSidebarCounts(), true);

  const params = new URLSearchParams(requestedUrl.split("?")[1]);
  assert.equal(params.get("q"), "song");
  assert.equal(params.get("unread"), "yes");
  assert.equal(params.get("ctx"), "active");
  assert.equal(params.get("modules"), "bundles,tags");
  // 分页与布局不是筛选条件，不该带进计数请求
  assert.equal(params.has("page"), false);
  assert.equal(params.has("layout"), false);

  // 过滤器树只换计数，节点与展开状态留给本地行为
  assert.equal(
    currentDocument.querySelector("#bundle-total-1").textContent,
    "2",
  );
  // 标签云整块换成服务端按当前条件重算的版本
  assert.equal(
    currentDocument.querySelector("#tag-cloud-container .count").textContent,
    "3",
  );
});

test("refreshSidebarCounts 跳过还没加载的懒侧边栏", async () => {
  installDom(`
    <aside class="sidebar">
      <div data-sidebar-lazy-placeholder></div>
    </aside>
  `);
  currentWindow.location = { search: "?q=song" };

  let called = false;
  globalThis.fetch = async () => {
    called = true;
    return new Response("");
  };

  assert.equal(await refreshSidebarCounts(), false);
  assert.equal(called, false);
});
