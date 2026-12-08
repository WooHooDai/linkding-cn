// 搜索查询的切词与重组。切分规则对齐后端 services/search_query_parser.py：
// 这里只负责把一个完整查询拆成可单独操作的片段，语义解析仍然只由后端做。

// 字段名与关键词没有第二份清单：后端 search_syntax.py 定义一次，
// head.html 注入 ld-search-syntax，这里读到什么就用什么。
// 注入缺失时退化为「没有任何字段」——此时 domain:x 会被当成普通词，
// 只是胶囊不再切分，不会改变查询字符串本身。
const SYNTAX_ELEMENT_ID = "ld-search-syntax";
let syntaxCache = null;

export function searchSyntax() {
  if (syntaxCache) return syntaxCache;
  let payload = null;
  try {
    const element = document.getElementById(SYNTAX_ELEMENT_ID);
    if (element?.textContent) payload = JSON.parse(element.textContent);
  } catch {
    payload = null;
  }
  syntaxCache = {
    fields: Array.isArray(payload?.fields) ? payload.fields : [],
    keywords: Array.isArray(payload?.keywords) ? payload.keywords : [],
    presence: Array.isArray(payload?.presence) ? payload.presence : [],
  };
  // 切词时每个词都要过一遍字段名，名字数组只算一次
  syntaxCache.fieldNames = syntaxCache.fields.map((field) => field.name);
  syntaxCache.keywordNames = syntaxCache.keywords.map((keyword) => keyword.name);
  syntaxCache.presenceNames = syntaxCache.presence.map((item) => item.name);
  return syntaxCache;
}

export function fieldNames() {
  return searchSyntax().fieldNames;
}

export function keywordNames() {
  return searchSyntax().keywordNames;
}

export function presenceFields() {
  return searchSyntax().presence;
}

export function presenceNames() {
  return searchSyntax().presenceNames;
}

// `+tag` / `-favicon`：符号只在词首生效，`a+b` 里的加号不算
export function isPresenceCommand(word) {
  if (!word || (word[0] !== "+" && word[0] !== "-")) return false;
  const name = word.slice(1);
  return presenceNames().includes(name) || (name === "" && word.length === 1);
}

/**
 * `+`/`-` 之后的候选匹配。候选总共十来条，前缀定位就够，不必做子串匹配：
 * 名字与译名都只认 `startsWith`，`+a` 不会因为某个译名里夹着 a 就被挑出来。
 * 返回 { sign, needle, matches }；词首不是符号时返回 null，表示这不是存在性上下文。
 */
export function matchPresenceFields(word) {
  const sign = word?.[0];
  if (sign !== "+" && sign !== "-") return null;

  const needle = word.slice(1).toLowerCase();
  const matches = presenceFields().filter(
    (item) =>
      !needle ||
      item.name.startsWith(needle) ||
      String(item.label).toLowerCase().startsWith(needle),
  );
  return { sign, needle, matches };
}

// 普通词与字段值的断点，和后端 read_term 的停止字符一致
const TERM_STOP = "()\"'#!";
const TAG_STOP = "()\"'";
const ESCAPABLE = "()\"'#!\\";
const OPERATORS = new Set(["and", "or", "not"]);

// 全角符号在中文输入法下很容易打出来：识别时一律当半角，定型后写半角，
// 查询串里不留下两个长得一样的符号
const FULLWIDTH_OPERATORS = {
  "＃": "#",
  "＋": "+",
  "－": "-",
  "！": "!",
  "～": "~",
};

function normalizeOperators(text) {
  return text.replace(
    /[＃＋－！～]/g,
    (char) => FULLWIDTH_OPERATORS[char] || char,
  );
}

function isSpace(char) {
  return /\s/.test(char);
}

function readQuoted(text, start) {
  const quote = text[start];
  let index = start + 1;
  let value = quote;

  while (index < text.length) {
    const char = text[index];
    if (char === "\\" && index + 1 < text.length) {
      value += char + text[index + 1];
      index += 2;
      continue;
    }
    value += char;
    index += 1;
    if (char === quote) return { text: value, end: index, closed: true };
  }

  return { text: value, end: index, closed: false };
}

function readPlain(text, start, stopChars) {
  let index = start;
  let value = "";

  while (index < text.length) {
    const char = text[index];
    if (isSpace(char) || stopChars.includes(char)) break;
    if (char === "\\" && index + 1 < text.length && ESCAPABLE.includes(text[index + 1])) {
      value += char + text[index + 1];
      index += 2;
      continue;
    }
    value += char;
    index += 1;
  }

  return { text: value, end: index };
}

// field:(...) 里是一整段字面值，允许空格和转义的括号，不按布尔分组切
function readParenthesized(text, start) {
  let index = start;
  let depth = 0;
  let value = "";

  while (index < text.length) {
    const char = text[index];

    if (char === "\\" && index + 1 < text.length && "()\\".includes(text[index + 1])) {
      value += text[index + 1];
      index += 2;
      continue;
    }

    if (char === "(") {
      depth += 1;
      index += 1;
      if (depth > 1) value += char;
      continue;
    }

    if (char === ")") {
      depth -= 1;
      index += 1;
      if (depth === 0) return { value, end: index, closed: true };
      value += char;
      continue;
    }

    value += char;
    index += 1;
  }

  return { value, end: index, closed: false };
}

// 字段名区分大小写：后端是 startswith("author:")，Author: 只是普通词
function tryReadField(text, start) {
  for (const name of fieldNames()) {
    const prefix = `${name}:`;
    if (!text.startsWith(prefix, start)) continue;

    const valueStart = start + prefix.length;
    if (valueStart >= text.length) return null;

    const quote = text[valueStart];
    if (quote === '"' || quote === "'") {
      const quoted = readQuoted(text, valueStart);
      // 空引号在 Python 里退回普通词处理，这里保持一致
      if (quoted.text.length <= 2) return null;
      return {
        type: "field",
        text: text.slice(start, quoted.end),
        start,
        end: quoted.end,
        complete: quoted.closed || quoted.end < text.length,
      };
    }

    const plain = readPlain(text, valueStart, TERM_STOP);

    // field:(...) 与新引擎一致：括号里整段是字段值
    if (!plain.text && text[valueStart] === "(") {
      const group = readParenthesized(text, valueStart);
      if (!group.closed || !group.value.trim()) return null;
      return {
        type: "field",
        text: text.slice(start, group.end),
        start,
        end: group.end,
        complete: group.end < text.length,
      };
    }

    if (!plain.text) return null;
    return {
      type: "field",
      text: text.slice(start, plain.end),
      start,
      end: plain.end,
      complete: plain.end < text.length,
    };
  }

  return null;
}

/**
 * 把查询切成片段。片段末尾没有空白时 complete 为 false——用户可能还在打。
 */
export function tokenizeQuery(text) {
  const tokens = [];
  // 全角符号折成半角只换来可读性，字符数不变，token 的 start/end 仍对应原文
  const source = normalizeOperators(text);
  const length = source.length;
  let index = 0;

  while (index < length) {
    if (isSpace(source[index])) {
      index += 1;
      continue;
    }

    const start = index;
    const char = source[index];

    if (char === "(" || char === ")") {
      index += 1;
      tokens.push({ type: "paren", text: char, start, end: index, complete: true });
      continue;
    }

    if (char === '"' || char === "'") {
      const quoted = readQuoted(source, start);
      index = quoted.end;
      tokens.push({
        type: "phrase",
        text: quoted.text,
        start,
        end: index,
        complete: quoted.closed || index < length,
        closed: quoted.closed,
      });
      continue;
    }

    if (char === "+" || char === "-") {
      const rest = readPlain(source, start + 1, TAG_STOP);
      // 只有已知维度才算条件；拼错的名字、`-1` 这类普通词仍走下面的 term 分支
      if (rest.text && presenceNames().includes(rest.text)) {
        index = rest.end;
        tokens.push({
          type: "presence",
          text: source.slice(start, index),
          start,
          end: index,
          complete: index < length,
        });
        continue;
      }
    }

    if (char === "#" || char === "!") {
      const rest = readPlain(source, start + 1, TAG_STOP);
      index = rest.end;
      if (rest.text) {
        tokens.push({
          type: char === "#" ? "tag" : "keyword",
          text: source.slice(start, index),
          start,
          end: index,
          complete: index < length,
        });
      }
      continue;
    }

    const field = tryReadField(source, start);
    if (field) {
      tokens.push(field);
      index = field.end;
      continue;
    }

    const rest = readPlain(source, start, TERM_STOP);
    index = rest.end;
    if (!rest.text) {
      // 理论上不会走到；兜底推进一格，避免死循环
      index = start + 1;
      continue;
    }

    const isOperator = OPERATORS.has(rest.text.toLowerCase());
    tokens.push({
      type: isOperator ? "operator" : "term",
      text: rest.text,
      start,
      end: index,
      complete: index < length,
    });
  }

  return tokens;
}

/**
 * 过滤器名字的归一化键：与后端 `name_key` 一样按大小写不敏感判重。
 */
export function bundleNameKey(name) {
  return String(name || "").trim().toLocaleLowerCase();
}

/**
 * 出现不止一次的名字。重名跨父级存在，`软件` 可能在 `工作/软件` 和
 * `生活/软件` 下各有一个；只要命中这个集合，界面就必须显示完整路径。
 */
export function duplicateBundleNames(bundles = []) {
  const counts = new Map();
  for (const bundle of bundles) {
    const key = bundleNameKey(bundle?.name);
    if (!key) continue;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return new Set(
    [...counts.entries()]
      .filter(([, count]) => count > 1)
      .map(([key]) => key),
  );
}

/**
 * 胶囊上该写的名字：重名给完整路径，唯一给短名。底层路径始终另存，
 * 将来树里新增同名节点时，重新渲染就会自动从短名切换到完整路径。
 */
export function bundleDisplayName(bundle, duplicates) {
  if (!bundle) return "";
  if (duplicates?.has(bundleNameKey(bundle.name))) {
    return bundle.path || bundle.name;
  }
  return bundle.name;
}

/**
 * `~名字` / `～名字` 选过滤器：完整路径永远认；短名只在全树唯一时认。
 * 重名短名返回 `ambiguous: true`，由调用方提示用户选候选或写完整路径，
 * 不能像以前那样按树序静默取第一个。
 */
export function resolveBundleWord(word, bundles = []) {
  const match = /^(?:~|～)(\S.*)$/.exec(word || "");
  if (!match) return { bundle: null, ambiguous: false, name: "", matches: [] };

  const name = match[1];
  const key = bundleNameKey(name);
  const pathMatch = bundles.find(
    (bundle) => bundleNameKey(bundle.path || bundle.name) === key,
  );
  if (pathMatch) {
    return { bundle: pathMatch, ambiguous: false, name, matches: [pathMatch] };
  }

  const nameMatches = bundles.filter(
    (bundle) => bundleNameKey(bundle.name) === key,
  );
  if (nameMatches.length === 1) {
    return {
      bundle: nameMatches[0],
      ambiguous: false,
      name,
      matches: nameMatches,
    };
  }
  return {
    bundle: null,
    ambiguous: nameMatches.length > 1,
    name,
    matches: nameMatches,
  };
}

export function matchBundleWord(word, bundles = []) {
  return resolveBundleWord(word, bundles).bundle;
}

/**
 * 光标是否停在一句还没闭合的引号短语里（短语还在打，后面还会接着长）。
 * 和下面的 phraseBoundsAt 不同：这里看的是插入位置，含短语末尾。
 */
export function openPhraseAt(text, index) {
  return (
    tokenizeQuery(text).find(
      (token) =>
        token.type === "phrase" &&
        !token.closed &&
        token.start < index &&
        index <= token.end,
    ) ?? null
  );
}

/**
 * 落在引号短语内部的字符下标 → 该短语的 { start, end }，否则 null。
 * 定型只能切在 token 边界上：切在短语中间会把一句短语撕成几个条件。
 */
export function phraseBoundsAt(text, index) {
  const token = tokenizeQuery(text).find(
    (item) => item.type === "phrase" && item.start < index && index < item.end,
  );
  return token ? { start: token.start, end: token.end } : null;
}

/**
 * 粘贴进来的整段文字若全是普通词（不含 # !、字段、括号、逻辑符这类语法），
 * 就整条当短语。从浏览器标签页或分享文案里复制标题是最常见的粘贴场景，
 * 那种标题只有用引号表达式才是原意，拆成几个 AND 词反而搜不到。
 */
export function quotePhrase(text) {
  const tokens = tokenizeQuery(text);
  if (tokens.length < 2 || tokens.some((token) => token.type !== "term")) {
    return text;
  }
  // 全是普通词说明没有引号可冲突，但反斜杠会被后端当转义读，只能原样保留
  if (text.includes("\\")) return text;
  return `"${text}"`;
}

function endsOperand(token) {
  if (!token) return false;
  if (token.type === "paren") return token.text === ")";
  return token.type !== "operator";
}

// not 可以出现在句首或操作数之后，and/or 必须夹在两个操作数之间
function isPlainOperator(token) {
  return token.type === "operator" && token.text.toLowerCase() !== "not";
}

function startsOperand(token) {
  if (!token) return false;
  if (token.type === "paren") return token.text === "(";
  if (token.type === "operator") return token.text.toLowerCase() === "not";
  return true;
}

/**
 * 算出真正生效的片段。
 *
 * off 是用户主动关掉的；dropped 是关掉之后结构不成立被连带丢弃的
 * （比如删掉 `a and b` 里的 b，and 就悬空了）。dropped 不写进 token，
 * 所以用户恢复 b 时 and 会自动回来。
 */
export function resolveTokens(tokens) {
  const active = tokens.filter((token) => !token.off);
  const droppedIndexes = new Set();

  // 括号配对：多余的右括号和没闭合的左括号都不参与查询
  const openStack = [];
  active.forEach((token, index) => {
    if (token.type !== "paren") return;
    if (token.text === "(") {
      openStack.push(index);
    } else if (openStack.length) {
      openStack.pop();
    } else {
      droppedIndexes.add(index);
    }
  });
  openStack.forEach((index) => droppedIndexes.add(index));

  // 丢一个操作符可能让邻居也悬空（`#a or or #b`），判定到不动为止
  let changed = true;
  while (changed) {
    changed = false;

    // 正向：and/or 左边得是一个完整的操作数
    const accepted = [];
    active.forEach((token, index) => {
      if (droppedIndexes.has(index)) return;
      if (isPlainOperator(token) && !endsOperand(active[accepted[accepted.length - 1]])) {
        droppedIndexes.add(index);
        changed = true;
        return;
      }
      accepted.push(index);
    });

    // 尾部悬空的操作符往回删
    while (accepted.length) {
      const token = active[accepted[accepted.length - 1]];
      if (token.type !== "operator") break;
      droppedIndexes.add(accepted.pop());
      changed = true;
    }

    // 反向：操作符右边得能起一个操作数（`#a or )` 里的 or 就是这么掉的）
    const reversed = [];
    for (let index = active.length - 1; index >= 0; index--) {
      if (droppedIndexes.has(index)) continue;
      const token = active[index];
      if (
        token.type === "operator" &&
        !startsOperand(active[reversed[reversed.length - 1]])
      ) {
        droppedIndexes.add(index);
        changed = true;
        continue;
      }
      reversed.push(index);
    }
  }

  return {
    active: active.filter((_, index) => !droppedIndexes.has(index)),
    droppedIndexes,
  };
}

export function serializeTokens(tokens) {
  return tokens
    .map((token) => token.text)
    .filter((text) => text)
    .join(" ");
}

/** chip 上把 `author:` 这类前缀和值分开，好给两者不同的强调 */
export function splitTokenText(token) {
  if (token.type === "tag") return { key: "#", value: token.text.slice(1) };
  if (token.type === "keyword") return { key: "!", value: token.text.slice(1) };
  // `+tag` 的加号也是前缀，和 # ! 一样弱化
  if (token.type === "presence") {
    return { key: token.text[0], value: token.text.slice(1) };
  }
  // 过滤器胶囊：`~` 是前缀，后面是过滤器名（只存在于编辑器里，不进 q）
  if (token.type === "bundle") {
    return { key: "~", value: token.text.slice(1) };
  }
  // 引号当前缀弱化掉，剩下的（含结尾引号）原样显示，读起来还是 `"短语"`
  if (token.type === "phrase") {
    return { key: token.text[0] || '"', value: token.text.slice(1) };
  }
  if (token.type === "field") {
    const separator = token.text.indexOf(":");
    if (separator >= 0) {
      return {
        key: token.text.slice(0, separator + 1),
        value: token.text.slice(separator + 1),
      };
    }
  }
  return { key: "", value: token.text };
}

/**
 * 每个 token 在语法里的状态，胶囊据此着色。
 *
 * invalid：未知的 !keyword。后端对未知关键词返回空 Q，条件等于被悄悄丢掉，
 *          结果反而比带对关键词时更多，不标出来用户发现不了。
 * negated：被 not 修饰的操作数，含 not (…) 的整组。
 * dropped：结构不成立而失效的 and/or/括号（判定复用 resolveTokens）。
 */
export function analyzeTokens(tokens) {
  const invalid = new Set();
  const negated = new Set();
  const keywords = new Set(keywordNames().map((name) => name.toLowerCase()));
  const scopes = [];
  let pendingNot = false;

  tokens.forEach((token, index) => {
    if (token.type === "operator") {
      const name = token.text.toLowerCase();
      // not 只管紧随其后的一个操作数；连着两个 not 负负得正
      pendingNot = name === "not" ? !pendingNot : false;
      return;
    }
    if (token.type === "paren") {
      if (token.text === "(") {
        scopes.push(pendingNot);
        pendingNot = false;
      } else {
        scopes.pop();
      }
      return;
    }
    if (pendingNot || scopes.some(Boolean)) negated.add(index);
    pendingNot = false;
    if (token.type === "keyword" && !keywords.has(token.text.slice(1).toLowerCase())) {
      invalid.add(index);
    }
  });

  return { invalid, negated, dropped: resolveTokens(tokens).droppedIndexes };
}

/**
 * 按后端 expression_to_string 的规则写一个字段条件：
 * 空格、括号、引号、#! 都会被 tokenizer 断词，只能用引号包住并转义。
 */
export function formatFieldTerm(field, value) {
  if (!value) return `${field}:`;
  if (!/[\s()"'#!]/.test(value)) return `${field}:${value}`;
  return `${field}:"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

/**
 * 两次读到的查询串之间的纯插入：返回插进来的区间（左闭右开）与内容。
 *
 * 判断「用户刚插了什么」用差异而不是事件类型：打字、输入法、拖放、撤销拿到的
 * 都是同一种描述，不必为每种 inputType 各写一套分支。有删除就返回 null——那是
 * 用户自己划定的范围，边界该由他决定。
 */
export function insertionBetween(previous, next) {
  if (!previous || previous === next) return null;

  let start = 0;
  const limit = Math.min(previous.length, next.length);
  while (start < limit && previous[start] === next[start]) start += 1;

  let tail = 0;
  while (
    tail < limit - start &&
    previous[previous.length - 1 - tail] === next[next.length - 1 - tail]
  ) {
    tail += 1;
  }

  if (previous.length - start - tail > 0) return null;

  const end = next.length - tail;
  if (end <= start) return null;
  return { start, end, text: next.slice(start, end) };
}

/**
 * chip 是不可分割的整体：拼回字符串时它两侧必须有空白，否则后端会把 chip 和
 * 紧挨着的文字读成同一个词（#software + one → #softwareone 一个标签）。
 *
 * 末尾也算「右侧」：查询以 chip 结尾时，光标停在内容末尾会直接压在它的边框上，
 * 而那里没有「下一个片段」可以承载这个空白。
 *
 * 返回需要补空白的绝对下标，调用方拿它同时修正光标。
 */
export function chipSeparatorPositions(segments) {
  const positions = [];
  let cursor = 0;

  for (let i = 0; i < segments.length; i += 1) {
    const segment = segments[i];
    const previous = segments[i - 1];
    const start = cursor;
    cursor += segment.value.length;
    if (!previous) continue;

    const glued =
      previous.value &&
      segment.value &&
      (previous.type === "chip" || segment.type === "chip") &&
      !/\s$/.test(previous.value) &&
      !/^\s/.test(segment.value);

    if (glued) positions.push(start);
  }

  if (segments[segments.length - 1]?.type === "chip") positions.push(cursor);

  return positions;
}

/** 在给定下标处插入分隔空白；下标落在文本中间时会把它切开 */
export function insertGapsAt(segments, positions) {
  const ordered = [...new Set(positions)].sort((a, b) => b - a);
  return ordered.reduce((result, index) => insertGapAt(result, index), segments);
}

function insertGapAt(segments, index) {
  const next = [];
  let cursor = 0;
  let inserted = false;

  for (const segment of segments) {
    const start = cursor;
    const end = cursor + segment.value.length;
    cursor = end;

    if (!inserted && index <= start) {
      next.push({ type: "gap", value: " " });
      inserted = true;
    }

    if (!inserted && index > start && index < end) {
      const offset = index - start;
      next.push({ ...segment, value: segment.value.slice(0, offset) });
      next.push({ type: "gap", value: " " });
      next.push({ ...segment, value: segment.value.slice(offset) });
      inserted = true;
      continue;
    }

    next.push(segment);
  }

  if (!inserted) next.push({ type: "gap", value: " " });
  return next;
}

/** 补了空白之后，原来的绝对下标要跟着后移 */
export function shiftIndex(index, positions) {
  if (index === null || index === undefined) return index;
  return index + positions.filter((position) => position < index).length;
}

/**
 * 光标停在某个绝对下标时，往这里打字要不要先在左右补空白。
 *
 * 只看片段边界：落在普通词中间是正常改字，不该插手。三个会粘连的位置——
 * chip 之后、chip 之前、以及已有词的首字之前（左边刚是一个分隔空白）。
 */
export function separatorFlagsAt(segments, index) {
  const flags = { left: false, right: false };
  let cursor = 0;

  for (let i = 0; i < segments.length; i += 1) {
    const segment = segments[i];
    const start = cursor;
    const end = cursor + segment.value.length;
    cursor = end;
    const previous = segments[i - 1];
    const next = segments[i + 1];

    if (index === start) {
      if (previous?.type === "chip") flags.left = true;
      if (segment.type === "chip") flags.right = true;
      // 落在已有词的首、左边刚是分隔空白：右边也要断开，否则 newone
      if (previous?.type === "gap" && segment.type !== "gap") {
        flags.right = true;
      }
      return flags;
    }

    if (index === end) {
      if (segment.type === "chip") flags.left = true;
      if (next?.type === "chip") flags.right = true;
      if (segment.type === "gap" && next && next.type !== "gap") {
        flags.right = true;
      }
      return flags;
    }
  }

  return flags;
}

