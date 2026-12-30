/**
 * Coral Chat Hub REST + WebSocket Client
 * Strictly implements API_CONTRACT.md (v1.9)
 */

const DEFAULT_BASE = 'http://127.0.0.1:8765';

export function getApiBase() {
  return window.sessionStorage.getItem('coral_api_base') || DEFAULT_BASE;
}

export function setApiBase(url) {
  window.sessionStorage.setItem('coral_api_base', url.replace(/\/+$/, ''));
}

export function getRoleTokens() {
  try {
    return JSON.parse(window.sessionStorage.getItem('coral_role_tokens') || '{}');
  } catch {
    return {};
  }
}

export function saveRoleTokens(tokens) {
  window.sessionStorage.setItem('coral_role_tokens', JSON.stringify(tokens));
}

async function request(path, { method = 'GET', token = '', body } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }
  const resp = await fetch(`${getApiBase()}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    const msg = (data && (data.detail || data.message || data.error)) || `HTTP ${resp.status}`;
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return data;
}

export const CoralAPI = {
  health: () => request('/api/health'),
  me: (token) => request('/api/me', { token }),
  listRooms: (token) => request('/api/rooms', { token }),
  getRoom: (roomId, token) => request(`/api/rooms/${encodeURIComponent(roomId)}`, { token }),
  getRoomAgentModels: (roomId, token) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/agent-models`, { token }),
  updateRoomAgentModel: (roomId, agentId, payload, ownerToken) =>
    request(
      `/api/rooms/${encodeURIComponent(roomId)}/agent-models/${encodeURIComponent(agentId)}`,
      { method: 'PUT', token: ownerToken, body: payload }
    ),
  listMessages: (roomId, token, afterSeq = 0, limit = 200) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/messages?after_seq=${afterSeq}&limit=${limit}`, { token }),
  listMessagesTail: (roomId, token, limit = 30) => {
    const safeLimit = Math.max(1, Math.min(500, Math.floor(Number(limit) || 30)));
    return request(`/api/rooms/${encodeURIComponent(roomId)}/messages?tail=true&limit=${safeLimit}`, { token });
  },
  listMessagesBefore: (roomId, token, beforeSeq, limit = 30) => {
    const safeBefore = Math.max(1, Math.floor(Number(beforeSeq) || 1));
    const safeLimit = Math.max(1, Math.min(500, Math.floor(Number(limit) || 30)));
    return request(
      `/api/rooms/${encodeURIComponent(roomId)}/messages?before_seq=${safeBefore}&limit=${safeLimit}`,
      { token }
    );
  },
  createRoom: (payload, ownerToken) =>
    request('/api/rooms', { method: 'POST', token: ownerToken, body: payload }),
  deleteRoom: (
    roomId,
    { force = false, deleteSummary = false, deleteWorkspace = false } = {},
    ownerToken
  ) =>
    request(
      `/api/rooms/${encodeURIComponent(roomId)}?force=${force ? 'true' : 'false'}&delete_summary=${
        deleteSummary ? 'true' : 'false'
      }&delete_workspace=${deleteWorkspace ? 'true' : 'false'}`,
      { method: 'DELETE', token: ownerToken }
    ),
  listArchivedWorkspaces: (token) => request('/api/archives/workspaces', { token }),
  archiveRetainedWorkspace: (roomId, ownerToken) =>
    request(`/api/archives/workspaces/${encodeURIComponent(roomId)}/archive`, {
      method: 'POST',
      token: ownerToken,
      body: {},
    }),
  deleteArchivedWorkspace: (archiveId, ownerToken, confirm = false) =>
    request(
      `/api/archives/workspaces/${encodeURIComponent(archiveId)}?confirm=${confirm ? 'true' : 'false'}`,
      { method: 'DELETE', token: ownerToken }
    ),
  postMessage: (roomId, payload, token) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/messages`, { method: 'POST', token, body: payload }),
  startRoom: (roomId, payload, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/start`, { method: 'POST', token: ownerToken, body: payload }),
  pauseRoom: (roomId, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/pause`, { method: 'POST', token: ownerToken, body: {} }),
  stopRoom: (roomId, reason, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/stop`, { method: 'POST', token: ownerToken, body: { reason } }),
  extendRoom: (roomId, addTurns, autoResume, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/extend`, {
      method: 'POST',
      token: ownerToken,
      body: { add_turns: addTurns, auto_resume: autoResume },
    }),
  updateRoomTitle: (roomId, title, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/title`, {
      method: 'PUT',
      token: ownerToken,
      body: { title },
    }),
  startNewStage: (roomId, payload, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/new-stage`, {
      method: 'POST',
      token: ownerToken,
      body: payload,
    }),
  listStages: (roomId, token) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/stages`, { token }),
  updatePermissionMode: (roomId, payload, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/permission-mode`, {
      method: 'PUT',
      token: ownerToken,
      body: payload,
    }),
  setCollabMode: (roomId, payload, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/collab-mode`, {
      method: 'POST',
      token: ownerToken,
      body: payload,
    }),
  setAutoParallel: (roomId, enabled, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/auto-parallel`, {
      method: 'POST',
      token: ownerToken,
      body: { enabled: Boolean(enabled) },
    }),
  getProtocolGate: (roomId, token) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/protocol-gate`, { token }),
  fetchRoomFileText: (roomId, filePath, token) =>
    request(
      `/api/rooms/${encodeURIComponent(roomId)}/file?path=${encodeURIComponent(filePath)}&mode=text`,
      { token }
    ),
  fetchRoomFileRaw: async (roomId, filePath, token) => {
    const headers = {};
    if (token) {
      headers['Authorization'] = `Bearer ${token}`;
    }
    const resp = await fetch(
      `${getApiBase()}/api/rooms/${encodeURIComponent(roomId)}/file?path=${encodeURIComponent(
        filePath
      )}&mode=raw`,
      { method: 'GET', headers }
    );
    if (!resp.ok) {
      const text = await resp.text();
      let data = null;
      try {
        data = text ? JSON.parse(text) : null;
      } catch {
        data = { detail: text };
      }
      const msg = (data && (data.detail || data.message || data.error)) || `HTTP ${resp.status}`;
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }
    return {
      blob: await resp.blob(),
      contentType: resp.headers.get('content-type') || 'application/octet-stream',
    };
  },
  getQ1Bridge: (token) => request('/api/adapters/xiaoqi/q1-bridge', { token }),
  updateQ1Bridge: (payload, token) =>
    request('/api/adapters/xiaoqi/q1-bridge', { method: 'POST', token, body: payload }),
  getConfigPaths: (ownerToken) => request('/api/config/paths', { token: ownerToken }),
  updateConfigPaths: (payload, ownerToken) =>
    request('/api/config/paths', { method: 'PUT', token: ownerToken, body: payload }),
  pickLocalPaths: (payload, ownerToken) =>
    request('/api/dialogs/pick-paths', { method: 'POST', token: ownerToken, body: payload }),
  listApprovals: (roomId, token) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/approvals`, { token }),
  createApproval: (roomId, scope, ttlSec, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/approvals`, {
      method: 'POST',
      token: ownerToken,
      body: { scope, ttl_sec: ttlSec },
    }),
  revokeApproval: (roomId, approvalId, ownerToken) =>
    request(
      `/api/rooms/${encodeURIComponent(roomId)}/approvals/${encodeURIComponent(approvalId)}/revoke`,
      { method: 'POST', token: ownerToken, body: {} }
    ),
  updateWriteScope: (roomId, writeScope, ownerToken) =>
    request(`/api/rooms/${encodeURIComponent(roomId)}/write-scope`, {
      method: 'PUT',
      token: ownerToken,
      body: { write_scope: writeScope },
    }),

  connectRoomWS(roomId, token, { onEvent, onOpen, onClose, onError }) {
    const base = getApiBase().replace(/^http/, 'ws');
    const url = `${base}/ws/rooms/${encodeURIComponent(roomId)}?token=${encodeURIComponent(token)}`;
    const ws = new WebSocket(url);
    ws.onopen = () => onOpen && onOpen();
    ws.onclose = (ev) => onClose && onClose(ev);
    ws.onerror = (err) => onError && onError(err);
    ws.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data);
        onEvent && onEvent(parsed);
      } catch (e) {
        console.warn('Invalid WS payload:', e);
      }
    };
    return ws;
  },
};

/** Built-in Demo Dataset so users can preview the full UI before backend startup */
export const DEMO_ROOM = {
  id: 'R-20261225-DEMO',
  title: '演示房间 · 模块接口评审与单元测试对齐',
  room_type: 'task',
  status: 'COMPLETED',
  task_mode: 'discuss',
  permission_mode: 'read_only',
  auto_parallel_enabled: false,
  turn_timeout_sec: 600,
  max_turns: 6,
  turn_count: 4,
  current_stage: 1,
  stage_start_seq: 0,
  stage_start_turn: 0,
  stage_turn_count: 4,
  paused_at_seq: 5,
  last_consumed_owner_seq: 5,
  owner_question: null,
  owner_input_asker: null,
  stages: [
    {
      room_id: 'R-20261225-DEMO',
      stage: 1,
      stop_criteria: '完成 REST 接口字段冻结、错误处理口径与单元测试清单并双签归档',
      start_seq: 0,
      start_turn: 0,
      ready_msg_id: 'demo-msg-4',
      approved_msg_id: 'demo-msg-5',
      completed_at: '2026-12-25T12:03:20+08:00',
      created_at: '2026-12-25T12:00:00+08:00',
    },
  ],
  burst_limit: 2,
  burst_remaining: 0,
  waiting_for_owner: false,
  stop_criteria: '完成 REST 接口字段冻结、错误处理口径与单元测试清单并双签归档',
  starter: 'xiaoyu',
  active_speaker: null,
  next_speaker: null,
  last_agent_sender: 'xiaoqi',
  expected_seq: 6,
  write_scope: ['tasks'],
  adapter_xiaoqi: 'antigravity_q1',
  adapter_xiaoyu: 'headless',
  summary_path: 'tasks/R-20261225-DEMO_summary.md',
  version: 9,
  created_at: '2026-12-25T12:00:00+08:00',
  updated_at: '2026-12-25T12:04:12+08:00',
};

export const DEMO_MESSAGES = [
  {
    room_id: 'R-20261225-DEMO',
    seq: 1,
    msg_id: 'demo-msg-1',
    sender: 'owner',
    mentions: ['xiaoyu', 'xiaoqi'],
    kind: 'owner_cmd',
    reply_to: null,
    turn_no: 0,
    content: '小雨和小七，请讨论新模块的 REST 接口字段、错误码与单元测试方案，最多 6 轮，达成一致后双签向我汇报。',
    refs: ['docs/api_draft.md'],
    created_at: '2026-12-25T12:00:00+08:00',
  },
  {
    room_id: 'R-20261225-DEMO',
    seq: 2,
    msg_id: 'demo-msg-2',
    sender: 'xiaoyu',
    mentions: ['xiaoqi'],
    kind: 'proposal',
    reply_to: 'demo-msg-1',
    turn_no: 1,
    content: '收到！小雨先来提方案 🐋：\n1. 使用统一的 JSON 响应结构 `{ ok, data, error }`，对非法参数返回 `422`、越权返回 `403`；\n2. 为核心服务与边界条件补齐独立 `pytest` 单元测试。\n请小七前辈复核～',
    refs: [],
    created_at: '2026-12-25T12:00:45+08:00',
  },
  {
    room_id: 'R-20261225-DEMO',
    seq: 3,
    msg_id: 'demo-msg-3',
    sender: 'xiaoqi',
    mentions: ['xiaoyu'],
    kind: 'review',
    reply_to: 'demo-msg-2',
    turn_no: 2,
    content: '骨架很稳！补两条关键细节 ✨：\n- 对幂等写操作明确 `noop` 返回语义，避免前端误判；\n- 所有测试使用临时目录隔离，严禁碰触真实配置文件或运行时数据库。',
    refs: ['docs/design_notes.md'],
    created_at: '2026-12-25T12:01:30+08:00',
  },
  {
    room_id: 'R-20261225-DEMO',
    seq: 4,
    msg_id: 'demo-msg-4',
    sender: 'xiaoyu',
    mentions: ['xiaoqi'],
    kind: 'ready_to_finish',
    reply_to: 'demo-msg-3',
    turn_no: 3,
    content: '两条建议全部并入协议 ✅！已固化接口表格、错误码表与隔离测试清单，申请双签结案～',
    refs: ['tasks/R-20261225-DEMO_summary.md'],
    created_at: '2026-12-25T12:02:40+08:00',
  },
  {
    room_id: 'R-20261225-DEMO',
    seq: 5,
    msg_id: 'demo-msg-5',
    sender: 'xiaoqi',
    mentions: ['owner'],
    kind: 'approved_done',
    reply_to: 'demo-msg-4',
    turn_no: 4,
    content: '独立核对无遗漏，**双签通过 ✅**！已触发自动结案汇报并归档至 tasks 目录～🐾',
    refs: [],
    created_at: '2026-12-25T12:03:20+08:00',
  },
];

export const DEMO_AGENT_MODELS = {
  room_id: 'R-20261225-DEMO',
  agents: [
    {
      agent_id: 'xiaoqi',
      display_name: '小七',
      adapter: 'antigravity_q1',
      provider: 'antigravity_q1',
      model: 'gemini-helium-tiered-xhigh',
      reasoning_effort: null,
      default_model: 'gemini-helium-tiered-xhigh',
      default_reasoning_effort: null,
      available_models: [],
      available_efforts: [],
      can_switch_model: false,
      can_switch_effort: false,
      editable: false,
      locked: true,
      lock_reason: 'Antigravity Q1 仅在新开会话时可指定模型/强度，当前会话不可更改',
      apply_scope: 'new_session_only',
      source: 'default',
    },
    {
      agent_id: 'xiaoyu',
      display_name: '小雨',
      adapter: 'headless',
      provider: 'deepseek-official',
      model: 'deepseek-flash',
      reasoning_effort: 'high',
      default_model: 'deepseek-flash',
      default_reasoning_effort: 'high',
      available_models: ['deepseek-flash'],
      available_efforts: ['off', 'low', 'high', 'max'],
      can_switch_model: true,
      can_switch_effort: true,
      editable: true,
      locked: false,
      lock_reason: null,
      apply_scope: 'next_turn',
      source: 'default',
    },
  ],
};

export const DEMO_REPORT = {
  room_id: 'R-20261225-DEMO',
  final_status: 'COMPLETED',
  turn_count: 4,
  max_turns: 6,
  ready_msg_id: 'demo-msg-4',
  approved_msg_id: 'demo-msg-5',
  deliverables: ['tasks/R-20261225-DEMO_summary.md'],
  open_risks: ['后续接入真实数据源时需补跑一次端到端冒烟验证'],
  summary_md_path: 'tasks/R-20261225-DEMO_summary.md',
  generated_at: '2026-12-25T12:04:12+08:00',
};
