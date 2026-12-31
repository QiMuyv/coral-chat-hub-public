import React, { useEffect, useMemo, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkBreaks from 'remark-breaks';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import rehypeHighlight from 'rehype-highlight';
import 'katex/dist/katex.min.css';
import {
  AlertTriangle,
  Check,
  Copy,
  ExternalLink,
  FileCode2,
  Flame,
  Image as ImageIcon,
  Info,
  Lightbulb,
  Link2,
  ShieldAlert,
  Sparkles,
} from 'lucide-react';
import { CoralAPI } from '../api.js';
import {
  classifyLinkUrl,
  copyText,
  extractGitHubAlert,
  extractPlainText,
  formatCopyPath,
  formatLineBadge,
  isHttpUrl,
  isRasterImagePath,
  parseFileTarget,
  remarkGuardInlineMath,
  safeUrlTransform,
} from '../utils/linkUtils.js';
import { normalizeMathMarkdown } from '../utils/mathUtils.js';

const REMARK_PLUGINS = [remarkGfm, remarkBreaks, remarkMath, remarkGuardInlineMath];
// IMPORTANT: rehypeKatex MUST run before rehypeHighlight so <code class="language-math">
// is transformed into KaTeX DOM before the syntax highlighter visits code blocks.
const REHYPE_PLUGINS = [
  [rehypeKatex, { throwOnError: false }],
  [rehypeHighlight, { detect: false, ignoreMissing: true }],
];

const ALERT_ICONS = {
  note: Info,
  tip: Lightbulb,
  important: Sparkles,
  warning: AlertTriangle,
  caution: Flame,
};

class MarkdownErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidUpdate(prevProps) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.hasError) {
      this.setState({ hasError: false });
    }
  }

  render() {
    if (this.state.hasError) {
      return (
        <pre className="bubble-content bubble-raw" title="Markdown 渲染异常，已回退为原文">
          {this.props.fallback}
        </pre>
      );
    }
    return this.props.children;
  }
}

function CodeBlock({ children, onNotify }) {
  const [copied, setCopied] = useState(false);

  const codeChild = useMemo(() => {
    const arr = Array.isArray(children) ? children : [children];
    return arr.find((c) => React.isValidElement(c)) || arr[0];
  }, [children]);

  const language = useMemo(() => {
    const cls = codeChild?.props?.className || '';
    const m = String(cls).match(/language-([a-zA-Z0-9_+#.-]+)/);
    return m ? m[1] : 'text';
  }, [codeChild]);

  const handleCopy = async () => {
    const raw = extractPlainText(codeChild?.props?.children ?? children).replace(/\n$/, '');
    const ok = await copyText(raw);
    if (ok) {
      setCopied(true);
      onNotify?.('代码已复制');
      window.setTimeout(() => setCopied(false), 1500);
    } else {
      onNotify?.('复制失败，请手动选中');
    }
  };

  return (
    <div className={`md-code-block${language === 'diff' ? ' is-diff' : ''}`}>
      <div className="md-code-header">
        <span className="md-code-lang">{language}</span>
        <button
          type="button"
          className="md-code-copy"
          onClick={handleCopy}
          title="复制代码"
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          <span>{copied ? '已复制' : '复制'}</span>
        </button>
      </div>
      <pre className="md-code-pre">{children}</pre>
    </div>
  );
}

function MarkdownImage({ src, alt, mode, roomId, token, onOpenFile }) {
  const [blobUrl, setBlobUrl] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    return () => {
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    };
  }, [blobUrl]);

  const trimmed = String(src || '').trim();
  const label = alt || trimmed || '图片';

  // External image: never auto-load (strict zero external requests + privacy)
  if (isHttpUrl(trimmed)) {
    return (
      <a
        href={trimmed}
        target="_blank"
        rel="noopener noreferrer"
        className="md-image-placeholder"
        title="为保持零外链与隐私保护，外链图片默认不自动加载"
      >
        <ImageIcon size={13} />
        <span>外链图片已拦截：{label}</span>
        <ExternalLink size={11} />
      </a>
    );
  }

  const target = parseFileTarget(trimmed);
  if (!trimmed || !isRasterImagePath(target.cleanPath)) {
    return (
      <span className="md-image-placeholder blocked" title="不支持或已拦截的图片地址">
        <ShieldAlert size={13} />
        <span>已拦截非光栅/不安全图片：{label}</span>
      </span>
    );
  }

  if (blobUrl) {
    return (
      <figure className="md-local-image">
        <img src={blobUrl} alt={label} />
        {alt && <figcaption>{alt}</figcaption>}
      </figure>
    );
  }

  const handleLoadLocal = async () => {
    if (mode !== 'live' || !roomId || !token) {
      setError('本地图片预览需连接 Live 后端');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const { blob } = await CoralAPI.fetchRoomFileRaw(roomId, target.cleanPath, token);
      const url = URL.createObjectURL(blob);
      setBlobUrl(url);
    } catch (err) {
      setError(err?.message || '图片加载失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <span className="md-image-loader-wrap">
      <button
        type="button"
        className="md-image-placeholder interactive"
        onClick={handleLoadLocal}
        disabled={loading}
        title={formatCopyPath(target)}
      >
        <ImageIcon size={13} />
        <span>{loading ? '正在加载本地图片…' : `加载本地图片：${target.displayName}`}</span>
      </button>
      {mode === 'live' && onOpenFile && (
        <button
          type="button"
          className="md-image-modal-btn"
          onClick={() => onOpenFile(target)}
          title="在预览窗口中查看"
        >
          弹窗查看
        </button>
      )}
      {error && <span className="md-image-error">{error}</span>}
    </span>
  );
}

function MarkdownBubbleInner({ content, showRaw, onOpenFile, onNotify, mode, roomId, token }) {
  const safeContent = typeof content === 'string' ? content : String(content ?? '');

  const components = useMemo(
    () => ({
      a({ href, children }) {
        const info = classifyLinkUrl(href);
        if (info.type === 'external') {
          return (
            <a
              href={info.safeUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="md-link"
            >
              {children}
              <ExternalLink size={11} className="md-link-icon" aria-hidden="true" />
            </a>
          );
        }
        if (info.type === 'anchor') {
          return (
            <a href={info.safeUrl} className="md-link">
              {children}
            </a>
          );
        }
        if (info.type === 'file') {
          const copyValue = formatCopyPath(info.target);
          const lineBadge = formatLineBadge(info.target);
          return (
            <span className="md-file-chip-wrap">
              <button
                type="button"
                className="md-file-chip"
                onClick={() => onOpenFile?.(info.target)}
                title={`点击预览：${copyValue}`}
              >
                <FileCode2 size={12} />
                <span className="md-file-chip-label">{children}</span>
                {lineBadge && <span className="md-file-chip-line">{lineBadge}</span>}
              </button>
              <button
                type="button"
                className="md-chip-copy-btn"
                onClick={async (e) => {
                  e.stopPropagation();
                  const ok = await copyText(copyValue);
                  onNotify?.(ok ? `已复制路径：${copyValue}` : '复制失败，请手动选中');
                }}
                title={`复制路径：${copyValue}`}
                aria-label={`复制路径 ${copyValue}`}
              >
                <Copy size={11} />
              </button>
            </span>
          );
        }
        if (info.type === 'platform') {
          return (
            <button
              type="button"
              className="md-platform-chip"
              onClick={async () => {
                const ok = await copyText(info.raw);
                onNotify?.(ok ? `已复制平台引用：${info.raw}` : '复制失败，请手动选中');
              }}
              title={`${info.scheme}:// 为平台私有链接，网页端暂不支持跳转；点击复制原引用`}
            >
              <Link2 size={11} />
              <span>{children}</span>
            </button>
          );
        }
        return (
          <span className="md-blocked-link" title="已拦截不安全的链接协议">
            <ShieldAlert size={11} />
            <span>{children}</span>
          </span>
        );
      },
      pre({ children }) {
        return <CodeBlock onNotify={onNotify}>{children}</CodeBlock>;
      },
      code({ className, children, ...props }) {
        const isBlock = typeof className === 'string' && className.includes('language-');
        if (isBlock) {
          return (
            <code className={className} {...props}>
              {children}
            </code>
          );
        }
        return (
          <code className="md-inline-code" {...props}>
            {children}
          </code>
        );
      },
      blockquote({ children }) {
        const alert = extractGitHubAlert(children);
        if (alert) {
          const Icon = ALERT_ICONS[alert.type] || Info;
          return (
            <div className={`md-alert md-alert-${alert.type}`} role="note">
              <div className="md-alert-title">
                <Icon size={13} />
                <span>{alert.title}</span>
              </div>
              <div className="md-alert-body">
                {alert.firstParagraphChildren && <p>{alert.firstParagraphChildren}</p>}
                {alert.restChildren}
              </div>
            </div>
          );
        }
        return <blockquote className="md-blockquote">{children}</blockquote>;
      },
      table({ children }) {
        return (
          <div className="md-table-wrap">
            <table className="md-table">{children}</table>
          </div>
        );
      },
      img({ src, alt }) {
        return (
          <MarkdownImage
            src={src}
            alt={alt}
            mode={mode}
            roomId={roomId}
            token={token}
            onOpenFile={onOpenFile}
          />
        );
      },
      input({ type, checked, ...props }) {
        if (type === 'checkbox') {
          return (
            <input
              type="checkbox"
              className="md-task-checkbox"
              checked={Boolean(checked)}
              disabled
              readOnly
              {...props}
            />
          );
        }
        return <input type={type} disabled readOnly {...props} />;
      },
    }),
    [mode, onNotify, onOpenFile, roomId, token]
  );

  const normalizedContent = useMemo(
    () => normalizeMathMarkdown(safeContent),
    [safeContent]
  );

  if (showRaw) {
    return <pre className="bubble-content bubble-raw">{safeContent}</pre>;
  }

  return (
    <MarkdownErrorBoundary fallback={safeContent} resetKey={safeContent}>
      <div className="bubble-content bubble-markdown">
        <ReactMarkdown
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={REHYPE_PLUGINS}
          urlTransform={safeUrlTransform}
          components={components}
        >
          {normalizedContent}
        </ReactMarkdown>
      </div>
    </MarkdownErrorBoundary>
  );
}

const MarkdownBubble = React.memo(MarkdownBubbleInner);
export default MarkdownBubble;
