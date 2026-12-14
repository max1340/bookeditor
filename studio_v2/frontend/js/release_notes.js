/* release_notes.js — безопасный разбор описания GitHub-релиза для окна обновления.
 *
 * GitHub отдаёт changelog обычным Markdown. Показывать его как есть нельзя:
 * в окно попадают "##", "**", обратные кавычки, таблицы файлов и хеши.
 * Этот модуль превращает текст в небольшой набор блоков, которые интерфейс
 * собирает через createElement/textContent. HTML из описания не исполняется.
 */
"use strict";

const EXCLUDED_SECTION =
  /^(?:файлы?|assets?|downloads?|контрольные суммы|sha-?256|checksums?|full changelog|список изменений полностью|установка|как обнов\S*|как установ\S*|installation|how to update|how to install|new contributors|новые участники)(?:\s|$|:)/i;
const DUPLICATE_TITLE = /^fb2\s+repair\s+studio\b/i;
const DROP_HEADING = /^(?:что нового|what'?s new|изменения|changelog|release notes)\s*:?$/i;

const INLINE_RE =
  /!\[[^\]]*\]\([^)]*\)|\[[^\]]+\]\([^)\s]+(?:\s+["'][^"']*["'])?\)|`[^`\n]+`|\*\*[^*\n]+\*\*|~~[^~\n]+~~|\*[^*\n]+\*/g;

const ENTITIES = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  nbsp: "\u00a0",
  mdash: "—",
  ndash: "–",
  laquo: "«",
  raquo: "»",
  hellip: "…",
};

function decodeEntities(text) {
  return String(text || "").replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, token) => {
    const key = String(token).toLowerCase();
    if (key.startsWith("#x")) {
      const code = Number.parseInt(key.slice(2), 16);
      return Number.isFinite(code) ? String.fromCodePoint(code) : whole;
    }
    if (key.startsWith("#")) {
      const code = Number.parseInt(key.slice(1), 10);
      return Number.isFinite(code) ? String.fromCodePoint(code) : whole;
    }
    return Object.prototype.hasOwnProperty.call(ENTITIES, key) ? ENTITIES[key] : whole;
  });
}

function cleanText(text) {
  return decodeEntities(
    String(text || "")
      .replace(/<[^>\n]*>/g, "")
      .replace(/\s+/g, " ")
      .trim()
  );
}

function plainText(parts) {
  return (parts || []).map((part) => part.text || "").join("");
}

function safeLink(url) {
  const raw = String(url || "").trim().replace(/^<|>$/g, "");
  if (!/^https:\/\/\S+$/i.test(raw)) return "";
  return raw;
}

function inlineText(text) {
  return decodeEntities(
    String(text || "")
      .replace(/<[^>\n]*>/g, "")
      .replace(/\s+/g, " ")
  );
}

function parseInline(text) {
  const src = String(text || "");
  const out = [];
  let last = 0;
  INLINE_RE.lastIndex = 0;
  let match;
  while ((match = INLINE_RE.exec(src)) !== null) {
    if (match.index > last) {
      const plain = inlineText(src.slice(last, match.index));
      if (plain) out.push({ type: "text", text: plain });
    }
    const token = match[0];
    if (token.startsWith("![")) {
      // Картинки в описании релиза не нужны.
    } else if (token.startsWith("[")) {
      const link = /^\[([^\]]+)\]\(([^)\s]+)(?:\s+["'][^"']*["'])?\)$/.exec(token);
      const url = link ? safeLink(link[2]) : "";
      const label = cleanText(link ? link[1] : token);
      if (label && url) out.push({ type: "link", text: label, url });
      else if (label) out.push({ type: "text", text: label });
    } else if (token.startsWith("`")) {
      const code = cleanText(token.slice(1, -1));
      if (code) out.push({ type: "code", text: code });
    } else if (token.startsWith("**")) {
      const strong = cleanText(token.slice(2, -2));
      if (strong) out.push({ type: "strong", text: strong });
    } else if (token.startsWith("~~")) {
      const struck = cleanText(token.slice(2, -2));
      if (struck) out.push({ type: "text", text: struck });
    } else {
      const em = cleanText(token.slice(1, -1));
      if (em) out.push({ type: "em", text: em });
    }
    last = match.index + token.length;
  }
  if (last < src.length) {
    const tail = inlineText(src.slice(last));
    if (tail) out.push({ type: "text", text: tail });
  }
  return out;
}

/**
 * Преобразует Markdown-описание релиза в блоки для UI.
 * @param {string} raw
 * @returns {{blocks: Array<object>, textLength: number, unitCount: number}}
 */
export function parseReleaseNotes(raw) {
  const source = String(raw || "").replace(/\r\n?/g, "\n");
  if (!source.trim()) return { blocks: [], textLength: 0, unitCount: 0 };

  const text = source
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<(script|style)[^>]*>[\s\S]*?<\/\1>/gi, "")
    .replace(/```[^\n]*\n[\s\S]*?```/g, "")
    .replace(/~~~[^\n]*\n[\s\S]*?~~~/g, "")
    .replace(/<\/?[a-zA-Z][^>\n]*>/g, "");

  const blocks = [];
  let paragraph = [];
  let list = null;
  let skipSectionLevel = 0;
  let skipTable = false;

  const flushParagraph = () => {
    if (!paragraph.length) return;
    const parts = parseInline(paragraph.join(" "));
    paragraph = [];
    if (plainText(parts)) blocks.push({ type: "paragraph", parts });
  };

  const flushList = () => {
    if (!list) return;
    if (list.items.length) blocks.push(list);
    list = null;
  };

  const flush = () => {
    flushParagraph();
    flushList();
  };

  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) {
      flush();
      skipTable = false;
      continue;
    }

    if (skipTable) {
      if (!trimmed.includes("|")) skipTable = false;
      continue;
    }
    // Строки Markdown-таблиц: заголовок, разделитель и ячейки с файлами/хешами.
    if (/^\|/.test(trimmed) || (trimmed.match(/\|/g) || []).length >= 2) {
      flush();
      skipTable = true;
      continue;
    }

    const heading = /^(#{1,6})\s+(.+?)\s*#*$/.exec(trimmed);
    if (heading) {
      flush();
      const level = heading[1].length;
      if (skipSectionLevel && level <= skipSectionLevel) skipSectionLevel = 0;
      if (skipSectionLevel) continue;
      const headingText = cleanText(heading[2]);
      if (!headingText) continue;
      if (EXCLUDED_SECTION.test(headingText)) {
        skipSectionLevel = level;
        continue;
      }
      if (DUPLICATE_TITLE.test(headingText) || DROP_HEADING.test(headingText)) continue;
      blocks.push({ type: "heading", level: Math.min(level, 3), text: headingText });
      continue;
    }

    if (skipSectionLevel) continue;
    if (/^\*{0,2}full changelog\*{0,2}\s*:?/i.test(trimmed)) break;
    if (/^<?https?:\/\/\S+>?$/i.test(trimmed)) continue;
    if (/^[0-9a-f]{64}$/i.test(trimmed)) continue;
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) continue;

    const listItem = /^([-*+]|\d+[.)])\s+(.+)$/.exec(trimmed);
    if (listItem) {
      flushParagraph();
      const ordered = /^\d/.test(listItem[1]);
      if (!list || list.ordered !== ordered) {
        flushList();
        list = { type: "list", ordered, items: [] };
      }
      const parts = parseInline(listItem[2]);
      if (plainText(parts)) list.items.push(parts);
      continue;
    }

    if (/^\s{2,}\S/.test(line) && list && list.items.length) {
      // Продолжение пункта списка отдельной строкой.
      const extra = parseInline(trimmed);
      if (plainText(extra)) list.items[list.items.length - 1].push(...extra);
      continue;
    }

    flushList();

    if (trimmed.startsWith(">")) {
      const parts = parseInline(trimmed.replace(/^>\s?/, ""));
      if (plainText(parts)) blocks.push({ type: "quote", parts });
      continue;
    }

    if (/^[=]{3,}$/.test(trimmed)) continue;
    paragraph.push(trimmed);
  }
  flush();

  let textLength = 0;
  let unitCount = 0;
  for (const block of blocks) {
    if (block.type === "heading") {
      textLength += String(block.text || "").length;
    } else if (block.type === "list") {
      unitCount += block.items.length;
      textLength += block.items.reduce((sum, parts) => sum + plainText(parts).length, 0);
    } else if (block.parts) {
      unitCount += 1;
      textLength += plainText(block.parts).length;
    }
  }
  return { blocks, textLength, unitCount };
}
