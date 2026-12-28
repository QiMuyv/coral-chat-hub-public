import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkBreaks from 'remark-breaks';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import rehypeHighlight from 'rehype-highlight';
import {
  classifyLinkUrl,
  extractGitHubAlert,
  remarkGuardInlineMath,
  safeUrlTransform,
} from '../src/utils/linkUtils.js';

const REMARK_PLUGINS = [remarkGfm, remarkBreaks, remarkMath, remarkGuardInlineMath];
const REHYPE_PLUGINS = [
  rehypeKatex,
  [rehypeHighlight, { detect: false, ignoreMissing: true }],
];

function renderMd(md) {
  return renderToStaticMarkup(
    React.createElement(
      ReactMarkdown,
      {
        remarkPlugins: REMARK_PLUGINS,
        rehypePlugins: REHYPE_PLUGINS,
        urlTransform: safeUrlTransform,
        components: {
          a({ href, children }) {
            const info = classifyLinkUrl(href);
            if (info.type === 'external') {
              return React.createElement(
                'a',
                { href: info.safeUrl, target: '_blank', rel: 'noopener noreferrer', className: 'md-link' },
                children
              );
            }
            if (info.type === 'file') {
              return React.createElement(
                'button',
                { type: 'button', className: 'md-file-chip', 'data-path': info.target.cleanPath },
                children
              );
            }
            if (info.type === 'platform') {
              return React.createElement(
                'button',
                { type: 'button', className: 'md-platform-chip', 'data-scheme': info.scheme },
                children
              );
            }
            if (info.type === 'anchor') {
              return React.createElement('a', { href: info.safeUrl }, children);
            }
            return React.createElement('span', { className: 'md-blocked-link' }, children);
          },
          blockquote({ children }) {
            const alert = extractGitHubAlert(children);
            if (alert) {
              return React.createElement(
                'div',
                { className: `md-alert md-alert-${alert.type}` },
                alert.firstParagraphChildren
                  ? React.createElement('p', null, alert.firstParagraphChildren)
                  : null,
                alert.restChildren
              );
            }
            return React.createElement('blockquote', { className: 'md-blockquote' }, children);
          },
          img({ src, alt }) {
            return React.createElement('span', { className: 'md-img-guard', 'data-src': src }, alt || 'img');
          },
        },
      },
      md
    )
  );
}

test('renders GFM table, task list, strikethrough, and preserves single line breaks', () => {
  const md = [
    '第一行',
    '第二行 ~~删掉~~',
    '',
    '- [x] 完成 P0',
    '- [ ] 验收',
    '',
    '| 模型 | Dice |',
    '| :--- | ---: |',
    '| Model-A | 0.91 |',
  ].join('\n');
  const html = renderMd(md);
  assert.match(html, /第一行<br\/>\s*第二行/);
  assert.match(html, /<del>删掉<\/del>/);
  assert.match(html, /type="checkbox"/);
  assert.match(html, /<table/);
  assert.match(html, /text-align:right/);
  assert.match(html, /Model-A/);
});

test('renders inline and block KaTeX without highlight clobbering language-math', () => {
  const md = '行内公式 $E = mc^2$ 测试\n\n$$\n\\frac{a}{b} = c\n$$';
  const html = renderMd(md);
  assert.match(html, /class="katex"/);
  assert.match(html, /class="katex-display"/);
  assert.doesNotMatch(html, /hljs-/);
});

test('does NOT convert \\(...\\) or \\[...\\] (owner decision 1=B)', () => {
  const md = '保持原样 \\(x^2 + 1\\) 和 \\[\\frac{1}{2}\\]';
  const html = renderMd(md);
  assert.doesNotMatch(html, /class="katex"/);
});

test('guards single-dollar edge cases ($100, $PATH, $(cmd), $5 and $10, $HOME:$PATH)', () => {
  const html1 = renderMd('成本 $100，路径 $PATH，命令 $(echo hi)');
  assert.doesNotMatch(html1, /class="katex"/);
  assert.match(html1, /\$100/);
  assert.match(html1, /\$PATH/);

  const html2 = renderMd('价格 $5 和 $10');
  assert.doesNotMatch(html2, /class="katex"/);
  assert.match(html2, /\$5/);
  assert.match(html2, /\$10/);

  const html3 = renderMd('环境变量 $HOME:$PATH 以及 $x_{\\text{最大}}$');
  assert.match(html3, /\$HOME:\$PATH/);
  assert.match(html3, /class="katex"/);
});

test('blocks raw HTML XSS and dangerous link schemes, intercepts file:// and platform schemes', () => {
  const md = [
    '<script>alert(1)</script>',
    '',
    '<img src=x onerror=alert(1)>',
    '',
    '[xss](javascript:alert(1))',
    '[data](data:text/html,<script>1</script>)',
    '[web](https://example.com)',
    '[src](file:///D:/demo/project/hub/frontend/src/App.jsx#L2316)',
    '[conv](conversation://abc-123)',
    '![extimg](https://evil.example/track.png)',
  ].join('\n');
  const html = renderMd(md);
  assert.doesNotMatch(html, /<script>/i);
  assert.doesNotMatch(html, /<img /i);
  assert.doesNotMatch(html, /href="javascript:/i);
  assert.doesNotMatch(html, /href="data:/i);
  assert.doesNotMatch(html, /href="file:/i);
  assert.match(html, /&lt;script&gt;/i);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/i);
  assert.match(html, /class="md-blocked-link"/);
  assert.match(html, /target="_blank" rel="noopener noreferrer"/);
  assert.match(html, /class="md-file-chip"/);
  assert.match(html, /class="md-platform-chip"/);
  assert.match(html, /class="md-img-guard"/);
});

test('highlights fenced python and diff code blocks without affecting math', () => {
  const md = '```python\ndef add(a, b):\n    return a + b\n```\n\n```diff\n+ added\n- removed\n```';
  const html = renderMd(md);
  assert.match(html, /language-python/);
  assert.match(html, /hljs-keyword/);
  assert.match(html, /hljs-addition/);
  assert.match(html, /hljs-deletion/);
});

test('renders GitHub Alerts across NOTE/TIP/IMPORTANT/WARNING/CAUTION', () => {
  for (const kind of ['NOTE', 'TIP', 'IMPORTANT', 'WARNING', 'CAUTION']) {
    const html = renderMd(`> [!${kind}]\n> 内容 **加粗**`);
    assert.match(html, new RegExp(`md-alert-${kind.toLowerCase()}`));
    assert.match(html, /<strong>加粗<\/strong>/);
  }
});
