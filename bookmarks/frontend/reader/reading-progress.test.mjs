/**
 * 阅读进度同步的场景测试（跨标签页 / 跨设备 / 冲突）。
 *
 *   node --test bookmarks/frontend/reader/reading-progress.test.mjs
 *
 * 只断言可观测行为：网络请求次数、服务端落库位置与版本、提示条、视口位置。
 * 同步模型内部怎么重构（节流窗口、状态机、判定顺序），只要行为契约不变，这些用例应继续通过。
 */
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  createEnv,
  createProgressServer,
  createStorage,
  flushMicrotasks,
} from "./reading-progress-test-env.mjs";

const DOC_HEIGHT = 10000;
const VIEWPORT = 1000;
const MAX_SCROLL = DOC_HEIGHT - VIEWPORT;

/** 一篇文章在 26% 处（2350 / 9000），与用例里的"另一处"形成 ~1100px 的位移 */
const SEED = {
  article_asset: 7,
  scroll_top: 2350,
  progress: 2350 / MAX_SCROLL,
  scroll_height: DOC_HEIGHT,
  client_width: 800,
  client_height: VIEWPORT,
};

const patchesOf = (server) => server.requests.filter((r) => r.kind === "PATCH");

/**
 * 点"继续阅读"，再过 1s。
 * 程序化跳转后会短暂忽略滚动事件（800ms），真人也是先看一眼再滚，
 * 这里把这段时间走过去，避免用例落在抑制窗口里。
 */
async function continueReading(env, tab) {
  await tab.clickResume("continue");
  await env.advance(1000);
}

function seededServer(record = SEED) {
  return createProgressServer({ record });
}

// ---------------------------------------------------------------- 打开与恢复

test("打开有进度的文章：显示恢复提示，只拉一次服务端，不写", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  assert.ok(tab.resumeToast(), "应显示恢复提示");
  assert.equal(server.count("GET"), 1);
  assert.equal(server.count("PATCH"), 0);
  assert.equal(server.count("BEACON"), 0);
});

test("从未读过的文章：不弹恢复提示，也不写服务端", async () => {
  const server = createProgressServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  assert.equal(tab.resumeToast(), null);
  assert.equal(server.count("PATCH"), 0);
});

test("已读完的文章：不弹恢复提示", async () => {
  const server = seededServer({
    scroll_top: 8800,
    progress: 0.99,
    scroll_height: DOC_HEIGHT,
    client_width: 800,
    client_height: VIEWPORT,
  });
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  assert.equal(tab.resumeToast(), null);
});

test("点继续阅读：位置本来就没变，不发写请求", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  await continueReading(env, tab);
  await env.advance(3000);

  assert.equal(tab.contentEl.scrollTop, 2350, "应回到上次位置");
  assert.equal(server.count("PATCH"), 0, "位置没变不该写");
  assert.equal(server.version, server.record.date_modified);
});

// ---------------------------------------------------------------- 保存节奏

test("滚动期间只写本地，停顿 2s 才写一次服务端，写入后清本地", async () => {
  const server = createProgressServer();
  const storage = createStorage();
  const env = await createEnv({ server, storage });
  const tab = await env.openTab({ id: "A" });

  await tab.scrollTo(1500);
  await env.advance(0);
  assert.ok(storage.getItem("ld:reader:progress"), "本地应已有备份（崩溃恢复用）");
  assert.equal(server.count("PATCH"), 0, "滚动中不该发网络");

  await env.advance(1900);
  assert.equal(server.count("PATCH"), 0, "还没停顿够 2s");

  await env.advance(200);
  assert.equal(server.count("PATCH"), 1);
  assert.equal(server.scrollTop, 1500);
  assert.equal(storage.getItem("ld:reader:progress"), null, "服务端确认后清本地");
});

test("连续停顿受 20s 节流：不会每次停手都写", async () => {
  const server = createProgressServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  await tab.scrollTo(1500);
  await env.advance(2100);
  assert.equal(server.count("PATCH"), 1);

  await tab.scrollTo(1700);
  await env.advance(3000);
  assert.equal(server.count("PATCH"), 1, "20s 内不重复写");

  await env.advance(18000);
  assert.equal(server.count("PATCH"), 2, "节流窗口过后补写");
  assert.equal(server.scrollTop, 1700);
});

test("切换标签页：位置没变不发 beacon，变了只发一次", async () => {
  const server = createProgressServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  await env.hideTab("A");
  assert.equal(server.count("BEACON"), 0, "没动过就不该发");

  await env.showTab("A");
  await tab.scrollTo(2600);
  await env.advance(200);
  assert.equal(server.count("PATCH"), 0, "还没到停顿时间");

  await env.hideTab("A");
  assert.equal(server.count("BEACON"), 1);
  assert.equal(server.scrollTop, 2600);
});

test("隐藏时挂起的定时保存不会额外再写一次", async () => {
  const server = createProgressServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });

  await tab.scrollTo(2600);
  await env.advance(1900);
  await env.hideTab("A"); // beacon 先落地
  await env.advance(5000); // 原本 2s 后的定时保存此时已过期
  assert.equal(server.count("BEACON"), 1);
  assert.equal(server.count("PATCH"), 0, "隐藏后不应再发 PATCH");
});

// ---------------------------------------------------------------- 双标签页

test("双标签页：A 前进后 B 收到提示，点前往不会把旧位置写回", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const a = await env.openTab({ id: "A" });
  const b = await env.openTab({ id: "B" });

  await env.switchTo("A");
  await continueReading(env, a);
  await env.switchTo("B");
  await continueReading(env, b);

  // A 继续读到 38%
  await env.switchTo("A");
  await a.scrollTo(3450);
  await env.advance(2100);
  assert.equal(server.scrollTop, 3450);
  const patchesAfterA = server.count("PATCH");
  const versionAfterA = server.version;

  // 切回 B：应提示，且不写
  await env.switchTo("B");
  assert.ok(b.hint(), "B 应看到另一处有更新的进度");
  assert.equal(server.count("PATCH"), patchesAfterA, "只是切回不该写");

  // B 点前往：视口跟上，但不产生新版本（否则 A 又会提示，来回震荡）
  await b.goTo();
  assert.equal(b.contentEl.scrollTop, 3450, "应跳到最新位置");
  assert.equal(server.count("PATCH"), patchesAfterA, "前往不该写回");
  assert.equal(server.version, versionAfterA, "版本不该前进");
});

test("双标签页：来回切换四次不再产生新版本、不再提示（用户复现场景）", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const a = await env.openTab({ id: "A" });
  const b = await env.openTab({ id: "B" });

  await env.switchTo("A");
  await continueReading(env, a);
  await env.switchTo("B");
  await continueReading(env, b);

  await env.switchTo("A");
  await a.scrollTo(3450);
  await env.advance(2100);
  await env.switchTo("B");
  await b.goTo();

  const patches = server.count("PATCH");
  const beacons = server.count("BEACON");
  const version = server.version;

  for (let round = 0; round < 4; round += 1) {
    await env.switchTo("A");
    assert.equal(a.hint(), null, `第 ${round} 次切回 A 不该再提示`);
    await env.switchTo("B");
    assert.equal(b.hint(), null, `第 ${round} 次切回 B 不该再提示`);
  }

  assert.equal(server.count("PATCH"), patches, "来回切换不该产生写");
  assert.equal(server.count("BEACON"), beacons, "位置没变不该发 beacon");
  assert.equal(server.version, version, "版本不该前进");
  assert.equal(server.scrollTop, 3450);
});

test("忽略提示：同一版本只提示一次，8s 后自动收起", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const a = await env.openTab({ id: "A" });
  const b = await env.openTab({ id: "B" });

  await env.switchTo("A");
  await continueReading(env, a);
  await env.switchTo("B");
  await continueReading(env, b);

  await env.switchTo("A");
  await a.scrollTo(3450);
  await env.advance(2100);

  await env.switchTo("B");
  assert.ok(b.hint());
  await env.advance(8000);
  assert.equal(b.hint(), null, "无人理会应自动收起");

  await env.switchTo("A");
  await env.switchTo("B");
  assert.equal(b.hint(), null, "同一版本不该反复打扰");

  // 另一处又前进了 → 新版本应重新提示
  server.externalWrite({ scroll_top: 6000, progress: 6000 / MAX_SCROLL });
  await env.switchTo("A");
  await env.switchTo("B");
  assert.ok(b.hint(), "新版本应再次提示");
});

test("点关闭：这一版不再提示，但下一版还会提示", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const a = await env.openTab({ id: "A" });
  const b = await env.openTab({ id: "B" });

  await env.switchTo("A");
  await continueReading(env, a);
  await env.switchTo("B");
  await continueReading(env, b);

  await env.switchTo("A");
  await a.scrollTo(3450);
  await env.advance(2100);

  await env.switchTo("B");
  assert.ok(b.hint());
  await b.dismiss();
  assert.equal(b.hint(), null);

  await env.switchTo("A");
  await env.switchTo("B");
  assert.equal(b.hint(), null, "关掉后同版本不再提示");
});

test("跳转后立刻切走：beacon 不会把跳转前的位置写回去（回归）", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  // 先读一段，让本机有"待确认的位置"
  await tab.scrollTo(2700);
  await env.advance(300);
  await env.hideTab("A");
  await env.showTab("A");
  assert.equal(tab.hint(), null, "自己刚写的位置不该提示");

  // 另一处前进到 4000，提示出现
  server.externalWrite({ scroll_top: 4000, progress: 4000 / MAX_SCROLL });
  await env.hideTab("A");
  await env.showTab("A");
  assert.ok(tab.hint());

  // 点前往跳到 4000，然后立刻切走（不给"下次滚动"纠正的机会）
  const beaconsBefore = server.count("BEACON");
  await tab.goTo();
  await env.hideTab("A");

  assert.equal(server.count("BEACON"), beaconsBefore, "位置已跟服务端一致，不该再发 beacon");
  assert.equal(server.scrollTop, 4000, "服务端位置不该被跳转前的旧位置覆盖");
});

test("跳转打断挂起的保存：写进去的必须是跳转后的位置（回归）", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  // 滚动后 2s 才会写服务端；在这 2s 内用户点了目录/高亮之类的跳转
  await tab.scrollTo(3000);
  await env.advance(500);
  tab.controller.restore({ ...SEED, scroll_top: 5000, progress: 5000 / MAX_SCROLL });
  assert.equal(tab.contentEl.scrollTop, 5000);

  await env.advance(3000);

  assert.equal(server.scrollTop, 5000, "挂起的保存必须写跳转后的位置");
});


// ---------------------------------------------------------------- 另一台设备

test("另一处写入后回到前台：提示但不覆盖本地未保存的位置", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  server.externalWrite({ scroll_top: 6000, progress: 6000 / MAX_SCROLL });
  const patches = server.count("PATCH");

  await env.hideTab("A");
  await env.showTab("A");

  assert.ok(tab.hint(), "应提示另一处有更新");
  assert.equal(server.count("PATCH"), patches, "只读同步，不该写");
  assert.equal(server.scrollTop, 6000, "服务端位置不该被本地覆盖");
});

test("自己发出去的 beacon：回到前台不提示", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  await tab.scrollTo(3000);
  await env.hideTab("A");
  assert.equal(server.count("BEACON"), 1);

  await env.showTab("A");
  assert.equal(tab.hint(), null, "beacon 是自己发的，不该提示自己");
  assert.equal(server.count("PATCH"), 0);
});

test("落点差不到 1/4 屏：不提示", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  // 只挪了 100px，视口顶部还是同一段文字
  server.externalWrite({ scroll_top: 2450, progress: 2450 / MAX_SCROLL });
  await env.hideTab("A");
  await env.showTab("A");

  assert.equal(tab.hint(), null);
});

test("别人的写导致 409：提示一次，并在节流后把本地进度补写成功", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  await tab.scrollTo(3450);
  await env.advance(2100);
  assert.equal(server.scrollTop, 3450);
  // 走完 20s 节流窗口，下一步的保存才不会被节流挡住
  await env.advance(20000);

  // 另一台设备抢先写了新位置
  server.externalWrite({ scroll_top: 6000, progress: 6000 / MAX_SCROLL });

  // 本地继续读到 4000 → 保存时 base 已过期 → 409
  await tab.scrollTo(4000);
  await env.advance(2100);

  const statuses = patchesOf(server).map((r) => r.status).filter(Boolean);
  assert.ok(statuses.includes(409), "应发生一次冲突");
  assert.ok(tab.hint(), "冲突且位置不同 → 应提示");

  // 换 base 后重试，本地进度最终落地
  await env.advance(21000);
  assert.equal(server.scrollTop, 4000, "本地进度最终应写成功");
});

test("服务端版本没前进时（只是重复写同位置）不提示", async () => {
  const server = seededServer();
  const env = await createEnv({ server });
  const tab = await env.openTab({ id: "A" });
  await continueReading(env, tab);

  const before = server.version;
  // 另一处写了和本机一模一样的位置：服务端 no-op，版本不变
  server.externalWrite({ scroll_top: 2350, progress: 2350 / MAX_SCROLL });
  assert.equal(server.version, before, "同位置不应推进版本");

  await env.hideTab("A");
  await env.showTab("A");
  assert.equal(tab.hint(), null, "版本没变就没什么可提示的");
});

// ---------------------------------------------------------------- 服务端契约自检

test("假服务端与后端契约一致：同 payload 不推进版本，改位置才推进", async () => {
  const server = seededServer();
  const first = server.version;
  const payload = {
    scroll_top: 3450,
    progress: 3450 / MAX_SCROLL,
    scroll_height: DOC_HEIGHT,
    client_width: 800,
    client_height: VIEWPORT,
  };

  const written = await server.handle("/api/bookmarks/5591/reading-progress/", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  assert.equal(written.status, 200);
  assert.notEqual(server.version, first);

  const second = server.version;
  const repeated = await server.handle("/api/bookmarks/5591/reading-progress/", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  assert.equal(repeated.status, 200);
  assert.equal(server.version, second, "同位置重复保存不应推进版本");
});
