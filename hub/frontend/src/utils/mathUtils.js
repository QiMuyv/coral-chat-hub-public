/**
 * Pure Markdown math normalization helper for Coral Chat Hub chat bubbles.
 *
 * Goals (Plan B — dual-layer math compatibility):
 * 1. Safely isolate fenced code blocks (``` / ~~~) and multi-backtick inline code spans.
 * 2. Convert \[...\] (single- or multi-line, skipping escaped \\[) to standalone $$...$$ blocks.
 * 3. Convert single-line non-empty \(...\) (skipping escaped \\() to trimmed $...$ inline math.
 * 4. Normalize multiline or line-boundary/list-indented/prose-glued $$...$$ into standalone
 *    display blocks with blank lines around them so remark-math + remark-breaks never mangle them.
 * 5. Never modify single-$ currency/shell tokens ($100, $PATH, $HOME:$PATH), triple-or-more $$$,
 *    unclosed delimiters, or blockquote lines starting with ">".
 *
 * Zero external dependencies. Safe for both browser bundles and Node unit tests.
 */

const FENCE_OPEN_RE = /^[ \t]{0,3}(`{3,}|~{3,})(.*)$/;

function countBackslashesBefore(str, idx) {
  let count = 0;
  let k = idx - 1;
  while (k >= 0 && str[k] === '\\') {
    count += 1;
    k -= 1;
  }
  return count;
}

function dedentAndTrimBlock(raw) {
  const lines = String(raw || '').split('\n');
  while (lines.length > 0 && !lines[0].trim()) lines.shift();
  while (lines.length > 0 && !lines[lines.length - 1].trim()) lines.pop();
  if (lines.length === 0) return '';

  let minIndent = Infinity;
  for (const line of lines) {
    if (!line.trim()) continue;
    const match = line.match(/^[ \t]*/);
    const indentLen = match ? match[0].length : 0;
    if (indentLen < minIndent) minIndent = indentLen;
  }
  const drop = Number.isFinite(minIndent) ? minIndent : 0;
  return lines.map((line) => (line.trim() ? line.slice(drop) : '')).join('\n').trim();
}

function appendBlockSeparatorBefore(out) {
  if (!out) return '';
  // Trim trailing horizontal spaces on the current blank tail so separators stay clean.
  const trimmed = out.replace(/[ \t]+$/, '');
  if (!trimmed) return '';
  if (trimmed.endsWith('\n\n')) return trimmed;
  if (trimmed.endsWith('\n')) return `${trimmed}\n`;
  return `${trimmed}\n\n`;
}

function computeBlockSeparatorAfter(text, nextIdx) {
  if (nextIdx >= text.length) return '';
  const rest = text.slice(nextIdx);
  if (rest.startsWith('\n\n')) return '';
  if (rest.startsWith('\n')) return '\n';
  return '\n\n';
}

function isLineStart(text, idx) {
  let k = idx - 1;
  while (k >= 0 && (text[k] === ' ' || text[k] === '\t')) k -= 1;
  return k < 0 || text[k] === '\n';
}

function isLineEnd(text, idx) {
  let k = idx;
  while (k < text.length && (text[k] === ' ' || text[k] === '\t')) k += 1;
  return k >= text.length || text[k] === '\n';
}

function isInsideBlockquoteLine(text, idx) {
  const lineStart = text.lastIndexOf('\n', idx - 1) + 1;
  return /^[ \t]*>/.test(text.slice(lineStart, idx));
}

function findInlineCodeClose(text, startIdx, tickLen) {
  let j = startIdx + tickLen;
  while (j < text.length) {
    if (text[j] === '`') {
      let run = 0;
      while (j + run < text.length && text[j + run] === '`') run += 1;
      if (run === tickLen) return j + run;
      j += run;
      continue;
    }
    j += 1;
  }
  return -1;
}

function findClosingDoubleDollar(text, startIdx) {
  let j = startIdx + 2;
  while (j < text.length) {
    if (text[j] === '\\') {
      j += 2;
      continue;
    }
    if (text[j] === '`') {
      let tickLen = 0;
      while (j + tickLen < text.length && text[j + tickLen] === '`') tickLen += 1;
      const closeCode = findInlineCodeClose(text, j, tickLen);
      j = closeCode >= 0 ? closeCode : j + tickLen;
      continue;
    }
    if (text[j] === '$') {
      let run = 0;
      while (j + run < text.length && text[j + run] === '$') run += 1;
      if (run === 2) return j;
      j += run;
      continue;
    }
    j += 1;
  }
  return -1;
}

function findEscapedClose(text, startIdx, closeChar, singleLine) {
  let j = startIdx + 2;
  while (j < text.length) {
    const ch = text[j];
    if (singleLine && ch === '\n') return -1;
    if (ch === '\\') {
      if (j + 1 < text.length && text[j + 1] === '\\') {
        j += 2;
        continue;
      }
      if (j + 1 < text.length && text[j + 1] === closeChar) {
        return j;
      }
    }
    j += 1;
  }
  return -1;
}

function normalizeProseSegment(text) {
  let out = '';
  let i = 0;

  while (i < text.length) {
    const ch = text[i];

    // 1. Preserve inline code spans verbatim (supports multi-backtick fences like `` `$$` ``)
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < text.length && text[i + tickLen] === '`') tickLen += 1;
      const closeEnd = findInlineCodeClose(text, i, tickLen);
      if (closeEnd >= 0) {
        out += text.slice(i, closeEnd);
        i = closeEnd;
      } else {
        out += text.slice(i, i + tickLen);
        i += tickLen;
      }
      continue;
    }

    // 2. Preserve escaped double-backslash pairs (so \\( and \\[ stay literal)
    if (ch === '\\' && i + 1 < text.length && text[i + 1] === '\\') {
      out += '\\\\';
      i += 2;
      continue;
    }

    // 3. Display math: \[ ... \] (single- or multi-line)
    if (ch === '\\' && i + 1 < text.length && text[i + 1] === '[' && countBackslashesBefore(text, i) % 2 === 0) {
      const closeIdx = findEscapedClose(text, i, ']', false);
      if (closeIdx >= 0 && !isInsideBlockquoteLine(text, i)) {
        const body = dedentAndTrimBlock(text.slice(i + 2, closeIdx));
        if (body) {
          const nextIdx = closeIdx + 2;
          out = appendBlockSeparatorBefore(out);
          out += `$$\n${body}\n$$`;
          out += computeBlockSeparatorAfter(text, nextIdx);
          i = nextIdx;
          continue;
        }
      }
      out += '\\[';
      i += 2;
      continue;
    }

    // 4. Inline math: \( ... \) (single-line, non-empty, trimmed)
    if (ch === '\\' && i + 1 < text.length && text[i + 1] === '(' && countBackslashesBefore(text, i) % 2 === 0) {
      const closeIdx = findEscapedClose(text, i, ')', true);
      if (closeIdx >= 0) {
        const body = text.slice(i + 2, closeIdx).trim();
        if (body) {
          out += `$${body}$`;
          i = closeIdx + 2;
          continue;
        }
      }
      out += '\\(';
      i += 2;
      continue;
    }

    // 5. Dollar sequences (leave single $ and triple+ $$$ untouched; normalize paired $$...$$)
    if (ch === '$') {
      let run = 0;
      while (i + run < text.length && text[i + run] === '$') run += 1;
      if (run !== 2 || countBackslashesBefore(text, i) % 2 === 1) {
        out += text.slice(i, i + run);
        i += run;
        continue;
      }
      const closeIdx = findClosingDoubleDollar(text, i);
      if (closeIdx < 0) {
        out += '$$';
        i += 2;
        continue;
      }
      const rawInner = text.slice(i + 2, closeIdx);
      const nextIdx = closeIdx + 2;
      const isMultiline = rawInner.includes('\n');
      const blockquoteContext =
        isInsideBlockquoteLine(text, i) || rawInner.split('\n').some((l) => /^[ \t]*>/.test(l));
      const standaloneLine = isLineStart(text, i) && isLineEnd(text, nextIdx);

      if (!blockquoteContext && (isMultiline || standaloneLine)) {
        const body = dedentAndTrimBlock(rawInner);
        if (body) {
          out = appendBlockSeparatorBefore(out);
          out += `$$\n${body}\n$$`;
          out += computeBlockSeparatorAfter(text, nextIdx);
          i = nextIdx;
          continue;
        }
      }

      out += text.slice(i, nextIdx);
      i = nextIdx;
      continue;
    }

    out += ch;
    i += 1;
  }

  return out;
}

/**
 * Normalize common LLM LaTeX math dialects into remark-math-friendly Markdown
 * while strictly isolating fenced code blocks and inline code spans.
 *
 * @param {string} src
 * @returns {string}
 */
export function normalizeMathMarkdown(src) {
  if (typeof src !== 'string' || !src) return '';
  if (!src.includes('$') && !src.includes('\\(') && !src.includes('\\[')) {
    return src;
  }

  const normalized = src.replace(/\r\n?/g, '\n');
  const lines = normalized.split('\n');
  const parts = [];
  let proseBuf = [];
  let fenceChar = '';
  let fenceLen = 0;

  const flushProse = () => {
    if (proseBuf.length === 0) return;
    parts.push(normalizeProseSegment(proseBuf.join('\n')));
    proseBuf = [];
  };

  for (const line of lines) {
    if (!fenceChar) {
      const m = line.match(FENCE_OPEN_RE);
      if (m) {
        const marker = m[1];
        const info = m[2] || '';
        // CommonMark rule: backtick fence info strings cannot contain backticks.
        if (marker[0] === '~' || !info.includes('`')) {
          flushProse();
          fenceChar = marker[0];
          fenceLen = marker.length;
          parts.push(line);
          continue;
        }
      }
      proseBuf.push(line);
    } else {
      parts.push(line);
      const closeRe = new RegExp(`^[ \\t]{0,3}${fenceChar}{${fenceLen},}[ \\t]*$`);
      if (closeRe.test(line)) {
        fenceChar = '';
        fenceLen = 0;
      }
    }
  }

  flushProse();
  return parts.join('\n');
}

export default normalizeMathMarkdown;
