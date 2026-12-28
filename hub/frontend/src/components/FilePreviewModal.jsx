import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, FileCode2, FileText, Image as ImageIcon, X } from 'lucide-react';
import { CoralAPI } from '../api.js';
import { copyText, formatCopyPath, formatLineBadge } from '../utils/linkUtils.js';

function formatSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export default function FilePreviewModal({ target, roomId, token, mode, onClose, onNotify }) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [fileData, setFileData] = useState(null);
  const [imageUrl, setImageUrl] = useState('');
  const [copiedPath, setCopiedPath] = useState(false);
  const [copiedContent, setCopiedContent] = useState(false);
  const highlightLineRef = useRef(null);

  const copyPathValue = formatCopyPath(target);
  const lineBadge = formatLineBadge(target);

  useEffect(() => {
    if (!target) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose, target]);

  useEffect(() => {
    if (!target) return undefined;
    let cancelled = false;
    let createdUrl = '';

    setLoading(false);
    setError('');
    setFileData(null);
    setImageUrl('');

    if (mode !== 'live') {
      setError('当前为演示模式，只读文件预览需要连接 Live 后端。你仍可一键复制完整路径。');
      return undefined;
    }
    if (!roomId || !token) {
      setError('缺少房间上下文或 Bearer Token，无法拉取文件内容。');
      return undefined;
    }

    setLoading(true);
    const run = async () => {
      try {
        if (target.isImage) {
          const { blob } = await CoralAPI.fetchRoomFileRaw(roomId, target.cleanPath, token);
          if (cancelled) return;
          createdUrl = URL.createObjectURL(blob);
          setImageUrl(createdUrl);
        } else {
          const data = await CoralAPI.fetchRoomFileText(roomId, target.cleanPath, token);
          if (cancelled) return;
          setFileData(data);
        }
      } catch (err) {
        if (cancelled) return;
        setError(err?.message || '文件预览失败');
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    run();
    return () => {
      cancelled = true;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [mode, roomId, target, token]);

  const lines = useMemo(() => {
    if (!fileData || typeof fileData.content !== 'string') return [];
    // Normalize CRLF for clean visual line numbering while preserving original text on copy
    return fileData.content.replace(/\r\n/g, '\n').split('\n');
  }, [fileData]);

  useEffect(() => {
    if (highlightLineRef.current && fileData) {
      highlightLineRef.current.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }, [fileData]);

  if (!target) return null;

  const startLine = target.startLine || null;
  const endLine = target.endLine || startLine;

  const handleCopyPath = async () => {
    const ok = await copyText(copyPathValue);
    if (ok) {
      setCopiedPath(true);
      onNotify?.(`已复制路径：${copyPathValue}`);
      window.setTimeout(() => setCopiedPath(false), 1500);
    } else {
      onNotify?.('复制失败，请手动选中');
    }
  };

  const handleCopyContent = async () => {
    if (!fileData?.content) return;
    const ok = await copyText(fileData.content);
    if (ok) {
      setCopiedContent(true);
      onNotify?.('文件内容已复制');
      window.setTimeout(() => setCopiedContent(false), 1500);
    } else {
      onNotify?.('复制失败，请手动选中');
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal file-preview-modal"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={`预览文件 ${target.displayName}`}
      >
        <div className="fp-header">
          <div className="fp-title-block">
            <div className="fp-title-row">
              {target.isImage ? (
                <ImageIcon size={16} />
              ) : (
                <FileCode2 size={16} />
              )}
              <h3 className="fp-title">{fileData?.display_name || target.displayName}</h3>
              {fileData?.root_kind && (
                <span className={`fp-root-badge ${fileData.root_kind}`}>
                  {fileData.root_kind === 'hub'
                    ? 'hub 源码'
                    : fileData.root_kind === 'project'
                    ? '项目文档'
                    : fileData.root_kind === 'local'
                    ? '本地文件'
                    : 'workspace'}
                </span>
              )}
              {lineBadge && <span className="fp-line-badge">{lineBadge}</span>}
            </div>
            <div className="fp-path" title={fileData?.path || copyPathValue}>
              {fileData?.path || copyPathValue}
            </div>
          </div>

          <div className="fp-actions">
            <button type="button" className="btn btn-sm" onClick={handleCopyPath}>
              {copiedPath ? <Check size={13} /> : <Copy size={13} />}
              <span>{copiedPath ? '已复制路径' : '复制路径'}</span>
            </button>
            {fileData?.content && (
              <button type="button" className="btn btn-sm" onClick={handleCopyContent}>
                {copiedContent ? <Check size={13} /> : <FileText size={13} />}
                <span>{copiedContent ? '已复制全文' : '复制内容'}</span>
              </button>
            )}
            <button
              type="button"
              className="btn btn-sm"
              onClick={onClose}
              aria-label="关闭预览"
            >
              <X size={14} />
            </button>
          </div>
        </div>

        {fileData && (
          <div className="fp-meta-bar">
            <span>语言：<code>{fileData.language || 'text'}</code></span>
            <span>大小：<code>{formatSize(fileData.size_bytes)}</code></span>
            <span>行数：<code>{fileData.line_count ?? lines.length}</code></span>
            {fileData.sha256 && (
              <span title={fileData.sha256}>
                SHA-256：<code>{String(fileData.sha256).slice(0, 12)}…</code>
              </span>
            )}
            {fileData.truncated && (
              <span className="fp-truncated-tag">内容已截断</span>
            )}
          </div>
        )}

        <div className="fp-body">
          {loading && <div className="fp-state">正在读取文件（只读安全预览）…</div>}
          {!loading && error && (
            <div className="fp-state error">{error}</div>
          )}
          {!loading && !error && imageUrl && (
            <div className="fp-image-wrap">
              <img src={imageUrl} alt={target.displayName} />
            </div>
          )}
          {!loading && !error && fileData && (
            <div className="fp-code-scroll">
              <table className="fp-code-table">
                <tbody>
                  {lines.map((lineText, idx) => {
                    const lineNo = idx + 1;
                    const isHighlighted =
                      startLine !== null &&
                      lineNo >= startLine &&
                      lineNo <= (endLine || startLine);
                    const isAnchor = startLine !== null && lineNo === startLine;
                    return (
                      <tr
                        key={lineNo}
                        ref={isAnchor ? highlightLineRef : undefined}
                        className={isHighlighted ? 'is-highlighted' : undefined}
                      >
                        <td className="fp-ln">{lineNo}</td>
                        <td className="fp-code-cell">
                          {lineText === '' ? ' ' : lineText}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
