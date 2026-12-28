import test from 'node:test';
import assert from 'node:assert/strict';
import {
  classifyLinkUrl,
  extractGitHubAlert,
  formatCopyPath,
  formatLineBadge,
  isRasterImagePath,
  parseFileTarget,
  safeUrlTransform,
} from '../src/utils/linkUtils.js';

test('safeUrlTransform allows web and intercepted schemes, blocks dangerous schemes', () => {
  assert.equal(safeUrlTransform('https://example.com/a?b=1'), 'https://example.com/a?b=1');
  assert.equal(safeUrlTransform('http://127.0.0.1:5173'), 'http://127.0.0.1:5173');
  assert.equal(safeUrlTransform('mailto:test@example.com'), 'mailto:test@example.com');
  assert.equal(safeUrlTransform('#section-1'), '#section-1');
  assert.equal(
    safeUrlTransform('file:///D:/demo/project/hub/frontend/src/App.jsx#L10-L20'),
    'file:///D:/demo/project/hub/frontend/src/App.jsx#L10-L20'
  );
  assert.equal(safeUrlTransform('conversation://abc-123'), 'conversation://abc-123');
  assert.equal(safeUrlTransform('sidecar://viewer'), 'sidecar://viewer');
  assert.equal(safeUrlTransform('docs/results.csv'), 'docs/results.csv');
  assert.equal(safeUrlTransform('D:\\demo\\project\\hub\\API_CONTRACT.md'), 'D:\\demo\\project\\hub\\API_CONTRACT.md');

  // Blocked XSS / dangerous schemes
  assert.equal(safeUrlTransform('javascript:alert(1)'), '');
  assert.equal(safeUrlTransform('JAVASCRIPT:alert(1)'), '');
  assert.equal(safeUrlTransform('data:text/html,<script>alert(1)</script>'), '');
  assert.equal(safeUrlTransform('vbscript:msgbox(1)'), '');
  assert.equal(safeUrlTransform('blob:http://localhost/xyz'), '');
  assert.equal(safeUrlTransform('//evil.example.com/steal'), '');
  assert.equal(safeUrlTransform('customscheme:payload'), '');
  assert.equal(safeUrlTransform('foo\0bar'), '');
});

test('classifyLinkUrl categorizes external, file, platform, anchor, and blocked links', () => {
  assert.deepEqual(classifyLinkUrl('https://github.com/org/repo'), {
    type: 'external',
    safeUrl: 'https://github.com/org/repo',
  });
  assert.equal(classifyLinkUrl('javascript:alert(1)').type, 'blocked');
  assert.equal(classifyLinkUrl('data:image/svg+xml,<svg/>').type, 'blocked');
  assert.equal(classifyLinkUrl('#heading').type, 'anchor');

  const fileRes = classifyLinkUrl('file:///D:/demo/project/hub/frontend/src/App.jsx#L2310-L2325');
  assert.equal(fileRes.type, 'file');
  assert.equal(fileRes.target.cleanPath, 'D:\\demo\\project\\hub\\frontend\\src\\App.jsx');
  assert.equal(fileRes.target.startLine, 2310);
  assert.equal(fileRes.target.endLine, 2325);
  assert.equal(formatLineBadge(fileRes.target), 'L2310-2325');
  assert.equal(
    formatCopyPath(fileRes.target),
    'D:\\demo\\project\\hub\\frontend\\src\\App.jsx#L2310-L2325'
  );

  const convRes = classifyLinkUrl('conversation://c9e5ac15');
  assert.deepEqual(convRes, {
    type: 'platform',
    scheme: 'conversation',
    raw: 'conversation://c9e5ac15',
  });
  const sidecarRes = classifyLinkUrl('sidecar://structure');
  assert.deepEqual(sidecarRes, {
    type: 'platform',
    scheme: 'sidecar',
    raw: 'sidecar://structure',
  });
});

test('parseFileTarget handles percent-encoding, single line, reversed ranges, and Windows :line', () => {
  const t1 = parseFileTarget('file:///D:/my%20dir/demo.py#L42');
  assert.equal(t1.cleanPath, 'D:\\my dir\\demo.py');
  assert.equal(t1.displayName, 'demo.py');
  assert.equal(t1.startLine, 42);
  assert.equal(t1.endLine, 42);
  assert.equal(formatLineBadge(t1), 'L42');

  const t2 = parseFileTarget('D:\\demo\\project\\hub\\backend\\main.py:20-10');
  assert.equal(t2.cleanPath, 'D:\\demo\\project\\hub\\backend\\main.py');
  assert.equal(t2.startLine, 10);
  assert.equal(t2.endLine, 20);

  const t3 = parseFileTarget('figures/loss.png');
  assert.equal(t3.isImage, true);
  assert.equal(t3.displayName, 'loss.png');
});

test('isRasterImagePath allows raster images only and blocks svg', () => {
  assert.equal(isRasterImagePath('a/b.png'), true);
  assert.equal(isRasterImagePath('a/b.JPG'), true);
  assert.equal(isRasterImagePath('a/b.jpeg'), true);
  assert.equal(isRasterImagePath('a/b.webp'), true);
  assert.equal(isRasterImagePath('a/b.gif'), true);
  assert.equal(isRasterImagePath('a/b.svg'), false);
  assert.equal(isRasterImagePath('a/b.svgz'), false);
  assert.equal(isRasterImagePath('a/b.html'), false);
});

test('extractGitHubAlert parses NOTE/TIP/IMPORTANT/WARNING/CAUTION blockquotes', () => {
  const fakeP = {
    type: 'p',
    props: {
      children: ['[!WARNING]\n', { type: 'br' }, '不要直接改 lockfile'],
    },
  };
  const parsed = extractGitHubAlert([fakeP]);
  assert.ok(parsed);
  assert.equal(parsed.type, 'warning');
  assert.equal(parsed.key, 'WARNING');
  assert.deepEqual(parsed.firstParagraphChildren, ['不要直接改 lockfile']);

  const singleLine = {
    type: 'p',
    props: { children: '[!TIP] 试试 Ctrl+K' },
  };
  const parsed2 = extractGitHubAlert([singleLine]);
  assert.ok(parsed2);
  assert.equal(parsed2.type, 'tip');
  assert.deepEqual(parsed2.firstParagraphChildren, ['试试 Ctrl+K']);

  const normalQuote = {
    type: 'p',
    props: { children: '普通引用段落' },
  };
  assert.equal(extractGitHubAlert([normalQuote]), null);
});
