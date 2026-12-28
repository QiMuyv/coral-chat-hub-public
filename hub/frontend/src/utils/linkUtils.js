/**
 * Safe link, file-target, alert, and clipboard utilities for Coral Chat Hub bubbles.
 *
 * Security invariants:
 * - Only http:, https:, mailto:, and same-document #anchors may render as native <a href>.
 * - file:, conversation:, and sidecar: are intercepted by custom components (never native href).
 * - javascript:, data:, vbscript:, and unknown schemes are always blocked.
 */

const RASTER_IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif']);

const ALLOWED_WEB_SCHEMES = new Set(['http:', 'https:', 'mailto:']);
const INTERCEPTED_SCHEMES = new Set(['file:', 'conversation:', 'sidecar:']);
const BLOCKED_SCHEMES = new Set(['javascript:', 'data:', 'vbscript:', 'blob:']);

const SCHEME_RE = /^([a-zA-Z][a-zA-Z0-9+.-]*):/;
const LINE_HASH_RE = /#L(\d+)(?:[-–](?:L)?(\d+))?$/i;
const WINDOWS_LINE_COLON_RE = /^([a-zA-Z]:[\\/][^:#*?<>|]+):(\d+)(?:-(\d+))?$/;
const WINDOWS_DRIVE_RE = /^[a-zA-Z]:[\\/]/;

export function isRasterImagePath(rawPath) {
  if (typeof rawPath !== 'string') return false;
  const clean = rawPath.split('#')[0].split('?')[0].trim().toLowerCase();
  const dot = clean.lastIndexOf('.');
  if (dot < 0) return false;
  return RASTER_IMAGE_EXTS.has(clean.slice(dot));
}

export function isHttpUrl(raw) {
  if (typeof raw !== 'string') return false;
  return /^https?:\/\//i.test(raw.trim());
}

export function parseFileTarget(rawInput) {
  const raw = String(rawInput || '').trim();
  let working = raw;
  let startLine = null;
  let endLine = null;

  // Strip #L10 or #L10-L20 fragment
  const hashMatch = working.match(LINE_HASH_RE);
  if (hashMatch) {
    startLine = Number(hashMatch[1]) || null;
    endLine = hashMatch[2] ? Number(hashMatch[2]) || startLine : startLine;
    working = working.slice(0, hashMatch.index);
  }

  // Decode file:/// URI to readable local path
  if (/^file:/i.test(working)) {
    working = working.replace(/^file:\/\/(?:localhost)?/i, '');
    if (/^\/[a-zA-Z]:/.test(working)) {
      working = working.slice(1);
    }
    try {
      working = decodeURIComponent(working);
    } catch {
      // Keep undecoded string if malformed percent-encoding
    }
    if (WINDOWS_DRIVE_RE.test(working)) {
      working = working.replace(/\//g, '\\');
    }
  } else {
    // Support Windows path with trailing :line or :line-end (outside drive letter)
    const colonMatch = working.match(WINDOWS_LINE_COLON_RE);
    if (colonMatch && startLine === null) {
      working = colonMatch[1];
      startLine = Number(colonMatch[2]) || null;
      endLine = colonMatch[3] ? Number(colonMatch[3]) || startLine : startLine;
    }
  }

  if (startLine !== null && endLine !== null && endLine < startLine) {
    const tmp = startLine;
    startLine = endLine;
    endLine = tmp;
  }

  const normalized = working.trim();
  const slashParts = normalized.split(/[\\/]/).filter(Boolean);
  const displayName = slashParts.length > 0 ? slashParts[slashParts.length - 1] : normalized || raw;

  return {
    raw,
    cleanPath: normalized,
    displayName,
    startLine,
    endLine,
    isImage: isRasterImagePath(normalized),
  };
}

export function formatCopyPath(target) {
  if (!target) return '';
  if (typeof target === 'string') return target;
  const base = target.cleanPath || target.raw || '';
  if (target.startLine) {
    if (target.endLine && target.endLine > target.startLine) {
      return `${base}#L${target.startLine}-L${target.endLine}`;
    }
    return `${base}#L${target.startLine}`;
  }
  return base;
}

export function formatLineBadge(target) {
  if (!target || !target.startLine) return '';
  if (target.endLine && target.endLine > target.startLine) {
    return `L${target.startLine}-${target.endLine}`;
  }
  return `L${target.startLine}`;
}

/**
 * Custom urlTransform passed to react-markdown so intercepted schemes survive AST
 * sanitization and reach our custom `a`/`img` components, while dangerous schemes
 * are stripped to empty string immediately.
 */
export function safeUrlTransform(url) {
  const trimmed = String(url || '').trim();
  if (!trimmed) return '';
  if (trimmed.startsWith('#')) return trimmed;
  if (trimmed.startsWith('//')) return '';
  // Windows absolute path like D:\foo\bar.py (avoid treating drive letter as unknown scheme)
  if (WINDOWS_DRIVE_RE.test(trimmed)) return trimmed;

  const schemeMatch = trimmed.match(SCHEME_RE);
  if (!schemeMatch) {
    // Relative path (e.g. docs/report.md or ./README.md)
    if (trimmed.includes('\0')) return '';
    return trimmed;
  }
  const scheme = `${schemeMatch[1].toLowerCase()}:`;
  if (BLOCKED_SCHEMES.has(scheme)) return '';
  if (ALLOWED_WEB_SCHEMES.has(scheme)) return trimmed;
  if (INTERCEPTED_SCHEMES.has(scheme)) return trimmed;
  return '';
}

export function classifyLinkUrl(rawUrl) {
  const trimmed = String(rawUrl || '').trim();
  if (!trimmed) return { type: 'blocked' };
  if (trimmed.startsWith('#')) return { type: 'anchor', safeUrl: trimmed };
  if (trimmed.startsWith('//')) return { type: 'blocked' };

  if (WINDOWS_DRIVE_RE.test(trimmed)) {
    return { type: 'file', target: parseFileTarget(trimmed) };
  }

  const schemeMatch = trimmed.match(SCHEME_RE);
  if (!schemeMatch) {
    if (trimmed.includes('\0')) return { type: 'blocked' };
    return { type: 'file', target: parseFileTarget(trimmed) };
  }

  const scheme = `${schemeMatch[1].toLowerCase()}:`;
  if (ALLOWED_WEB_SCHEMES.has(scheme)) {
    return { type: 'external', safeUrl: trimmed };
  }
  if (scheme === 'file:') {
    return { type: 'file', target: parseFileTarget(trimmed) };
  }
  if (scheme === 'conversation:' || scheme === 'sidecar:') {
    return { type: 'platform', scheme: scheme.slice(0, -1), raw: trimmed };
  }
  return { type: 'blocked' };
}

export async function copyText(text) {
  const value = String(text ?? '');
  if (!value) return false;
  try {
    if (navigator?.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // Fallback below for non-secure contexts or blocked clipboard permissions
  }
  try {
    const textarea = document.createElement('textarea');
    textarea.value = value;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    textarea.style.left = '-9999px';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}

export function extractPlainText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractPlainText).join('');
  if (typeof node === 'object' && node.props) {
    return extractPlainText(node.props.children);
  }
  return '';
}

const ALERT_META = {
  NOTE: { type: 'note', title: 'NOTE · 说明' },
  TIP: { type: 'tip', title: 'TIP · 提示' },
  IMPORTANT: { type: 'important', title: 'IMPORTANT · 重要' },
  WARNING: { type: 'warning', title: 'WARNING · 警告' },
  CAUTION: { type: 'caution', title: 'CAUTION · 注意' },
};

const ALERT_MARKER_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:[ \t]*\r?\n|[ \t]+|$)/i;
const CJK_RE = /[\u3400-\u9fff\uf900-\ufaff]/;

/**
 * Guard remark-math's permissive single-dollar inlineMath nodes against common
 * non-math collisions in chat prose (e.g. "$100，路径 $PATH", "$5 和 $10",
 * "$HOME:$PATH", bare Chinese without LaTeX commands).
 * Runs on mdast after remark-math, so code blocks, links, $$...$$, and raw
 * source text are never touched.
 */
export function remarkGuardInlineMath() {
  return (tree, file) => {
    const src = typeof file?.value === 'string' ? file.value : String(file?.value || '');

    const shouldRevert = (node) => {
      const value = typeof node.value === 'string' ? node.value : '';
      const start = node.position?.start?.offset;
      const end = node.position?.end?.offset;
      const raw =
        typeof start === 'number' && typeof end === 'number' && src
          ? src.slice(start, end)
          : '';
      // Always honor explicit double-dollar math
      if (raw.startsWith('$$')) return false;
      // Reject empty or leading/trailing whitespace (Pandoc rule; catches "$5 和 $10" & "$100，路径 $PATH")
      if (!value || /^\s/.test(value) || /\s$/.test(value)) return true;
      // Reject bare CJK text without any LaTeX command/backslash
      if (CJK_RE.test(value) && !value.includes('\\')) return true;
      // Reject shell-style joins like "$HOME:$PATH" / "$A=$B"
      if (/[:=/]$/.test(value)) return true;
      // Reject closing "$" immediately followed by a digit (Pandoc rule)
      if (typeof end === 'number' && src && /[0-9]/.test(src[end] || '')) return true;
      return false;
    };

    const walk = (parent) => {
      if (!parent || !Array.isArray(parent.children)) return;
      for (let i = 0; i < parent.children.length; i += 1) {
        const child = parent.children[i];
        if (child && child.type === 'inlineMath' && shouldRevert(child)) {
          const start = child.position?.start?.offset;
          const end = child.position?.end?.offset;
          const raw =
            typeof start === 'number' && typeof end === 'number' && src
              ? src.slice(start, end)
              : `$${child.value || ''}$`;
          parent.children[i] = {
            type: 'text',
            value: raw,
            position: child.position,
          };
          continue;
        }
        walk(child);
      }
    };

    walk(tree);
  };
}

/**
 * Detect GitHub-style blockquote alerts (> [!NOTE], > [!TIP], > [!IMPORTANT],
 * > [!WARNING], > [!CAUTION]) without enabling raw HTML.
 */
export function extractGitHubAlert(children) {
  const list = Array.isArray(children) ? children : [children];
  // Ignore leading whitespace text nodes generated by remark
  let firstIdx = -1;
  for (let i = 0; i < list.length; i += 1) {
    const item = list[i];
    if (typeof item === 'string' && !item.trim()) continue;
    firstIdx = i;
    break;
  }
  if (firstIdx < 0) return null;

  const firstEl = list[firstIdx];
  if (!firstEl || typeof firstEl !== 'object' || firstEl.type !== 'p') {
    return null;
  }

  const pChildrenRaw = firstEl.props?.children;
  const pChildren = Array.isArray(pChildrenRaw) ? pChildrenRaw : [pChildrenRaw];
  const head = pChildren[0];
  if (typeof head !== 'string') return null;

  const match = head.match(ALERT_MARKER_RE);
  if (!match) return null;

  const key = match[1].toUpperCase();
  const meta = ALERT_META[key];
  if (!meta) return null;

  const remainderHead = head.slice(match[0].length);
  const nextPChildren = [];
  if (remainderHead) {
    nextPChildren.push(remainderHead);
  }
  for (let i = 1; i < pChildren.length; i += 1) {
    const child = pChildren[i];
    // Skip an immediate <br /> right after [!NOTE] generated by remark-breaks
    if (
      nextPChildren.length === 0 &&
      child &&
      typeof child === 'object' &&
      child.type === 'br'
    ) {
      continue;
    }
    nextPChildren.push(child);
  }

  const rest = list.slice(firstIdx + 1);
  return {
    type: meta.type,
    key,
    title: meta.title,
    firstParagraphChildren: nextPChildren.length > 0 ? nextPChildren : null,
    restChildren: rest,
  };
}
