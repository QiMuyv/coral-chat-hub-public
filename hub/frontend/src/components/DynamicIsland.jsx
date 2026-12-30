import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Flag,
  GitBranch,
  Hourglass,
  MessageCircle,
  MessageCircleQuestion,
  Pause,
  Play,
  ShieldAlert,
  Sparkles,
  WifiOff,
  X,
} from 'lucide-react';

function renderToneIcon(iconKey, size = 15) {
  switch (iconKey) {
    case 'question':
      return <MessageCircleQuestion size={size} strokeWidth={2.1} />;
    case 'alert':
      return <AlertTriangle size={size} strokeWidth={2.1} />;
    case 'wifi-off':
      return <WifiOff size={size} strokeWidth={2.1} />;
    case 'shield-alert':
      return <ShieldAlert size={size} strokeWidth={2.1} />;
    case 'pause':
      return <Pause size={size} strokeWidth={2.2} />;
    case 'hourglass':
      return <Hourglass size={size} strokeWidth={2.1} />;
    case 'flag':
      return <Flag size={size} strokeWidth={2.1} />;
    case 'message':
      return <MessageCircle size={size} strokeWidth={2.1} />;
    case 'parallel':
      return <GitBranch size={size} strokeWidth={2.1} />;
    case 'working':
      return <Sparkles size={size} strokeWidth={2.1} />;
    case 'dot':
    default:
      return <span className="di-idle-dot" aria-hidden="true" />;
  }
}

function renderActionIcon(type) {
  switch (type) {
    case 'focus_composer':
      return <MessageCircle size={13} />;
    case 'open_report':
      return <Flag size={13} />;
    case 'resume':
      return <Play size={13} />;
    case 'dismiss_error':
    case 'dismiss_gate':
      return <X size={13} />;
    default:
      return null;
  }
}

function getSlotLabel(state) {
  if (state === 'working') return 'working…';
  if (state === 'arrived') return '已到达';
  return '待派发';
}

export default function DynamicIsland({
  island,
  RoleAvatar,
  roleMeta,
  onAction,
  roomKey,
  onOpenChange,
}) {
  const wrapRef = useRef(null);
  const [manualExpanded, setManualExpanded] = useState(false);
  const [collapsedKey, setCollapsedKey] = useState('');

  // Signature resets manual collapse if a new question/error arrives or room changes.
  const autoKey = island?.autoExpand
    ? `${roomKey || ''}|${island.key}|${(island.detailLines || []).join('\n')}`
    : '';

  useEffect(() => {
    setManualExpanded(false);
    setCollapsedKey('');
  }, [roomKey]);

  useEffect(() => {
    if (!island?.autoExpand) {
      setCollapsedKey('');
    }
  }, [island?.autoExpand]);

  const isExpanded = Boolean(
    island?.autoExpand ? collapsedKey !== autoKey : manualExpanded
  );

  useEffect(() => {
    if (typeof onOpenChange === 'function') {
      onOpenChange(isExpanded);
    }
  }, [isExpanded, onOpenChange]);

  useEffect(() => {
    if (!isExpanded) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        if (island?.autoExpand) {
          if (island.canCollapse !== false) setCollapsedKey(autoKey);
        } else {
          setManualExpanded(false);
        }
      }
    };
    const onPointerDown = (e) => {
      if (!wrapRef.current || wrapRef.current.contains(e.target)) return;
      // Keep auto-expanded owner-question card open on stray clicks outside;
      // user can still dismiss explicitly via its collapse button or Escape.
      if (!island?.autoExpand) {
        setManualExpanded(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [isExpanded, island?.autoExpand, island?.canCollapse, autoKey]);

  if (!island) return null;

  const isWorking = island.key === 'working';
  const isParallel = island.key === 'working_parallel';
  const isAlert = island.tone === 'danger' || island.key === 'needs_owner_input';
  const slots = Array.isArray(island.slots) ? island.slots : [];
  const activeAgent = island.agent || null;

  const toggleExpanded = () => {
    if (island.autoExpand) {
      if (collapsedKey === autoKey) {
        setCollapsedKey('');
      } else if (island.canCollapse !== false) {
        setCollapsedKey(autoKey);
      }
      return;
    }
    setManualExpanded((v) => !v);
  };

  const handleActionClick = (actionType) => {
    if (!actionType) return;
    if (actionType === 'focus_composer' && island.autoExpand) {
      setCollapsedKey(autoKey);
    } else if (actionType === 'open_report' || actionType === 'dismiss_error' || actionType === 'dismiss_gate' || actionType === 'resume') {
      setManualExpanded(false);
    }
    if (typeof onAction === 'function') {
      onAction(actionType);
    }
  };

  return (
    <div
      className="di-wrap"
      ref={wrapRef}
      data-tone={island.tone}
      data-key={island.key}
      data-expanded={isExpanded ? 'true' : 'false'}
    >
      <button
        type="button"
        className={`di-pill tone-${island.tone} key-${island.key}${island.showText ? ' has-text' : ' icon-only'}${isExpanded ? ' expanded' : ''}`}
        data-agent={activeAgent || undefined}
        aria-label={island.ariaLabel || island.label}
        aria-expanded={isExpanded}
        aria-haspopup="dialog"
        title={island.tooltip || island.label}
        onClick={toggleExpanded}
      >
        {isParallel && slots.length > 0 ? (
          <span className="di-parallel-group" aria-hidden="true">
            {slots.map((slot) => (
              <span
                key={slot.agent}
                className={`di-slot-avatar state-${slot.state}`}
                data-agent={slot.agent}
                title={`${roleMeta?.[slot.agent]?.label || slot.agent}: ${getSlotLabel(slot.state)}`}
              >
                <RoleAvatar role={slot.agent} size="sm" />
                <span className={`di-slot-dot state-${slot.state}`}>
                  {slot.state === 'arrived' ? <Check size={8} strokeWidth={3} /> : null}
                </span>
              </span>
            ))}
          </span>
        ) : isWorking && island.showText ? (
          <span className="di-working-content">
            {activeAgent && <RoleAvatar role={activeAgent} size="sm" />}
            <span className="di-working-label">{island.label}</span>
            <span className="di-wave" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
          </span>
        ) : (
          <span className="di-icon-content" aria-hidden="true">
            {renderToneIcon(island.icon, 16)}
            {island.key === 'needs_owner_input' && (
              <span className="di-attention-dot" />
            )}
          </span>
        )}
      </button>

      {isExpanded && (
        <div
          className={`di-popover tone-${island.tone}${island.autoExpand ? ' auto-open' : ''}`}
          role={isAlert ? 'alert' : 'dialog'}
          aria-live={island.key === 'needs_owner_input' || island.tone === 'danger' ? 'assertive' : 'polite'}
          aria-label={island.detailTitle || island.label}
        >
          <div className="di-popover-head">
            <div className="di-popover-title-row">
              {activeAgent ? (
                <RoleAvatar role={activeAgent} size="sm" />
              ) : (
                <span className={`di-popover-icon tone-${island.tone}`}>
                  {renderToneIcon(island.icon, 14)}
                </span>
              )}
              <strong className="di-popover-title">{island.detailTitle || island.label}</strong>
            </div>
            {island.canCollapse !== false && (
              <button
                type="button"
                className="di-collapse-btn"
                onClick={toggleExpanded}
                aria-label="收起状态详情"
                title="收起 (Esc)"
              >
                {island.autoExpand ? <ChevronUp size={14} /> : <X size={13} />}
              </button>
            )}
          </div>

          {slots.length > 0 && (
            <div className="di-popover-slots">
              {slots.map((slot) => (
                <div
                  key={slot.agent}
                  className={`di-popover-slot state-${slot.state}`}
                  data-agent={slot.agent}
                >
                  <RoleAvatar role={slot.agent} size="sm" />
                  <span className="di-popover-slot-name">
                    {roleMeta?.[slot.agent]?.label || slot.agent}
                  </span>
                  <span className={`di-popover-slot-badge state-${slot.state}`}>
                    {slot.state === 'working' && (
                      <span className="di-wave mini" aria-hidden="true">
                        <i />
                        <i />
                        <i />
                      </span>
                    )}
                    {slot.state === 'arrived' && <Check size={11} strokeWidth={2.6} />}
                    {getSlotLabel(slot.state)}
                  </span>
                </div>
              ))}
            </div>
          )}

          {Array.isArray(island.detailLines) && island.detailLines.length > 0 && (
            <div className="di-popover-body">
              {island.detailLines.map((line, idx) => (
                <p key={idx} className="di-popover-line">
                  {line}
                </p>
              ))}
            </div>
          )}

          {(island.action || (Array.isArray(island.secondaryActions) && island.secondaryActions.length > 0)) && (
            <div className="di-popover-actions">
              {island.action && (
                <button
                  type="button"
                  className={`btn btn-sm ${
                    island.key === 'needs_owner_input'
                      ? 'btn-warn'
                      : island.tone === 'emerald'
                      ? 'btn-success'
                      : island.tone === 'danger'
                      ? 'btn-danger'
                      : 'btn-primary'
                  }`}
                  onClick={() => handleActionClick(island.action.type)}
                >
                  {renderActionIcon(island.action.type)}
                  {island.action.label}
                </button>
              )}
              {Array.isArray(island.secondaryActions) &&
                island.secondaryActions.map((act) => (
                  <button
                    key={act.type}
                    type="button"
                    className="btn btn-sm"
                    onClick={() => handleActionClick(act.type)}
                  >
                    {renderActionIcon(act.type)}
                    {act.label}
                  </button>
                ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
