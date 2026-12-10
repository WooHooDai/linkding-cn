/**
 * 阅读进度的纯逻辑测试（node --test）。
 *
 * 覆盖 reading-progress-core.js 的判定逻辑：滚动指标、位置指纹、版本比较、
 * "值不值得提示"的条件组合，以及双标签页收敛模型。
 * 只测纯函数：不建 DOM、不发请求；端到端行为见 reading-progress.test.mjs。
 */
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  AT_END_PROGRESS,
  MIN_RESUME_SCROLL_TOP,
  formatProgressPercent,
  getScrollMetrics,
  isAtReadingEnd,
  isNewerVersion,
  isSamePosition,
  positionSignature,
  remoteJumpThreshold,
  shouldPromptRemoteProgress,
} from "./reading-progress-core.js";

function fakeScroller({ scrollTop, scrollHeight, clientHeight, clientWidth = 1200 }) {
  return { scrollTop, scrollHeight, clientHeight, clientWidth };
}

const T1 = "2026-12-10T10:00:00.000000+08:00";
const T2 = "2026-12-10T10:05:00.000000+08:00";
const T3 = "2026-12-10T10:10:00.000000+08:00";

function position(progress, scrollTop, extra = {}) {
  return {
    article_asset: 7,
    text_position_start: 1000,
    text_quote_exact: "the paragraph you were reading",
    text_quote_prefix: "",
    text_quote_suffix: "",
    element_selector: null,
    progress,
    scroll_top: scrollTop,
    ...extra,
  };
}

// ---------------------------------------------------------------- 滚动指标

test("getScrollMetrics 把滚动距离换算成比例", () => {
  const metrics = getScrollMetrics(
    fakeScroller({ scrollTop: 1500, scrollHeight: 5000, clientHeight: 1000 }),
  );
  assert.equal(metrics.progress, 1500 / 4000);
  assert.equal(metrics.scroll_top, 1500);
  assert.equal(metrics.scroll_height, 5000);
  assert.equal(metrics.client_height, 1000);
});

test("getScrollMetrics 到底部记为 1", () => {
  const metrics = getScrollMetrics(
    fakeScroller({ scrollTop: 4000, scrollHeight: 5000, clientHeight: 1000 }),
  );
  assert.equal(metrics.progress, 1);
});

test("内容装得下一屏时算读完", () => {
  const el = fakeScroller({ scrollTop: 0, scrollHeight: 800, clientHeight: 1000 });
  assert.equal(isAtReadingEnd(el), true);
  assert.equal(getScrollMetrics(el).progress, 1);
});

test("距底部 24px 以内算读完", () => {
  const el = fakeScroller({ scrollTop: 3985, scrollHeight: 5000, clientHeight: 1000 });
  assert.equal(isAtReadingEnd(el), true);
});

test("formatProgressPercent 小于 1% 保留一位小数", () => {
  assert.equal(formatProgressPercent(0.004), "0.4");
  assert.equal(formatProgressPercent(0.47), "47");
  assert.equal(formatProgressPercent(null), "0.0");
});

// ---------------------------------------------------------------- 位置指纹

test("位置指纹忽略服务端附加字段", () => {
  const local = position(0.47, 2350);
  const fromServer = { ...local, id: 12, date_modified: T2, base_date_modified: T1 };
  assert.equal(isSamePosition(local, fromServer), true);
});

test("位置指纹把 null 和空串视为同一处", () => {
  const a = position(0.5, 2000, { text_quote_prefix: null, element_selector: null });
  const b = position(0.5, 2000, { text_quote_prefix: "", element_selector: "" });
  assert.equal(isSamePosition(a, b), true);
});

test("位置指纹容忍浮点末位差异", () => {
  const a = position(0.3333333333, 1000);
  const b = position(0.333333, 1000);
  assert.equal(isSamePosition(a, b), true);
});

test("位置指纹把数字串和数字视为同一处", () => {
  const a = position(0.5, 2000, { article_asset: 7 });
  const b = position(0.5, 2000, { article_asset: "7" });
  assert.equal(isSamePosition(a, b), true);
});

test("scroll_top 差 1px 就算不同位置", () => {
  assert.equal(isSamePosition(position(0.5, 2000), position(0.5, 2001)), false);
});

test("跨布局同锚点但 scroll_top 不同视为不同位置", () => {
  const a = position(0.5, 2000);
  const b = position(0.5, 2600);
  assert.equal(isSamePosition(a, b), false);
});

test("任一侧为空时不认为同一处", () => {
  assert.equal(isSamePosition(null, position(0.5, 2000)), false);
  assert.equal(isSamePosition(position(0.5, 2000), null), false);
  assert.equal(positionSignature(null), null);
});

// ---------------------------------------------------------------- 版本

test("版本前进才为真", () => {
  assert.equal(isNewerVersion(T2, T1), true);
  assert.equal(isNewerVersion(T1, T2), false);
  assert.equal(isNewerVersion(T1, T1), false);
});

test("缺少基准时不猜", () => {
  assert.equal(isNewerVersion(T1, null), false);
  assert.equal(isNewerVersion(null, T1), false);
  assert.equal(isNewerVersion("not a date", T1), false);
});

// ---------------------------------------------------------------- 跳转阈值

test("阈值随视口高度变化，且有 100px 下限", () => {
  assert.equal(remoteJumpThreshold(1000), 250);
  assert.equal(remoteJumpThreshold(400), 100);
  assert.equal(remoteJumpThreshold(200), 100);
  assert.equal(remoteJumpThreshold(undefined), 100);
});

// ---------------------------------------------------------------- 是否提示

const basePromptOptions = {
  server: { ...position(0.69, 3450), date_modified: T2 },
  lastSent: position(0.47, 2350),
  isNewer: true,
  jumpDistance: 1100,
  viewportHeight: 1000,
  dismissedVersion: null,
};

const promptCases = [
  {
    name: "远端版本更新、位置确实更靠后、不是我写的 → 提示",
    options: {},
    expected: true,
  },
  {
    name: "版本没前进（服务端更旧或相同）→ 不提示",
    options: { isNewer: false },
    expected: false,
  },
  {
    name: "服务端这条就是我自己刚写的 → 不提示",
    options: {
      lastSent: { ...position(0.69, 3450), date_modified: T2 },
    },
    expected: false,
  },
  {
    name: "远端已读完 → 不提示",
    options: {
      server: { ...position(AT_END_PROGRESS, 3900), date_modified: T2 },
    },
    expected: false,
  },
  {
    name: "远端位置太靠前（未真正读起来）→ 不提示",
    options: {
      server: { ...position(0.05, MIN_RESUME_SCROLL_TOP - 1), date_modified: T2 },
    },
    expected: false,
  },
  {
    name: "跳过去看不出位移（差 249px / 1000px 视口）→ 不提示",
    options: { jumpDistance: 249 },
    expected: false,
  },
  {
    name: "位移正好等于阈值 → 提示",
    options: { jumpDistance: 250 },
    expected: true,
  },
  {
    name: "视口很矮时按 100px 兜底",
    options: { jumpDistance: 120, viewportHeight: 300 },
    expected: true,
  },
  {
    name: "位移算不出来 → 不提示",
    options: { jumpDistance: null },
    expected: false,
  },
  {
    name: "用户关掉了这一版提示 → 不提示",
    options: { dismissedVersion: T2 },
    expected: false,
  },
  {
    name: "用户关的是更早的版本，服务端又前进了 → 提示",
    options: { dismissedVersion: T1 },
    expected: true,
  },
  {
    name: "长文章：scroll_top 很大但只差 120px → 不提示",
    options: {
      server: { ...position(0.62, 60000), date_modified: T2 },
      lastSent: position(0.61, 59880),
      jumpDistance: 120,
      viewportHeight: 900,
    },
    expected: false,
  },
  {
    name: "没有服务端数据 → 不提示",
    options: { server: null },
    expected: false,
  },
];

for (const promptCase of promptCases) {
  test(`提示判定：${promptCase.name}`, () => {
    const options = { ...basePromptOptions, ...promptCase.options };
    assert.equal(shouldPromptRemoteProgress(options), promptCase.expected);
  });
}

// ---------------------------------------------------------------- 双标签收敛

/**
 * 两个标签页共用一行服务端记录时的模型校验：
 *  - 只有在"本地位置 ≠ 已确认位置"时才写服务端（以免用跳转前的位置覆盖）；
 *  - 采纳服务端位置后，本地基准同步更新，于是下一次不会重复写。
 * 结果：切 Tab 若干次后服务端位置不再变化，也不再产生提示。
 */
test("双标签来回切换会收敛：只提示一次，且不再互推写回", () => {
  const server = { ...position(0.69, 3450), date_modified: T2 };
  const tabs = [
    {
      name: "A",
      current: position(0.47, 2350),
      confirmed: { ...position(0.47, 2350), date_modified: T1 },
    },
    {
      name: "B",
      current: position(0.69, 3450),
      confirmed: { ...position(0.69, 3450), date_modified: T2 },
    },
  ];
  const viewportHeight = 1000;
  let serverWrites = 0;
  const prompts = [];

  for (let round = 0; round < 6; round += 1) {
    for (const tab of tabs) {
      // 切回来：先看服务端有没有更新的位置，再决定要不要写
      const jumpDistance = Math.abs((server.scroll_top || 0) - tab.current.scroll_top);
      const isNewer = isNewerVersion(server.date_modified, tab.confirmed.date_modified);
      if (
        shouldPromptRemoteProgress({
          server,
          lastSent: tab.confirmed,
          isNewer,
          jumpDistance,
          viewportHeight,
          dismissedVersion: null,
        })
      ) {
        prompts.push(`${tab.name}@${round}:${server.scroll_top}`);
      }

      // 采纳服务端位置（restore + capture，基准一起更新）
      tab.current = position(server.progress, server.scroll_top);
      tab.confirmed = { ...server };

      // capture()：位置与已确认位置相同 → 不写；不同 → 写回服务端
      if (!isSamePosition(tab.current, tab.confirmed)) {
        server.progress = tab.current.progress;
        server.scroll_top = tab.current.scroll_top;
        server.date_modified = T3;
        tab.confirmed = { ...server };
        serverWrites += 1;
      }
    }
  }

  assert.deepEqual(prompts, ["A@0:3450"], "只在第一次切回落后的标签页时提示一次");
  assert.equal(serverWrites, 0, "位置没变就不该写回服务端");
  assert.equal(server.scroll_top, 3450);
});

test("对齐服务端位置时基准同步更新，否则会把旧位置写回（回归）", () => {
  const server = { ...position(0.69, 3450), date_modified: T2 };
  const stale = { ...position(0.47, 2350), date_modified: T1 };

  // 只挪视口、不更新基准 → 认为"有变化"，会把 47% 写回，服务端被来回覆盖
  assert.equal(isSamePosition(position(server.progress, server.scroll_top), stale), false);
  // 基准一起更新 → 不再认为有变化
  assert.equal(isSamePosition(position(server.progress, server.scroll_top), server), true);
});
