import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Check, ChevronRight, Lock, RefreshCw, X } from 'lucide-react';

const EFFORT_META = {
  off: { label: 'Off', desc: '关闭思考 · 最省' },
  low: { label: 'Low', desc: '轻量 · 推荐闲聊' },
  high: { label: 'High', desc: '深入 · 讨论均衡' },
  max: { label: 'Max', desc: '全力 · 编码/科研' },
};

const APPLY_SCOPE_LABEL = {
  next_turn: '下一轮生效',
  new_session_only: '仅新开会话可指定',
  restart: '重启后生效',
};

const FLYOUT_WIDTH = 212;
const FLYOUT_GAP = 8;

export function FourPointStarIcon({ size = 15, className = '' }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      aria-hidden="true"
    >
      <path
        d="M12 2L14.85 9.15L22 12L14.85 14.85L12 22L9.15 14.85L2 12L9.15 9.15L12 2Z"
        fill="currentColor"
      />
    </svg>
  );
}

function getEffortMeta(effort) {
  const key = String(effort || '').toLowerCase();
  return EFFORT_META[key] || { label: String(effort || ''), desc: '' };
}

function buildAvatar(RoleAvatar, agent) {
  if (RoleAvatar) {
    return <RoleAvatar role={agent.agent_id} size="sm" />;
  }
  return (
    <span className="model-avatar-fallback">
      {(agent.display_name || agent.agent_id || '?').slice(0, 1)}
    </span>
  );
}

export default function AgentModelDrawer({
  agents,
  loading,
  error,
  busyAgentId,
  canEdit,
  inFlightAgents = [],
  RoleAvatar,
  onRefresh,
  onSelect,
  onClose,
}) {
  const panelRef = useRef(null);
  const rowRefs = useRef({});
  const closeTimerRef = useRef(null);
  // { agentId, modelName, pinned }
  const [flyout, setFlyout] = useState(null);
  const [flyoutPos, setFlyoutPos] = useState({ top: 12, flipLeft: false });

  const list = Array.isArray(agents) ? agents : [];

  const clearCloseTimer = useCallback(() => {
    if (closeTimerRef.current) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => clearCloseTimer(), [clearCloseTimer]);

  const scheduleCloseFlyout = useCallback(() => {
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(() => {
      setFlyout((cur) => (cur && cur.pinned ? cur : null));
    }, 150);
  }, [clearCloseTimer]);

  // Resolve the active flyout agent object (if still present and unlocked)
  const flyoutAgent = useMemoAgent(list, flyout);

  const repositionFlyout = useCallback(() => {
    if (!flyout || !panelRef.current) return;
    const key = `${flyout.agentId}::${flyout.modelName}`;
    const rowEl = rowRefs.current[key];
    if (!rowEl) return;
    const panelRect = panelRef.current.getBoundingClientRect();
    const rowRect = rowEl.getBoundingClientRect();
    const spaceRight = window.innerWidth - panelRect.right;
    const flipLeft = spaceRight < FLYOUT_WIDTH + FLYOUT_GAP + 12;
    const rawTop = rowRect.top - panelRect.top - 6;
    const maxTop = Math.max(8, panelRect.height - 196);
    const clampedTop = Math.max(8, Math.min(rawTop, maxTop));
    setFlyoutPos({ top: clampedTop, flipLeft });
  }, [flyout]);

  useLayoutEffect(() => {
    if (!flyoutAgent) return undefined;
    repositionFlyout();
    const onResize = () => repositionFlyout();
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [flyoutAgent, repositionFlyout, list.length]);

  // Close flyout on Escape before closing the whole drawer
  useEffect(() => {
    if (!flyoutAgent) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setFlyout(null);
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [flyoutAgent]);

  const openFlyout = (agentId, modelName, { pinned = false } = {}) => {
    clearCloseTimer();
    setFlyout({ agentId, modelName, pinned });
  };

  const toggleFlyoutClick = (agentId, modelName) => {
    clearCloseTimer();
    setFlyout((cur) => {
      if (cur && cur.agentId === agentId && cur.modelName === modelName && cur.pinned) {
        return null;
      }
      return { agentId, modelName, pinned: true };
    });
  };

  return (
    <div
      className="model-drawer-panel"
      ref={panelRef}
      role="dialog"
      aria-label="房间模型与思考强度"
    >
      <div className="perm-drawer-head">
        <span className="model-drawer-title">
          <FourPointStarIcon size={14} className="model-title-star" />
          <span>模型与思考强度</span>
        </span>
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          {onRefresh && (
            <button
              type="button"
              className="btn btn-sm"
              style={{ padding: '2px 5px' }}
              disabled={loading}
              onClick={onRefresh}
              aria-label="刷新模型能力"
              title="刷新房间模型能力"
            >
              <RefreshCw size={11} className={loading ? 'spin-icon' : ''} />
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            style={{ padding: '2px 5px' }}
            onClick={onClose}
            aria-label="关闭模型抽屉"
            title="关闭模型抽屉"
          >
            <X size={11} />
          </button>
        </div>
      </div>

      <div className="model-drawer-sub">
        动态读取当前房间 Agent 能力 · 修改后下一次派发生效（不打断在途回合）
      </div>

      {error && (
        <div className="error-banner model-drawer-error">
          {error}
        </div>
      )}

      {loading && list.length === 0 ? (
        <div className="model-drawer-empty">正在读取当前房间模型能力…</div>
      ) : list.length === 0 ? (
        <div className="model-drawer-empty">当前房间暂无可展示的 Agent 模型配置。</div>
      ) : (
        <div className="model-agent-list">
          {list.map((agent) => {
            const locked = Boolean(agent.locked) || !agent.editable;
            const isBusy = busyAgentId === agent.agent_id;
            const isInFlight = inFlightAgents.includes(agent.agent_id);
            const models = Array.isArray(agent.available_models) ? agent.available_models : [];
            const efforts = Array.isArray(agent.available_efforts) ? agent.available_efforts : [];
            const canSwitchModel = Boolean(agent.can_switch_model) && models.length > 0;
            const canSwitchEffort = Boolean(agent.can_switch_effort) && efforts.length > 0;
            const level1Models = canSwitchModel
              ? models
              : agent.model
              ? [agent.model]
              : [];
            const scopeText = APPLY_SCOPE_LABEL[agent.apply_scope] || agent.apply_scope || '';

            return (
              <div
                key={agent.agent_id}
                className={`model-agent-card ${locked ? 'locked' : 'editable'}`}
              >
                <div className="model-agent-head">
                  <div className="model-agent-identity">
                    {buildAvatar(RoleAvatar, agent)}
                    <div className="model-agent-names">
                      <strong>{agent.display_name || agent.agent_id}</strong>
                      <span className="model-agent-adapter">
                        {agent.adapter || agent.provider || agent.agent_id}
                      </span>
                    </div>
                  </div>
                  <div className="model-agent-badges">
                    {agent.source === 'room' && (
                      <span className="model-pill source-room" title="当前房间自定义覆盖">
                        房间设置
                      </span>
                    )}
                    {locked ? (
                      <span
                        className="model-pill locked"
                        title={agent.lock_reason || '当前会话不可更改模型或强度'}
                      >
                        <Lock size={10} /> 已锁定
                      </span>
                    ) : (
                      <span className="model-pill live" title={scopeText}>
                        {scopeText || '可切换'}
                      </span>
                    )}
                  </div>
                </div>

                {locked ? (
                  <div className="model-locked-body">
                    <div className="model-locked-value">
                      <Lock size={12} className="model-lock-icon" />
                      <code>{agent.model || '默认模型'}</code>
                      {agent.reasoning_effort && (
                        <span className="model-effort-tag">
                          {getEffortMeta(agent.reasoning_effort).label}
                        </span>
                      )}
                    </div>
                    <div className="model-lock-reason">
                      {agent.lock_reason || '当前适配器仅支持新开会话时指定模型或强度'}
                    </div>
                  </div>
                ) : (
                  <div className="model-menu-root">
                    {level1Models.map((modelName) => {
                      const isCurrentModel = agent.model === modelName;
                      const isSubOpen =
                        canSwitchEffort &&
                        flyoutAgent &&
                        flyoutAgent.agent_id === agent.agent_id &&
                        flyout.modelName === modelName;
                      const rowKey = `${agent.agent_id}::${modelName}`;

                      return (
                        <div
                          key={modelName}
                          ref={(el) => {
                            if (el) rowRefs.current[rowKey] = el;
                            else delete rowRefs.current[rowKey];
                          }}
                          className={`model-level1-item ${isCurrentModel ? 'current' : ''} ${
                            isSubOpen ? 'expanded' : ''
                          }`}
                          onMouseEnter={() => {
                            if (canSwitchEffort) openFlyout(agent.agent_id, modelName, { pinned: false });
                          }}
                          onMouseLeave={() => {
                            if (canSwitchEffort) scheduleCloseFlyout();
                          }}
                        >
                          <div className="model-level1-row">
                            <button
                              type="button"
                              className="model-level1-btn"
                              disabled={isBusy}
                              onClick={() => {
                                if (canSwitchEffort) {
                                  toggleFlyoutClick(agent.agent_id, modelName);
                                } else if (canEdit && canSwitchModel && !isCurrentModel) {
                                  onSelect(agent.agent_id, { model: modelName });
                                }
                              }}
                              aria-haspopup={canSwitchEffort ? 'menu' : undefined}
                              aria-expanded={canSwitchEffort ? Boolean(isSubOpen) : undefined}
                            >
                              <span className="model-level1-left">
                                <code className="model-level1-name">{modelName}</code>
                                {isCurrentModel && agent.reasoning_effort && (
                                  <span className="model-inline-effort">
                                    {getEffortMeta(agent.reasoning_effort).label}
                                  </span>
                                )}
                              </span>
                              <span className="model-level1-right">
                                {isCurrentModel && (
                                  <span className="model-current-mark" title="当前模型">
                                    <Check size={12} />
                                  </span>
                                )}
                                {canSwitchEffort && (
                                  <ChevronRight size={13} className="model-submenu-arrow" />
                                )}
                              </span>
                            </button>
                            {canEdit && canSwitchModel && canSwitchEffort && !isCurrentModel && (
                              <button
                                type="button"
                                className="model-switch-only-btn"
                                disabled={isBusy}
                                onClick={() => onSelect(agent.agent_id, { model: modelName })}
                                title={`切换到 ${modelName}`}
                              >
                                切换
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                    {isInFlight && (
                      <div className="model-inflight-hint">
                        当前回合正在运行，新档位将在下一轮生效。
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {!canEdit && list.some((a) => !a.locked && a.editable) && (
        <div className="model-readonly-hint">仅主人角色可调整模型与思考强度。</div>
      )}

      {/* Side-expanding Level-2 Flyout Menu ("思考强度") */}
      {flyoutAgent && (
        <div
          className={`model-flyout-panel ${flyoutPos.flipLeft ? 'flip-left' : ''}`}
          style={{ top: flyoutPos.top }}
          role="menu"
          aria-label={`${flyout.modelName} 思考强度`}
          onMouseEnter={clearCloseTimer}
          onMouseLeave={scheduleCloseFlyout}
        >
          <div className="model-flyout-head">
            <span>思考强度</span>
            <code className="model-flyout-model">{flyout.modelName}</code>
          </div>
          <div className="model-flyout-list">
            {(flyoutAgent.available_efforts || []).map((eff) => {
              const meta = getEffortMeta(eff);
              const isCurrentModel = flyoutAgent.model === flyout.modelName;
              const isActive = isCurrentModel && flyoutAgent.reasoning_effort === eff;
              const isBusy = busyAgentId === flyoutAgent.agent_id;
              return (
                <button
                  key={eff}
                  type="button"
                  role="menuitemradio"
                  aria-checked={isActive}
                  className={`model-flyout-item ${isActive ? 'active' : ''}`}
                  disabled={!canEdit || isBusy || isActive}
                  onClick={() => {
                    const patch = { reasoning_effort: eff };
                    if (flyoutAgent.can_switch_model && !isCurrentModel) {
                      patch.model = flyout.modelName;
                    }
                    onSelect(flyoutAgent.agent_id, patch);
                    setFlyout(null);
                  }}
                  title={
                    !canEdit
                      ? '仅主人可修改思考强度'
                      : isActive
                      ? '当前已选中'
                      : `切换至 ${flyout.modelName} · ${meta.label}（${meta.desc}）`
                  }
                >
                  <div className="model-flyout-item-text">
                    <strong>{meta.label}</strong>
                    {meta.desc && <span>{meta.desc}</span>}
                  </div>
                  {isActive && <Check size={13} className="model-flyout-check" />}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

function useMemoAgent(list, flyout) {
  if (!flyout) return null;
  const ag = list.find((item) => item && item.agent_id === flyout.agentId);
  if (!ag || ag.locked || !ag.editable) return null;
  if (!Array.isArray(ag.available_efforts) || ag.available_efforts.length === 0) return null;
  return ag;
}
