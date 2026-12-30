/**
 * Pure state selector for the header Dynamic Island (Stage 11, B-011).
 *
 * Inputs mirror the state already derived in App.jsx; no React / DOM / network
 * dependencies so every branch can be unit-tested with `node --test`.
 *
 * Frozen priority (seq=181):
 *   needs_owner_input > error > ws_offline(live) > gate_fail >
 *   working_parallel > working > paused_error > paused_limit > paused_owner >
 *   completed > waiting_owner > idle
 */

const ROLE_LABELS = {
  owner: '主人',
  xiaoqi: '小七',
  xiaoyu: '小雨',
};

const DEFAULT_AGENTS = ['xiaoqi', 'xiaoyu'];

const SLOT_STATE_LABELS = {
  working: '执行中',
  arrived: '已到达',
  idle: '待派发',
};

function normalizeAgent(value) {
  if (typeof value !== 'string') return null;
  const agent = value.trim().toLowerCase();
  return agent === 'xiaoqi' || agent === 'xiaoyu' ? agent : null;
}

function normalizeAgents(value) {
  if (!Array.isArray(value)) return [...DEFAULT_AGENTS];
  const unique = [];
  for (const item of value) {
    if (typeof item !== 'string') continue;
    const agent = item.trim().toLowerCase();
    if (agent && !unique.includes(agent)) unique.push(agent);
  }
  return unique.length > 0 ? unique : [...DEFAULT_AGENTS];
}

function normalizeSpeakers(value) {
  if (Array.isArray(value)) {
    const unique = [];
    for (const item of value) {
      if (typeof item !== 'string') continue;
      const agent = item.trim().toLowerCase();
      if (agent && !unique.includes(agent)) unique.push(agent);
    }
    return unique;
  }
  if (typeof value === 'string' && value.trim()) {
    return [value.trim().toLowerCase()];
  }
  return [];
}

function roleLabel(agent) {
  return ROLE_LABELS[agent] || agent || 'AI';
}

function buildSlots({ agents, speakers, arrived, workingAgent, status }) {
  const activelyWorking = status === 'RUNNING';
  return agents.map((agent) => {
    let state = 'idle';
    if (activelyWorking && (speakers.includes(agent) || workingAgent === agent)) {
      state = 'working';
    } else if (arrived[agent]) {
      state = 'arrived';
    }
    return { agent, state };
  });
}

function buildState({
  key,
  tone,
  icon,
  showText = false,
  agent = null,
  label,
  tooltip,
  ariaLabel,
  autoExpand = false,
  canCollapse = true,
  detailTitle,
  detailLines = [],
  slots,
  action = null,
  secondaryActions = [],
}) {
  const finalTooltip = tooltip || label;
  const finalAriaLabel =
    ariaLabel ||
    `灵动岛：${label}${finalTooltip && finalTooltip !== label ? `，${finalTooltip}` : ''}`;
  return {
    key,
    tone,
    icon,
    showText,
    agent,
    label,
    ariaLabel: finalAriaLabel,
    tooltip: finalTooltip,
    autoExpand,
    canCollapse,
    detailTitle,
    detailLines: detailLines.filter(
      (line) => typeof line === 'string' && line.trim().length > 0
    ),
    slots,
    action,
    secondaryActions,
  };
}

/**
 * @param {object} input
 * @param {object|null} [input.activeRoom]
 * @param {boolean} [input.isChatRoom]
 * @param {'sync'|'async_window'} [input.collabMode]
 * @param {object} [input.collabState]
 * @param {string[]} [input.activeSpeakers]
 * @param {string[]} [input.requiredAgents]
 * @param {Record<string, unknown>} [input.arrivedMap]
 * @param {string|null} [input.thinkingAgent]
 * @param {boolean} [input.waitingForOwner]
 * @param {boolean} [input.wsConnected]
 * @param {'live'|'demo'} [input.mode]
 * @param {object|null} [input.gateInfo]
 * @param {string|null} [input.errorMsg]
 * @param {boolean} [input.hasReportData]
 * @param {boolean} [input.isCompletedReport]
 */
export function selectDynamicIslandState(input = {}) {
  const {
    activeRoom = null,
    isChatRoom,
    collabMode,
    collabState,
    activeSpeakers,
    requiredAgents,
    arrivedMap,
    thinkingAgent,
    waitingForOwner,
    wsConnected,
    mode,
    gateInfo,
    errorMsg,
    hasReportData,
    isCompletedReport,
  } = input || {};

  const room = activeRoom;
  const status = String(room?.status || '').toUpperCase();
  const roomIsChat =
    isChatRoom === undefined ? room?.room_type === 'chat' : Boolean(isChatRoom);
  const effectiveCollabMode =
    collabMode !== undefined ? collabMode : room?.collab_mode;
  const isAsyncWindow = !roomIsChat && effectiveCollabMode === 'async_window';

  const collab =
    collabState && typeof collabState === 'object'
      ? collabState
      : room?.collab_state && typeof room.collab_state === 'object'
      ? room.collab_state
      : {};

  const agents = normalizeAgents(requiredAgents ?? collab.required_agents);
  const speakers = normalizeSpeakers(
    activeSpeakers ?? room?.active_speakers ?? room?.active_speaker
  );
  const arrived =
    arrivedMap && typeof arrivedMap === 'object'
      ? arrivedMap
      : collab.arrived && typeof collab.arrived === 'object'
      ? collab.arrived
      : {};

  const explicitWorkingAgent = normalizeAgent(thinkingAgent);
  const resolvedWorkingAgent =
    explicitWorkingAgent || normalizeAgent(speakers[0]) || null;

  const waitingOwnerFlag =
    waitingForOwner === undefined
      ? status === 'PAUSED_NEEDS_OWNER_INPUT' ||
        (roomIsChat &&
          (Boolean(room?.waiting_for_owner) ||
            (status === 'RUNNING' &&
              speakers.length === 0 &&
              !resolvedWorkingAgent)))
      : Boolean(waitingForOwner);

  // Slots are only meaningful inside an async parallel window; other states
  // return an empty array so expanded cards stay uncluttered.
  const slots = [];

  const turnCount =
    room?.turn_count ?? room?.turns ?? room?.turn ?? null;
  const maxTurns = room?.max_turns ?? room?.maxTurns ?? null;
  const stage = room?.current_stage ?? room?.stage ?? null;
  const turnText =
    turnCount !== null && maxTurns !== null
      ? `轮次：${turnCount}/${maxTurns}${stage !== null ? ` · S${stage}` : ''}`
      : stage !== null
      ? `阶段：S${stage}`
      : null;

  const trimmedError =
    typeof errorMsg === 'string'
      ? errorMsg.trim()
      : errorMsg
      ? String(errorMsg).trim()
      : '';
  const gateFailed = Boolean(gateInfo && gateInfo.ok === false);
  const isLive = mode === 'live';

  // 1. Owner input request (auto-expanded amber card).
  if (status === 'PAUSED_NEEDS_OWNER_INPUT') {
    const asker =
      normalizeAgent(room?.owner_input_asker) ||
      normalizeAgent(collab.owner_input_asker);
    const askerLabel = asker ? roleLabel(asker) : 'AI';
    const question = String(
      room?.owner_question || collab.owner_question || ''
    ).trim();
    const fallbackQuestion =
      '请主人查看上方最新回复并补充指示；可直接发消息并点「发送并恢复」。';
    const detailLines = [];
    if (asker) detailLines.push(`提问方：${askerLabel}`);
    detailLines.push(`问题：${question || fallbackQuestion}`);
    detailLines.push('房间已自动暂停；回复后可点击「发送并恢复」。');
    return buildState({
      key: 'needs_owner_input',
      tone: 'amber',
      icon: 'question',
      showText: false,
      agent: asker,
      label: '等待主人回复',
      tooltip: question ? `${askerLabel}：${question}` : fallbackQuestion,
      autoExpand: true,
      canCollapse: true,
      detailTitle: '需要主人回复',
      detailLines,
      slots,
      action: { type: 'focus_composer', label: '回复' },
      secondaryActions: [],
    });
  }

  // 2. API / WebSocket error banner state.
  if (trimmedError) {
    return buildState({
      key: 'error',
      tone: 'danger',
      icon: 'alert',
      showText: false,
      agent: null,
      label: '出错了',
      tooltip: trimmedError,
      autoExpand: false,
      canCollapse: true,
      detailTitle: '接口 / 实时错误',
      detailLines: [trimmedError],
      slots,
      action: null,
      secondaryActions: [{ type: 'dismiss_error', label: '清除错误' }],
    });
  }

  // 3. Live WebSocket disconnected (never reported in demo mode).
  if (isLive && wsConnected === false) {
    return buildState({
      key: 'ws_offline',
      tone: 'muted',
      icon: 'wifi-off',
      showText: false,
      agent: null,
      label: '实时连接已断开',
      tooltip: 'WebSocket 连接中断，正在自动重连',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '实时连接已断开',
      detailLines: [
        '无法接收实时消息，正在尝试重连；如长时间未恢复，请检查后端并刷新页面。',
      ],
      slots,
      action: null,
      secondaryActions: [],
    });
  }

  // 4. Protocol gate check failed.
  if (gateFailed) {
    const codes = Array.isArray(gateInfo.error_codes)
      ? gateInfo.error_codes.filter(Boolean)
      : [];
    const stale = Array.isArray(gateInfo.stale_hids)
      ? gateInfo.stale_hids.filter(Boolean)
      : [];
    const errors = Array.isArray(gateInfo.errors)
      ? gateInfo.errors.filter(Boolean).map((item) => String(item))
      : [];
    const detailLines = [];
    if (codes.length > 0) detailLines.push(`错误码：${codes.join('、')}`);
    if (stale.length > 0) detailLines.push(`过期哈希：${stale.join('、')}`);
    for (const err of errors.slice(0, 4)) detailLines.push(err);
    if (errors.length > 4) {
      detailLines.push(`另有 ${errors.length - 4} 条错误，详见门禁日志。`);
    }
    if (gateInfo.has_protocol_files === false) {
      detailLines.push('未找到协议清单文件，请先补齐协议文件。');
    }
    if (typeof gateInfo.checked_files === 'number') {
      detailLines.push(`已校验 ${gateInfo.checked_files} 个哈希文件`);
    }
    if (detailLines.length === 0) {
      detailLines.push('协议门禁体检未通过，点击门禁体检查看详情。');
    }
    return buildState({
      key: 'gate_fail',
      tone: 'danger',
      icon: 'shield-alert',
      showText: false,
      agent: null,
      label: '协议门禁拦截',
      tooltip: codes.length
        ? `门禁未通过：${codes.join('、')}`
        : '协议门禁未通过，点击查看详情',
      autoExpand: true,
      canCollapse: true,
      detailTitle: '协议门禁体检未通过',
      detailLines,
      slots,
      action: null,
      secondaryActions: [{ type: 'dismiss_gate', label: '清除门禁提示' }],
    });
  }

  // 5. Async parallel window actively running.
  if (isAsyncWindow && status === 'RUNNING') {
    const parallelSlots = buildSlots({
      agents,
      speakers,
      arrived,
      workingAgent: resolvedWorkingAgent,
      status,
    });
    const windowId =
      collab.window_id || room?.window_id || room?.barrier_id || 'W-1';
    const barrierId = collab.barrier_id || room?.barrier_id || '';
    const closer =
      normalizeAgent(collab.closer) || normalizeAgent(room?.closer);
    const detailLines = [
      `窗口：${windowId}${barrierId ? ` · ${barrierId}` : ''}`,
    ];
    for (const slot of parallelSlots) {
      detailLines.push(
        `${roleLabel(slot.agent)}：${SLOT_STATE_LABELS[slot.state] || slot.state}`
      );
    }
    if (closer) detailLines.push(`Closer：${roleLabel(closer)}`);
    const workingNames = parallelSlots
      .filter((slot) => slot.state === 'working')
      .map((slot) => roleLabel(slot.agent));
    const arrivedCount = parallelSlots.filter(
      (slot) => slot.state === 'arrived'
    ).length;
    const tooltip =
      workingNames.length > 0
        ? `${workingNames.join('、')} 正在并行执行`
        : arrivedCount > 0
        ? `${arrivedCount}/${parallelSlots.length} 已到达汇合点`
        : `${windowId}${barrierId ? ` · ${barrierId}` : ''}`;
    return buildState({
      key: 'working_parallel',
      tone: 'blue',
      icon: 'parallel',
      showText: true,
      agent: null,
      label: '并行协作中',
      tooltip,
      autoExpand: false,
      canCollapse: true,
      detailTitle: '异步并行窗口',
      detailLines,
      slots: parallelSlots,
      action: null,
      secondaryActions: [],
    });
  }

  // 6. Single agent working.
  if (status === 'RUNNING' && !waitingOwnerFlag) {
    const agent = resolvedWorkingAgent;
    const agentLabel = agent ? roleLabel(agent) : 'AI';
    const label = `${agentLabel} working…`;
    const detailLines = [];
    if (agent) detailLines.push(`当前执笔：${agentLabel}`);
    if (turnText) detailLines.push(turnText);
    detailLines.push('正在执笔思考，请稍候…');
    const tone =
      agent === 'xiaoqi' ? 'coral' : agent === 'xiaoyu' ? 'cyan' : 'blue';
    return buildState({
      key: 'working',
      tone,
      icon: 'working',
      showText: true,
      agent,
      label,
      tooltip: agent ? `${agentLabel}正在执笔思考…` : '正在执行任务…',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '正在工作',
      detailLines,
      slots,
      action: null,
      secondaryActions: [],
    });
  }

  // 7. Room paused because of an error.
  if (status === 'PAUSED_ERROR') {
    const detailLines = ['房间因执行错误自动暂停（PAUSED_ERROR）。'];
    if (turnText) detailLines.push(turnText);
    detailLines.push('请检查后端 / 适配器状态，然后点击「恢复房间」。');
    return buildState({
      key: 'paused_error',
      tone: 'danger',
      icon: 'alert',
      showText: false,
      agent: null,
      label: '错误暂停',
      tooltip: '房间因执行错误暂停，点击查看详情',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '房间因错误暂停',
      detailLines,
      slots,
      action: { type: 'resume', label: '恢复房间' },
      secondaryActions: [],
    });
  }

  // 8. Room paused at the turn limit.
  if (status === 'PAUSED_LIMIT') {
    const detailLines = [];
    if (turnCount !== null && maxTurns !== null) {
      detailLines.push(
        `已使用 ${turnCount}/${maxTurns} 轮${stage !== null ? `（S${stage}）` : ''}。`
      );
    }
    detailLines.push('已达到轮次上限；可追加轮次或查看阶段汇报。');
    return buildState({
      key: 'paused_limit',
      tone: 'amber',
      icon: 'hourglass',
      showText: false,
      agent: null,
      label: '轮次已满',
      tooltip: '已到轮次上限，点击查看详情',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '轮次上限已暂停',
      detailLines,
      slots,
      action: hasReportData
        ? { type: 'open_report', label: '查看阶段汇报' }
        : null,
      secondaryActions: [],
    });
  }

  // 9. Room paused by owner.
  if (status === 'PAUSED_BY_OWNER') {
    const detailLines = ['房间已被主人暂停（PAUSED_BY_OWNER）。'];
    if (turnText) detailLines.push(turnText);
    detailLines.push('主人仍可发送补充消息；恢复后双方将收到未读消息。');
    return buildState({
      key: 'paused_owner',
      tone: 'muted',
      icon: 'pause',
      showText: false,
      agent: null,
      label: '已暂停',
      tooltip: '房间已暂停，点击查看详情',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '房间已暂停',
      detailLines,
      slots,
      action: { type: 'resume', label: '恢复房间' },
      secondaryActions: [],
    });
  }

  // 10. Completed room / report.
  if (status === 'COMPLETED' || Boolean(isCompletedReport)) {
    const detailLines = [
      `房间已结案${stage !== null ? `（第 ${stage} 阶段）` : ''}。`,
    ];
    detailLines.push('可查看结案汇报或汇总归档。');
    return buildState({
      key: 'completed',
      tone: 'emerald',
      icon: 'flag',
      showText: false,
      agent: null,
      label: '已结案',
      tooltip: '任务已结案，点击查看汇报',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '任务已结案',
      detailLines,
      slots,
      action: {
        type: 'open_report',
        label: isCompletedReport ? '查看结案汇报' : '查看阶段汇报',
      },
      secondaryActions: [],
    });
  }

  // 11. Waiting for the owner (e.g. chat room created without auto_start).
  if (waitingOwnerFlag) {
    return buildState({
      key: 'waiting_owner',
      tone: 'blue',
      icon: 'message',
      showText: false,
      agent: null,
      label: '等待主人',
      tooltip: '等待主人发话后继续',
      autoExpand: false,
      canCollapse: true,
      detailTitle: '等待主人',
      detailLines: [
        roomIsChat
          ? '自由聊天室正在等待主人发话后启动。'
          : '房间正在等待主人回复或发话。',
      ],
      slots,
      action: { type: 'focus_composer', label: '发消息' },
      secondaryActions: [],
    });
  }

  // 12. Idle / no active room / unknown draft state.
  return buildState({
    key: 'idle',
    tone: 'muted',
    icon: 'dot',
    showText: false,
    agent: null,
    label: '空闲',
    tooltip: room ? '当前没有运行中的任务' : '请选择或创建一个房间',
    autoExpand: false,
    canCollapse: Boolean(room),
    detailTitle: room ? '房间空闲' : '未选择房间',
    detailLines: [room ? '当前没有正在执行的任务。' : '请选择或创建一个房间。'],
    slots,
    action: null,
    secondaryActions: [],
  });
}

export default selectDynamicIslandState;
