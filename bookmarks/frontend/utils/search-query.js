// 搜索查询的切词与重组。切分规则对齐后端 services/search_query_parser.py：
// 这里只负责把一个完整查询拆成可单独操作的片段，语义解析仍然只由后端做。

const FIELD_NAMES = [
  "title",
  "desc",
  "notes",
  "url",
  "domain",
  "author",
  "hl",
  "ann",
];

// 普通词与字段值的断点，和后端 read_term 的停止字符一致
const TERM_STOP = "()\"'#!";
const TAG_STOP = "()\"'";
const ESCAPABLE = "()\"'#!\\";
const OPERATORS = new Set(["and", "or", "not"]);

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

// 字段名区分大小写：后端是 startswith("author:")，Author: 只是普通词
function tryReadField(text, start) {
  for (const name of FIELD_NAMES) {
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
  const length = text.length;
  let index = 0;

  while (index < length) {
    if (isSpace(text[index])) {
      index += 1;
      continue;
    }

    const start = index;
    const char = text[index];

    if (char === "(" || char === ")") {
      index += 1;
      tokens.push({ type: "paren", text: char, start, end: index, complete: true });
      continue;
    }

    if (char === '"' || char === "'") {
      const quoted = readQuoted(text, start);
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

    if (char === "#" || char === "!") {
      const rest = readPlain(text, start + 1, TAG_STOP);
      index = rest.end;
      if (rest.text) {
        tokens.push({
          type: char === "#" ? "tag" : "keyword",
          text: text.slice(start, index),
          start,
          end: index,
          complete: index < length,
        });
      }
      continue;
    }

    const field = tryReadField(text, start);
    if (field) {
      tokens.push(field);
      index = field.end;
      continue;
    }

    const rest = readPlain(text, start, TERM_STOP);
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
