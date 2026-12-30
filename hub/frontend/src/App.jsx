import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Archive,
  ArrowDown,
  ArrowLeft,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Code2,
  Copy,
  Eye,
  FilePlus2,
  FileText,
  FolderOpen,
  FolderPlus,
  HardDrive,
  KeyRound,
  Lock,
  MessageCircle,
  Palette,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Send,
  Settings,
  ShieldAlert,
  Square,
  Tag,
  Target,
  Trash2,
  Unlock,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react';
import {
  CoralAPI,
  DEMO_AGENT_MODELS,
  DEMO_MESSAGES,
  DEMO_REPORT,
  DEMO_ROOM,
  getApiBase,
  getRoleTokens,
  saveRoleTokens,
  setApiBase,
} from './api.js';
import GlassDefs from './components/GlassDefs.jsx';
import MarkdownBubble from './components/MarkdownBubble.jsx';
import FilePreviewModal from './components/FilePreviewModal.jsx';
import AgentModelDrawer, { FourPointStarIcon } from './components/AgentModelDrawer.jsx';
import DynamicIsland from './components/DynamicIsland.jsx';
import { selectDynamicIslandState } from './utils/dynamicIslandState.js';
import { copyText, formatCopyPath, parseFileTarget } from './utils/linkUtils.js';

const ROLE_META = {
  owner: { label: '主人', emoji: '👑', short: 'Owner', avatar: '/avatars/owner.png' },
  xiaoqi: { label: '小七', emoji: '🐱', short: 'XiaoQi', avatar: '/avatars/xiaoqi.png' },
  xiaoyu: { label: '小雨', emoji: '🐋', short: 'XiaoYu', avatar: '/avatars/xiaoyu.png' },
  system: { label: '系统', emoji: '⚙️', short: 'System', avatar: null },
};

function RoleAvatar({ role, size = 'lg' }) {
  const [failed, setFailed] = useState(false);
  const meta = ROLE_META[role] || ROLE_META.system;
  const cls = size === 'sm' ? `mini-avatar ${role}` : `avatar ${role}`;
  if (meta.avatar && !failed) {
    return (
      <div className={cls} data-agent={role} title={meta.label}>
        <img src={meta.avatar} alt={meta.label} onError={() => setFailed(true)} />
      </div>
    );
  }
  return (
    <div className={cls} data-agent={role} title={meta.label}>
      {meta.emoji}
    </div>
  );
}

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function isRoomInFlight(rm) {
  if (!rm) return false;
  if (Array.isArray(rm.active_speakers) && rm.active_speakers.length > 0) return true;
  if (Array.isArray(rm.collab_state?.active_speakers) && rm.collab_state.active_speakers.length > 0) {
    return true;
  }
  return Boolean(rm.active_speaker);
}

function shouldClearDispatchForRoom(rm) {
  return !rm || rm.status !== 'RUNNING' || !isRoomInFlight(rm);
}

const STORAGE_FIELD_META = {
  data_dir: { label: '数据目录', desc: 'SQLite 数据库、令牌、Q1 桥接与运行日志根目录' },
  tasks_dir: { label: '任务汇总目录', desc: '房间结案/暂停导出的 *_summary.md 目录' },
  rooms_dir: { label: '房间工作区目录', desc: '各房间隔离 workspace 所在父目录' },
  archive_dir: { label: '归档目录', desc: '删房后移入归档箱的 deleted_workspaces 父目录' },
  dsh_home: { label: 'DSH 会话目录', desc: '小雨 DeepSeek Headless CLI 的隔离 DSH_HOME' },
  context_cache_dir: { label: '上下文索引缓存', desc: '房间冷层历史索引与分片缓存目录' },
};

const MESSAGE_KINDS = [
  { value: 'chat', label: 'chat · 普通发言' },
  { value: 'owner_cmd', label: 'owner_cmd · 主人指令' },
  { value: 'proposal', label: 'proposal · 提案' },
  { value: 'review', label: 'review · 复核意见' },
  { value: 'evidence', label: 'evidence · 实测证据' },
  { value: 'ready_to_parallel', label: 'ready_to_parallel · 申请并行' },
  { value: 'approve_parallel', label: 'approve_parallel · 批准并行' },
  { value: 'ready_to_finish', label: 'ready_to_finish · 申请双签' },
  { value: 'approved_done', label: 'approved_done · 批准结案' },
];

const MESSAGE_WINDOW_SIZE = 30;
const BOTTOM_STICK_THRESHOLD_PX = 80;
const TOP_LOAD_THRESHOLD_PX = 80;

const EMPTY_MESSAGE_META = {
  hasMore: false,
  oldestSeq: null,
  latestSeq: null,
  roomLatestSeq: null,
  signals: {},
};

const UI_THEME_KEY = 'coral.theme';
const UI_GLASS_KEY = 'coral.glassLevel';
const UI_TRANSPARENCY_KEY = 'coral.transparency';

const ICON_BTN_STYLE = {
  padding: 0,
  width: 32,
  height: 32,
  minWidth: 32,
  justifyContent: 'center',
  borderRadius: '999px',
};

const UI_SETTINGS_PANEL_STYLE = {
  display: 'grid',
  gap: 12,
  margin: '10px 0 14px',
  padding: '12px 14px',
  borderRadius: 'var(--radius-concentric-inner, 16px)',
  border: '1px solid var(--lg-group-border, var(--border, rgba(148, 163, 224, 0.2)))',
  background: 'var(--lg-group-bg, rgba(148, 163, 224, 0.08))',
};

const UI_SETTINGS_ROW_STYLE = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  flexWrap: 'wrap',
  gap: '8px 12px',
};

const UI_SEG_GROUP_STYLE = {
  display: 'inline-flex',
  alignItems: 'center',
  flexWrap: 'wrap',
  gap: 6,
};

const UI_FIELD_HINT_STYLE = {
  margin: 0,
  fontSize: 12,
  lineHeight: 1.55,
  color: 'var(--text-muted, rgba(148, 163, 196, 0.9))',
};

function readUiPref(key, fallback) {
  try {
    const value = window.localStorage.getItem(key);
    return value == null ? fallback : value;
  } catch {
    return fallback;
  }
}

function writeUiPref(key, value) {
  try {
    window.localStorage.setItem(key, String(value));
  } catch {
    /* localStorage 不可用时静默降级 */
  }
}

function clampGlassLevel(raw) {
  const n = typeof raw === 'number' ? raw : parseFloat(raw);
  if (!Number.isFinite(n)) return 50;
  return Math.max(0, Math.min(100, Math.round(n)));
}

function getGlassBand(level) {
  const n = clampGlassLevel(level);
  if (n <= 24) return 'clear';
  if (n <= 74) return 'default';
  return 'tinted';
}

function getGlassBandLabel(level) {
  const band = getGlassBand(level);
  if (band === 'clear') return '极致通透';
  if (band === 'tinted') return '完全着色';
  return '默认';
}

function getInitialTransparency() {
  const saved = readUiPref(UI_TRANSPARENCY_KEY, '');
  if (saved === 'reduced' || saved === 'full') return saved;
  try {
    return window.matchMedia && window.matchMedia('(prefers-reduced-transparency: reduce)').matches
      ? 'reduced'
      : 'full';
  } catch {
    return 'full';
  }
}

function mergeMessagesBySeq(existing, incoming) {
  const byKey = new Map();
  for (const item of existing || []) {
    if (!item) continue;
    const key = item.msg_id || `seq:${item.seq}`;
    byKey.set(key, item);
  }
  for (const item of incoming || []) {
    if (!item) continue;
    const key = item.msg_id || `seq:${item.seq}`;
    byKey.set(key, item);
  }
  return Array.from(byKey.values()).sort((a, b) => Number(a.seq || 0) - Number(b.seq || 0));
}

function normalizeSeq(value) {
  const n = Number(value);
  return Number.isInteger(n) && n > 0 ? n : null;
}

function pickLatestSignalMessage(messages, kind, stageStartSeq, currentStage, signalEntry) {
  let inWindow = null;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.kind === kind && Number(m.seq || 0) > stageStartSeq) {
      inWindow = m;
      break;
    }
  }
  let fromSignal = null;
  if (signalEntry && typeof signalEntry === 'object' && signalEntry.msg_id) {
    const sigSeq = Number(signalEntry.seq || 0);
    const stageOk =
      signalEntry.stage === undefined ||
      signalEntry.stage === null ||
      Number(signalEntry.stage) === currentStage;
    if (sigSeq > stageStartSeq && stageOk) {
      fromSignal = signalEntry;
    }
  }
  if (inWindow && fromSignal) {
    return Number(fromSignal.seq || 0) > Number(inWindow.seq || 0) ? fromSignal : inWindow;
  }
  return inWindow || fromSignal || null;
}

function isNearBottom(el, threshold = BOTTOM_STICK_THRESHOLD_PX) {
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight <= threshold;
}

function extractWindowMeta(payload, fallbackList = []) {
  const list = Array.isArray(fallbackList) ? fallbackList : [];
  const firstSeq = list.length > 0 ? normalizeSeq(list[0].seq) : null;
  const lastSeq = list.length > 0 ? normalizeSeq(list[list.length - 1].seq) : null;
  const oldestSeq = normalizeSeq(payload?.oldest_seq) ?? firstSeq;
  const latestSeq = normalizeSeq(payload?.latest_seq) ?? lastSeq;
  const roomLatestSeq = normalizeSeq(payload?.room_latest_seq) ?? latestSeq;
  const rawHasMore = Boolean(payload?.has_more);
  const hasMore = rawHasMore && oldestSeq !== null && oldestSeq > 1;
  const signals =
    payload?.signals && typeof payload.signals === 'object' ? payload.signals : {};
  return { hasMore, oldestSeq, latestSeq, roomLatestSeq, signals };
}

function updateSignalsFromMessage(prevSignals, msg) {
  if (!msg || !msg.msg_id) return prevSignals;
  if (msg.kind !== 'ready_to_finish' && msg.kind !== 'ready_to_parallel') {
    return prevSignals;
  }
  const key = msg.kind === 'ready_to_finish' ? 'latest_ready_to_finish' : 'latest_ready_to_parallel';
  const prevEntry = prevSignals?.[key];
  if (prevEntry && Number(prevEntry.seq || 0) > Number(msg.seq || 0)) {
    return prevSignals;
  }
  return {
    ...(prevSignals || {}),
    [key]: {
      msg_id: msg.msg_id,
      seq: Number(msg.seq || 0),
      sender: msg.sender,
      stage: msg.stage,
    },
  };
}

export default function App() {
  const [mode, setMode] = useState('live'); // 'live' | 'demo'
  const [apiBase, setApiBaseState] = useState(getApiBase);
  const [role, setRole] = useState('owner');
  const [tokens, setTokens] = useState(() => getRoleTokens());
  const [showSettings, setShowSettings] = useState(false);
  const [settingsTab, setSettingsTab] = useState('token'); // 'token' | 'appearance' | 'storage'
  const [goalExpanded, setGoalExpanded] = useState(false);
  const [showHeaderDrawer, setShowHeaderDrawer] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');
  const [titleSaving, setTitleSaving] = useState(false);
  const titleInputRef = useRef(null);
  const titleComposingRef = useRef(false);
  const titleCancelRef = useRef(false);
  const composerInputRef = useRef(null);
  const [storageInfo, setStorageInfo] = useState(null);
  const [storageDrafts, setStorageDrafts] = useState({});
  const [storageResets, setStorageResets] = useState({});
  const [storageLoading, setStorageLoading] = useState(false);
  const [storageSaving, setStorageSaving] = useState(false);
  const [storageError, setStorageError] = useState('');
  const [storageNotice, setStorageNotice] = useState('');
  const [storageConfirmOpen, setStorageConfirmOpen] = useState(false);
  const [storageConfirmChecked, setStorageConfirmChecked] = useState(false);
  const [theme, setTheme] = useState(() => (readUiPref(UI_THEME_KEY, 'dark') === 'light' ? 'light' : 'dark'));
  const [glassLevel, setGlassLevel] = useState(() => clampGlassLevel(readUiPref(UI_GLASS_KEY, '50')));
  const [transparency, setTransparency] = useState(getInitialTransparency);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showNewStageModal, setShowNewStageModal] = useState(false);
  const [showReportModal, setShowReportModal] = useState(false);
  const [newStageForm, setNewStageForm] = useState({
    add_turns: 6,
    stop_criteria: '',
    starter: 'xiaoyu',
    auto_resume: true,
  });
  const [showFullRwModal, setShowFullRwModal] = useState(false);
  const [fullRwConfirmChecked, setFullRwConfirmChecked] = useState(false);
  const [deleteTargetRoom, setDeleteTargetRoom] = useState(null);
  const [deleteSummaryChecked, setDeleteSummaryChecked] = useState(false);
  const [deleteWorkspaceChecked, setDeleteWorkspaceChecked] = useState(false);
  const [deleteForceChecked, setDeleteForceChecked] = useState(false);
  const [deletingRoom, setDeletingRoom] = useState(false);

  const [viewMode, setViewMode] = useState('chat'); // 'chat' | 'archives'
  const [archiveData, setArchiveData] = useState({
    archive_root: '',
    archives: [],
    retained_workspaces: [],
  });
  const [archiveLoading, setArchiveLoading] = useState(false);
  const [archiveError, setArchiveError] = useState('');
  const [archiveBusyId, setArchiveBusyId] = useState(null);
  const [confirmDeleteArchive, setConfirmDeleteArchive] = useState(null);
  const [confirmDeleteArchiveChecked, setConfirmDeleteArchiveChecked] = useState(false);
  const [deletingArchive, setDeletingArchive] = useState(false);

  const [health, setHealth] = useState(null);
  const hubPaths = health?.paths && typeof health.paths === 'object' ? health.paths : {};
  const joinHostPath = (base, ...parts) => {
    const cleanBase = String(base || '').replace(/[\\/]+$/, '');
    const sep = cleanBase.includes('\\') ? '\\' : '/';
    return [cleanBase, ...parts].filter(Boolean).join(sep);
  };
  const defaultArchiveRoot = hubPaths.archive_root || 'archive/deleted_workspaces';
  const projectRootLabel = hubPaths.project_root || '（未连接后端，相对配置）';
  const tokensFilePath = hubPaths.data_dir
    ? joinHostPath(hubPaths.data_dir, 'tokens.local.json')
    : 'data/tokens.local.json';
  const workspaceTemplatePath = hubPaths.rooms_dir
    ? joinHostPath(hubPaths.rooms_dir, '<room_id>', 'workspace')
    : 'rooms/<room_id>/workspace';
  const [wsConnected, setWsConnected] = useState(false);
  const [rooms, setRooms] = useState([]);
  const [activeRoomId, setActiveRoomId] = useState(null);
  const [activeRoom, setActiveRoom] = useState(null);
  const [messages, setMessages] = useState([]);
  const [messageMeta, setMessageMeta] = useState(EMPTY_MESSAGE_META);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [olderError, setOlderError] = useState('');
  const [pendingNewCount, setPendingNewCount] = useState(0);
  const [snapshotReady, setSnapshotReady] = useState(false);
  const [latestReport, setLatestReport] = useState(null);
  const [dispatchInfo, setDispatchInfo] = useState(null);
  const [approvalInfo, setApprovalInfo] = useState(null);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [collabBusy, setCollabBusy] = useState(false);
  const [autoParallelBusy, setAutoParallelBusy] = useState(false);
  const [showPermDrawer, setShowPermDrawer] = useState(false);
  const [showModelDrawer, setShowModelDrawer] = useState(false);
  const [agentModelsData, setAgentModelsData] = useState({ room_id: null, agents: [] });
  const [agentModelsLoading, setAgentModelsLoading] = useState(false);
  const [agentModelsError, setAgentModelsError] = useState('');
  const [agentModelBusyId, setAgentModelBusyId] = useState('');
  const [gateInfo, setGateInfo] = useState(null);
  const [gateBusy, setGateBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [rawMsgKeys, setRawMsgKeys] = useState(() => new Set());
  const [copiedMsgKey, setCopiedMsgKey] = useState('');
  const [previewTarget, setPreviewTarget] = useState(null);
  const [toastText, setToastText] = useState('');
  const toastTimerRef = useRef(null);

  const showToast = useCallback((text) => {
    if (!text) return;
    setToastText(String(text));
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => {
      setToastText('');
      toastTimerRef.current = null;
    }, 2200);
  }, []);

  useEffect(() => () => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
  }, []);

  const handleToggleRawMsg = useCallback((key) => {
    setRawMsgKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const handleOpenFileTarget = useCallback((target) => {
    if (!target) return;
    setPreviewTarget(typeof target === 'string' ? parseFileTarget(target) : target);
  }, []);

  const handleCopyMessage = useCallback(async (key, text) => {
    const ok = await copyText(text);
    if (ok) {
      setCopiedMsgKey(key);
      showToast('已复制消息原文 Markdown');
      window.setTimeout(() => {
        setCopiedMsgKey((cur) => (cur === key ? '' : cur));
      }, 1500);
    } else {
      showToast('复制失败，请手动选中');
    }
  }, [showToast]);

  // Composer state
  const [draftText, setDraftText] = useState('');
  const [draftKind, setDraftKind] = useState('owner_cmd');
  const [draftMentions, setDraftMentions] = useState([]);
  const [draftRefItems, setDraftRefItems] = useState([]); // [{ path, kind: 'file'|'folder' }]
  const [draftReplyTo, setDraftReplyTo] = useState('');
  const [sending, setSending] = useState(false);
  const [showAttachDrawer, setShowAttachDrawer] = useState(false);
  const [showKindDrawer, setShowKindDrawer] = useState(false);
  const [pickingMode, setPickingMode] = useState(null); // null | 'files' | 'folder'

  // Create room modal form (defaults follow Owner seq=7 / seq=13 Option 1 ruling:
  // discuss/chat default read_only; code execution mode defaults workspace_rw)
  const [newRoom, setNewRoom] = useState({
    title: '',
    initial_prompt: '',
    room_type: 'task',
    burst_limit: 2,
    stop_criteria: '双方就方案与验证证据达成一致并完成 ready_to_finish -> approved_done 双签',
    max_turns: 6,
    task_mode: 'discuss',
    permission_mode: 'read_only',
    confirm_full_rw: false,
    starter: 'xiaoyu',
    adapter_xiaoqi: 'antigravity_q1',
    adapter_xiaoyu: 'headless',
    write_scope: '',
    auto_start: true,
  });

  const wsRef = useRef(null);
  const chatScrollRef = useRef(null);
  const chatEndRef = useRef(null);
  const permDrawerRef = useRef(null);
  const modelDrawerRef = useRef(null);
  const attachDrawerRef = useRef(null);
  const kindDrawerRef = useRef(null);
  const roomGenRef = useRef(0);
  const snapshotLoadedRef = useRef(false);
  const fallbackRequestedRef = useRef(false);
  const loadingOlderRef = useRef(false);
  const pendingPrependRef = useRef(null);
  const scrollIntentRef = useRef('initial'); // 'initial' | 'append' | 'prepend' | 'idle'
  const initialScrollDoneRef = useRef(false);
  const seenMsgIdsRef = useRef(new Set());
  const messagesRef = useRef([]);
  messagesRef.current = messages;
  const currentToken = tokens[role] || '';
  const ownerToken = tokens.owner || currentToken;

  // Intent-aware scroll management: preserve reading anchor on prepend, stick on initial/near-bottom append
  useLayoutEffect(() => {
    const el = chatScrollRef.current;
    if (!el) return;
    if (pendingPrependRef.current && pendingPrependRef.current.gen === roomGenRef.current) {
      const { prevScrollHeight, prevScrollTop } = pendingPrependRef.current;
      pendingPrependRef.current = null;
      const heightDelta = el.scrollHeight - prevScrollHeight;
      el.scrollTop = Math.max(0, prevScrollTop + heightDelta);
      scrollIntentRef.current = 'idle';
      return;
    }
    if (scrollIntentRef.current === 'initial') {
      if (messages.length > 0) {
        el.scrollTop = el.scrollHeight;
        initialScrollDoneRef.current = true;
        scrollIntentRef.current = 'idle';
        setPendingNewCount(0);
      }
      return;
    }
    if (scrollIntentRef.current === 'append') {
      el.scrollTop = el.scrollHeight;
      initialScrollDoneRef.current = true;
      scrollIntentRef.current = 'idle';
      setPendingNewCount(0);
    }
  }, [messages]);

  // Collapse report modal, composer drawers, header drawer & clear gate banner when switching rooms or mode
  useEffect(() => {
    setShowReportModal(false);
    setShowPermDrawer(false);
    setShowModelDrawer(false);
    setShowAttachDrawer(false);
    setShowKindDrawer(false);
    setShowHeaderDrawer(false);
    setEditingTitle(false);
    setTitleDraft('');
    setTitleSaving(false);
    titleCancelRef.current = false;
    setAgentModelsError('');
    setGateInfo(null);
  }, [activeRoomId, mode]);

  useEffect(() => {
    if (editingTitle && titleInputRef.current) {
      titleInputRef.current.focus();
      titleInputRef.current.select();
    }
  }, [editingTitle]);

  // Close header control drawer on Escape
  useEffect(() => {
    if (!showHeaderDrawer) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        setShowHeaderDrawer(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [showHeaderDrawer]);

  // Close composer drawers (permission / model / attach / kind) on outside click or Escape
  useEffect(() => {
    if (!showPermDrawer && !showModelDrawer && !showAttachDrawer && !showKindDrawer) return undefined;
    const onPointerDown = (e) => {
      if (showPermDrawer && permDrawerRef.current && !permDrawerRef.current.contains(e.target)) {
        setShowPermDrawer(false);
      }
      if (showModelDrawer && modelDrawerRef.current && !modelDrawerRef.current.contains(e.target)) {
        setShowModelDrawer(false);
      }
      if (showAttachDrawer && attachDrawerRef.current && !attachDrawerRef.current.contains(e.target)) {
        setShowAttachDrawer(false);
      }
      if (showKindDrawer && kindDrawerRef.current && !kindDrawerRef.current.contains(e.target)) {
        setShowKindDrawer(false);
      }
    };
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        setShowPermDrawer(false);
        setShowModelDrawer(false);
        setShowAttachDrawer(false);
        setShowKindDrawer(false);
      }
    };
    window.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [showPermDrawer, showModelDrawer, showAttachDrawer, showKindDrawer]);

  // Close report / archive confirm modals on Escape key
  useEffect(() => {
    if (!showReportModal && !confirmDeleteArchive) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        if (confirmDeleteArchive && !deletingArchive) setConfirmDeleteArchive(null);
        else if (showReportModal) setShowReportModal(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [showReportModal, confirmDeleteArchive, deletingArchive]);

  // Adjust default kind when switching roles
  useEffect(() => {
    if (role === 'owner') setDraftKind('owner_cmd');
    else setDraftKind('chat');
  }, [role]);

  // Sync UI appearance preferences (theme / iOS 27 Liquid Glass intensity / reduced transparency) with DOM
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  useEffect(() => {
    const level = clampGlassLevel(glassLevel);
    document.documentElement.setAttribute('data-glass-level', getGlassBand(level));
    document.documentElement.style.setProperty('--glass-tint-level', String(level));
  }, [glassLevel]);

  useEffect(() => {
    document.documentElement.setAttribute('data-transparency', transparency);
  }, [transparency]);

  useEffect(() => {
    if (!window.matchMedia) return undefined;
    let mq;
    try {
      mq = window.matchMedia('(prefers-reduced-transparency: reduce)');
    } catch {
      return undefined;
    }
    const onChange = (event) => {
      if (readUiPref(UI_TRANSPARENCY_KEY, '')) return;
      setTransparency(event.matches ? 'reduced' : 'full');
    };
    if (typeof mq.addEventListener === 'function') mq.addEventListener('change', onChange);
    else if (typeof mq.addListener === 'function') mq.addListener(onChange);
    return () => {
      if (typeof mq.removeEventListener === 'function') mq.removeEventListener('change', onChange);
      else if (typeof mq.removeListener === 'function') mq.removeListener(onChange);
    };
  }, []);

  const applyTheme = (nextTheme) => {
    const value = nextTheme === 'light' ? 'light' : 'dark';
    setTheme(value);
    writeUiPref(UI_THEME_KEY, value);
  };

  const applyGlassLevel = (rawLevel) => {
    const value = clampGlassLevel(rawLevel);
    setGlassLevel(value);
    writeUiPref(UI_GLASS_KEY, value);
  };

  const applyTransparency = (nextMode) => {
    const value = nextMode === 'reduced' ? 'reduced' : 'full';
    setTransparency(value);
    writeUiPref(UI_TRANSPARENCY_KEY, value);
  };

  const openSettings = (tab = 'token') => {
    setSettingsTab(tab);
    setStorageConfirmOpen(false);
    setStorageConfirmChecked(false);
    setStorageError('');
    setStorageNotice('');
    setShowSettings(true);
  };

  const hydrateStorageState = useCallback((data) => {
    setStorageInfo(data);
    const nextDrafts = {};
    (data?.items || []).forEach((it) => {
      nextDrafts[it.field] = String(it.value || '');
    });
    setStorageDrafts(nextDrafts);
    setStorageResets({});
    setStorageConfirmOpen(false);
    setStorageConfirmChecked(false);
  }, []);

  const loadStoragePaths = useCallback(async () => {
    setStorageError('');
    setStorageNotice('');
    if (mode === 'demo') {
      const demoItems = [
        ['data_dir', 'CORAL_HUB_DATA_DIR', 'data'],
        ['tasks_dir', 'CORAL_HUB_TASKS_DIR', 'tasks'],
        ['rooms_dir', 'CORAL_HUB_ROOMS_DIR', 'rooms'],
        ['archive_dir', 'CORAL_HUB_ARCHIVE_DIR', 'archive'],
        ['dsh_home', 'CORAL_DSH_HOME', 'data/dsh_home'],
        ['context_cache_dir', 'CORAL_CONTEXT_CACHE_DIR', 'data/context_cache'],
      ].map(([field, env_key, rel]) => ({
        field,
        env_key,
        value: hubPaths[field] || rel,
        default_value: rel,
        source: 'default',
        source_detail: 'demo',
        locked_by_env: false,
        pending_restart: false,
        exists: true,
      }));
      hydrateStorageState({
        items: demoItems,
        config_file: 'hub/.env/config.txt',
        config_files: ['hub/.env/config.txt'],
        restart_required: false,
        running_rooms: 0,
        warnings: ['演示模式仅展示只读示例，不会读取或写入真实配置文件。'],
      });
      return;
    }
    if (role !== 'owner' || !tokens.owner) {
      setStorageInfo(null);
      return;
    }
    setStorageLoading(true);
    try {
      const data = await CoralAPI.getConfigPaths(tokens.owner);
      hydrateStorageState(data);
    } catch (err) {
      setStorageError(`读取存储路径配置失败: ${err.message}`);
    } finally {
      setStorageLoading(false);
    }
  }, [mode, role, tokens.owner, hubPaths, hydrateStorageState]);

  useEffect(() => {
    if (showSettings && settingsTab === 'storage') {
      loadStoragePaths();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showSettings, settingsTab, mode, role, tokens.owner]);

  useEffect(() => {
    if (!showSettings) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        if (storageConfirmOpen) {
          setStorageConfirmOpen(false);
          setStorageConfirmChecked(false);
        } else {
          setShowSettings(false);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [showSettings, storageConfirmOpen]);

  useEffect(() => {
    setGoalExpanded(false);
  }, [activeRoomId]);

  const storageDiff = useMemo(() => {
    const setMap = {};
    const resetList = [];
    const emptyErrors = [];
    (storageInfo?.items || []).forEach((it) => {
      if (it.locked_by_env) return;
      if (storageResets[it.field]) {
        resetList.push(it.field);
        return;
      }
      const raw = storageDrafts[it.field];
      if (raw === undefined) return;
      const trimmed = String(raw).trim();
      const orig = String(it.value || '').trim();
      if (!trimmed) {
        if (orig) emptyErrors.push(it.field);
        return;
      }
      if (trimmed !== orig) {
        setMap[it.field] = trimmed;
      }
    });
    return {
      set: setMap,
      reset: resetList,
      emptyErrors,
      hasChanges: Object.keys(setMap).length > 0 || resetList.length > 0,
    };
  }, [storageInfo, storageDrafts, storageResets]);

  const handleStorageConfirmSave = async () => {
    if (mode !== 'live' || role !== 'owner' || !tokens.owner) return;
    if (!storageDiff.hasChanges || storageDiff.emptyErrors.length > 0 || !storageConfirmChecked) return;
    setStorageSaving(true);
    setStorageError('');
    setStorageNotice('');
    try {
      const res = await CoralAPI.updateConfigPaths(
        { set: storageDiff.set, reset: storageDiff.reset, confirm: true },
        tokens.owner
      );
      hydrateStorageState({
        items: res.items || storageInfo?.items || [],
        config_file: res.config_file || storageInfo?.config_file,
        config_files: storageInfo?.config_files || [],
        restart_required: Boolean(res.restart_required),
        running_rooms: storageInfo?.running_rooms || 0,
        warnings: res.warnings || [],
      });
      const changed = [...(res.saved_fields || []), ...(res.reset_fields || [])];
      setStorageNotice(
        res.restart_required
          ? `已写入配置（${changed.join(', ')}）→ ${res.config_file}；请重启 start_hub.ps1 后生效（不会自动迁移旧数据）。`
          : changed.length > 0
          ? `已写入配置（${changed.join(', ')}）→ ${res.config_file}；生效值与当前运行值一致，无需重启。`
          : '配置无实际变化，未写入磁盘。'
      );
    } catch (err) {
      setStorageError(`保存存储路径配置失败: ${err.message}`);
      setStorageConfirmOpen(false);
      setStorageConfirmChecked(false);
    } finally {
      setStorageSaving(false);
    }
  };

  // Find latest ready_to_finish / ready_to_parallel message in current stage
  // (falls back to backend `signals` when the pending sign-off scrolled out of the loaded window)
  const currentStage = Number(activeRoom?.current_stage || 1);
  const stageStartSeq = Number(activeRoom?.stage_start_seq || 0);

  const latestReadyMsg = useMemo(
    () =>
      pickLatestSignalMessage(
        messages,
        'ready_to_finish',
        stageStartSeq,
        currentStage,
        messageMeta.signals?.latest_ready_to_finish
      ),
    [messages, stageStartSeq, currentStage, messageMeta.signals]
  );

  const latestParallelReadyMsg = useMemo(
    () =>
      pickLatestSignalMessage(
        messages,
        'ready_to_parallel',
        stageStartSeq,
        currentStage,
        messageMeta.signals?.latest_ready_to_parallel
      ),
    [messages, stageStartSeq, currentStage, messageMeta.signals]
  );

  useEffect(() => {
    if (draftKind === 'approved_done' && latestReadyMsg && !draftReplyTo) {
      setDraftReplyTo(latestReadyMsg.msg_id);
    } else if (draftKind === 'approve_parallel' && latestParallelReadyMsg && !draftReplyTo) {
      setDraftReplyTo(latestParallelReadyMsg.msg_id);
    }
  }, [draftKind, latestReadyMsg, latestParallelReadyMsg, draftReplyTo]);

  const refreshArchives = async () => {
    if (mode === 'demo') {
      setArchiveError('');
      return;
    }
    if (!currentToken) {
      setArchiveData({
        archive_root: defaultArchiveRoot,
        archives: [],
        retained_workspaces: [],
      });
      return;
    }
    setArchiveLoading(true);
    setArchiveError('');
    try {
      const data = await CoralAPI.listArchivedWorkspaces(currentToken);
      setArchiveData({
        archive_root: data.archive_root || defaultArchiveRoot,
        archives: Array.isArray(data.archives) ? data.archives : [],
        retained_workspaces: Array.isArray(data.retained_workspaces) ? data.retained_workspaces : [],
      });
    } catch (err) {
      setArchiveError(`读取归档列表失败: ${err.message}`);
    } finally {
      setArchiveLoading(false);
    }
  };

  // Switch between Live backend & Demo mode
  const refreshLive = async () => {
    setErrorMsg('');
    try {
      const h = await CoralAPI.health();
      setHealth(h);
      if (!currentToken) {
        setRooms([]);
        return;
      }
      const res = await CoralAPI.listRooms(currentToken);
      const list = res.rooms || [];
      setRooms(list);
      if (list.length > 0 && !activeRoomId) {
        setActiveRoomId(list[0].id);
      }
      refreshArchives();
    } catch (err) {
      setHealth(null);
      setErrorMsg(`未检测到本地后端 (${apiBase})，可点击右上角切到「演示模式」预览 UI，或先启动小雨的 FastAPI 服务。(${err.message})`);
    }
  };

  useEffect(() => {
    if (mode === 'demo') {
      setErrorMsg('');
      setHealth({
        status: 'demo',
        version: '1.1.0-demo',
        adapters: {
          xiaoqi: 'antigravity_q1',
          xiaoyu: 'headless',
          xiaoqi_q1_ready: true,
          xiaoyu_headless_ready: true,
        },
      });
      roomGenRef.current += 1;
      snapshotLoadedRef.current = true;
      fallbackRequestedRef.current = false;
      loadingOlderRef.current = false;
      pendingPrependRef.current = null;
      initialScrollDoneRef.current = false;
      scrollIntentRef.current = 'initial';
      seenMsgIdsRef.current = new Set(DEMO_MESSAGES.map((m) => m.msg_id).filter(Boolean));
      setRooms([DEMO_ROOM]);
      setActiveRoomId(DEMO_ROOM.id);
      setActiveRoom(DEMO_ROOM);
      setMessages(DEMO_MESSAGES);
      setMessageMeta(extractWindowMeta({ has_more: false }, DEMO_MESSAGES));
      setSnapshotReady(true);
      setLoadingOlder(false);
      setOlderError('');
      setPendingNewCount(0);
      setLatestReport(DEMO_REPORT);
      setAgentModelsData(DEMO_AGENT_MODELS);
      setAgentModelsError('');
      setArchiveData({
        archive_root: 'archive/deleted_workspaces',
        archives: [
          {
            archive_id: 'R-20261225-DEMO_20261227-163000',
            room_id: 'R-20261225-DEMO',
            title: '演示归档 · 已删房间工作区',
            room_type: 'task',
            archived_at: '2026-12-27T16:30:00+08:00',
            archive_path: 'archive/deleted_workspaces/R-20261225-DEMO_20261227-163000',
            file_count: 3,
            total_bytes: 24576,
            files_preview: ['workspace/main.py', 'workspace/README.md', 'workspace/results.json'],
          },
        ],
        retained_workspaces: [],
      });
      setWsConnected(false);
      return;
    }
    refreshLive();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, currentToken, apiBase]);

  // Reset room window and connect WebSocket (room_snapshot delivers the initial tail window;
  // REST tail=true is only used as fallback when WS snapshot fails to arrive)
  useEffect(() => {
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    setDispatchInfo(null);
    if (mode !== 'live' || !activeRoomId || !currentToken) return;

    const gen = roomGenRef.current + 1;
    roomGenRef.current = gen;
    snapshotLoadedRef.current = false;
    fallbackRequestedRef.current = false;
    loadingOlderRef.current = false;
    pendingPrependRef.current = null;
    initialScrollDoneRef.current = false;
    scrollIntentRef.current = 'initial';
    seenMsgIdsRef.current = new Set();

    setMessages([]);
    setMessageMeta(EMPTY_MESSAGE_META);
    setSnapshotReady(false);
    setLoadingOlder(false);
    setOlderError('');
    setPendingNewCount(0);

    let cancelled = false;

    const applySnapshotWindow = (payload) => {
      if (cancelled || roomGenRef.current !== gen) return;
      const snapMsgs = mergeMessagesBySeq([], Array.isArray(payload?.messages) ? payload.messages : []);
      const snapMeta = extractWindowMeta(payload, snapMsgs);
      const isFirstLoad = !snapshotLoadedRef.current;
      snapshotLoadedRef.current = true;
      setSnapshotReady(true);

      if (isFirstLoad) {
        for (const m of snapMsgs) {
          if (m.msg_id) seenMsgIdsRef.current.add(m.msg_id);
        }
        scrollIntentRef.current = 'initial';
        setMessages((prev) => mergeMessagesBySeq(prev, snapMsgs));
        setMessageMeta(snapMeta);
        return;
      }

      // Same-room reconnect snapshot: keep already-loaded older history when windows overlap/touch
      const prevMsgs = messagesRef.current;
      const snapOldest = snapMsgs.length > 0 ? normalizeSeq(snapMsgs[0].seq) : null;
      const prevLatest = prevMsgs.length > 0 ? normalizeSeq(prevMsgs[prevMsgs.length - 1].seq) : null;
      const hadGap =
        prevMsgs.length > 0 && snapOldest !== null && prevLatest !== null && snapOldest > prevLatest + 1;
      const resetWindow = prevMsgs.length === 0 || hadGap;
      const el = chatScrollRef.current;
      const stick = !el || isNearBottom(el);

      if (resetWindow) {
        seenMsgIdsRef.current = new Set(snapMsgs.map((m) => m.msg_id).filter(Boolean));
        if (stick || hadGap) scrollIntentRef.current = 'initial';
        setMessages(snapMsgs);
      } else {
        const merged = mergeMessagesBySeq(prevMsgs, snapMsgs);
        for (const m of snapMsgs) {
          if (m.msg_id) seenMsgIdsRef.current.add(m.msg_id);
        }
        if (stick && merged.length > prevMsgs.length) {
          scrollIntentRef.current = 'append';
        }
        setMessages(merged);
      }

      setMessageMeta((prev) => {
        const keepPrevCursor =
          !resetWindow &&
          prev.oldestSeq !== null &&
          snapMeta.oldestSeq !== null &&
          prev.oldestSeq < snapMeta.oldestSeq;
        return {
          hasMore: keepPrevCursor ? prev.hasMore : snapMeta.hasMore,
          oldestSeq: keepPrevCursor ? prev.oldestSeq : snapMeta.oldestSeq,
          latestSeq: Math.max(prev.latestSeq || 0, snapMeta.latestSeq || 0) || null,
          roomLatestSeq: Math.max(prev.roomLatestSeq || 0, snapMeta.roomLatestSeq || 0) || null,
          signals: snapMeta.signals || prev.signals,
        };
      });
    };

    const loadTailFallback = async () => {
      if (cancelled || roomGenRef.current !== gen || snapshotLoadedRef.current || fallbackRequestedRef.current) {
        return;
      }
      fallbackRequestedRef.current = true;
      try {
        const msgData = await CoralAPI.listMessagesTail(activeRoomId, currentToken, MESSAGE_WINDOW_SIZE);
        if (cancelled || roomGenRef.current !== gen || snapshotLoadedRef.current) return;
        applySnapshotWindow(msgData);
      } catch (err) {
        if (!cancelled && roomGenRef.current === gen) {
          setErrorMsg(err.message);
        }
      }
    };

    const fallbackTimer = window.setTimeout(() => {
      loadTailFallback();
    }, 900);

    (async () => {
      try {
        const roomData = await CoralAPI.getRoom(activeRoomId, currentToken);
        if (cancelled || roomGenRef.current !== gen) return;
        setActiveRoom(roomData.room);
        if (shouldClearDispatchForRoom(roomData.room)) setDispatchInfo(null);
        setLatestReport(roomData.latest_report || null);
        try {
          const appData = await CoralAPI.listApprovals(activeRoomId, ownerToken || currentToken);
          if (!cancelled && roomGenRef.current === gen) setApprovalInfo(appData);
        } catch {
          if (!cancelled && roomGenRef.current === gen) setApprovalInfo(null);
        }
      } catch (err) {
        if (!cancelled && roomGenRef.current === gen) setErrorMsg(err.message);
      }
    })();

    const ws = CoralAPI.connectRoomWS(activeRoomId, currentToken, {
      onOpen: () => {
        if (roomGenRef.current === gen) setWsConnected(true);
      },
      onClose: () => {
        if (roomGenRef.current === gen) {
          setWsConnected(false);
          setDispatchInfo(null);
          loadTailFallback();
        }
      },
      onError: () => {
        if (roomGenRef.current === gen) {
          setWsConnected(false);
          setDispatchInfo(null);
          loadTailFallback();
        }
      },
      onEvent: (ev) => {
        if (roomGenRef.current !== gen) return;
        if (ev.event === 'room_snapshot') {
          window.clearTimeout(fallbackTimer);
          setActiveRoom(ev.room);
          setDispatchInfo(null);
          setLatestReport(ev.latest_report || null);
          applySnapshotWindow(ev);
        } else if (ev.event === 'message_created') {
          if (ev.room) {
            setActiveRoom(ev.room);
            if (shouldClearDispatchForRoom(ev.room)) setDispatchInfo(null);
          }
          const incomingMsg = ev.message;
          if (incomingMsg) {
            const msgKey = incomingMsg.msg_id || `seq:${incomingMsg.seq}`;
            const isNew = !seenMsgIdsRef.current.has(msgKey);
            if (isNew) {
              seenMsgIdsRef.current.add(msgKey);
              const el = chatScrollRef.current;
              const stick = !el || isNearBottom(el);
              if (stick) {
                scrollIntentRef.current = 'append';
              } else if (incomingMsg.kind !== 'report') {
                setPendingNewCount((c) => c + 1);
              }
            }
            setMessages((prev) => mergeMessagesBySeq(prev, [incomingMsg]));
            setMessageMeta((prev) => {
              const incomingSeq = normalizeSeq(incomingMsg.seq);
              const nextOldest =
                prev.oldestSeq !== null && incomingSeq !== null
                  ? Math.min(prev.oldestSeq, incomingSeq)
                  : prev.oldestSeq ?? incomingSeq;
              const nextLatest = Math.max(prev.latestSeq || 0, incomingSeq || 0) || null;
              const nextRoomLatest = Math.max(prev.roomLatestSeq || 0, incomingSeq || 0) || null;
              return {
                ...prev,
                oldestSeq: nextOldest,
                latestSeq: nextLatest,
                roomLatestSeq: nextRoomLatest,
                signals: updateSignalsFromMessage(prev.signals, incomingMsg),
              };
            });
          }
          setRooms((prev) =>
            prev.map((r) => (r.id === ev.room?.id ? ev.room : r))
          );
        } else if (ev.event === 'room_updated') {
          setActiveRoom(ev.room);
          if (shouldClearDispatchForRoom(ev.room)) setDispatchInfo(null);
          setRooms((prev) => prev.map((r) => (r.id === ev.room.id ? ev.room : r)));
        } else if (ev.event === 'collab_mode_changed') {
          if (ev.room) {
            setActiveRoom(ev.room);
            if (shouldClearDispatchForRoom(ev.room)) setDispatchInfo(null);
            setRooms((prev) => prev.map((r) => (r.id === ev.room.id ? ev.room : r)));
          }
        } else if (ev.event === 'agent_models_updated') {
          if (ev.agent_models && (!ev.room_id || ev.room_id === activeRoomId)) {
            setAgentModelsData(ev.agent_models);
            setAgentModelsError('');
          }
        } else if (ev.event === 'dispatch_status') {
          if (ev.room_id && ev.room_id !== activeRoomId) return;
          if (ev.status === 'running') {
            setDispatchInfo(ev);
          } else {
            setDispatchInfo((prev) => {
              if (!prev) return null;
              if (!ev.agent || prev.agent === ev.agent) return null;
              return prev;
            });
          }
        } else if (ev.event === 'report_ready') {
          if (ev.room) {
            setActiveRoom(ev.room);
            if (shouldClearDispatchForRoom(ev.room)) setDispatchInfo(null);
          }
          if (ev.report) setLatestReport(ev.report);
        } else if (ev.event === 'room_deleted') {
          const deletedId = ev.room_id;
          setRooms((prev) => {
            const next = prev.filter((r) => r.id !== deletedId);
            if (activeRoomId === deletedId) {
              setDispatchInfo(null);
              setActiveRoomId(next[0]?.id || null);
              if (!next.length) {
                setActiveRoom(null);
                setMessages([]);
                setMessageMeta(EMPTY_MESSAGE_META);
                setSnapshotReady(false);
                setPendingNewCount(0);
                setLatestReport(null);
              }
            }
            return next;
          });
        }
      },
    });
    wsRef.current = ws;

    return () => {
      cancelled = true;
      window.clearTimeout(fallbackTimer);
      ws.close();
    };
  }, [mode, activeRoomId, currentToken]);

  const handleLoadOlderMessages = useCallback(async () => {
    if (mode !== 'live' || !activeRoomId || !currentToken) return;
    if (!messageMeta.hasMore || loadingOlderRef.current) return;
    const beforeSeq = messageMeta.oldestSeq ?? normalizeSeq(messages[0]?.seq);
    if (!beforeSeq || beforeSeq <= 1) {
      setMessageMeta((prev) => ({ ...prev, hasMore: false }));
      return;
    }

    const gen = roomGenRef.current;
    loadingOlderRef.current = true;
    setLoadingOlder(true);
    setOlderError('');
    try {
      const data = await CoralAPI.listMessagesBefore(
        activeRoomId,
        currentToken,
        beforeSeq,
        MESSAGE_WINDOW_SIZE
      );
      if (roomGenRef.current !== gen) return;
      const older = Array.isArray(data?.messages) ? data.messages : [];
      const pageMeta = extractWindowMeta(data, older);

      if (older.length > 0) {
        for (const m of older) {
          seenMsgIdsRef.current.add(m.msg_id || `seq:${m.seq}`);
        }
        const el = chatScrollRef.current;
        if (el) {
          pendingPrependRef.current = {
            gen,
            prevScrollHeight: el.scrollHeight,
            prevScrollTop: el.scrollTop,
          };
          scrollIntentRef.current = 'prepend';
        }
        setMessages((prev) => mergeMessagesBySeq(older, prev));
      }

      setMessageMeta((prev) => {
        const nextOldest =
          older.length > 0
            ? Math.min(prev.oldestSeq || Number.MAX_SAFE_INTEGER, pageMeta.oldestSeq || Number.MAX_SAFE_INTEGER)
            : prev.oldestSeq;
        const normalizedOldest =
          nextOldest && nextOldest < Number.MAX_SAFE_INTEGER ? nextOldest : prev.oldestSeq;
        const hasMore =
          older.length === 0 ? false : Boolean(data?.has_more) && normalizedOldest !== null && normalizedOldest > 1;
        const nextRoomLatest = Math.max(prev.roomLatestSeq || 0, pageMeta.roomLatestSeq || 0) || null;
        return {
          hasMore,
          oldestSeq: normalizedOldest,
          latestSeq: Math.max(prev.latestSeq || 0, pageMeta.latestSeq || 0) || null,
          roomLatestSeq: nextRoomLatest,
          signals:
            (pageMeta.roomLatestSeq || 0) >= (prev.roomLatestSeq || 0) &&
            Object.keys(pageMeta.signals).length > 0
              ? pageMeta.signals
              : prev.signals,
        };
      });
    } catch (err) {
      if (roomGenRef.current === gen) {
        setOlderError(err.message || '加载失败');
      }
    } finally {
      if (roomGenRef.current === gen) {
        loadingOlderRef.current = false;
        setLoadingOlder(false);
      }
    }
  }, [mode, activeRoomId, currentToken, messageMeta.hasMore, messageMeta.oldestSeq, messages]);

  const handleChatScroll = useCallback(() => {
    const el = chatScrollRef.current;
    if (!el) return;
    if (isNearBottom(el) && pendingNewCount > 0) {
      setPendingNewCount(0);
    }
    if (
      mode === 'live' &&
      initialScrollDoneRef.current &&
      snapshotLoadedRef.current &&
      messageMeta.hasMore &&
      !loadingOlderRef.current &&
      !olderError &&
      el.scrollHeight > el.clientHeight + 4 &&
      el.scrollTop <= TOP_LOAD_THRESHOLD_PX
    ) {
      handleLoadOlderMessages();
    }
  }, [mode, messageMeta.hasMore, olderError, pendingNewCount, handleLoadOlderMessages]);

  const handleJumpToBottom = useCallback(() => {
    const el = chatScrollRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
    setPendingNewCount(0);
  }, []);

  const handleSaveSettings = (e) => {
    e.preventDefault();
    setApiBase(apiBase);
    saveRoleTokens(tokens);
    setShowSettings(false);
    if (mode === 'live') refreshLive();
  };

  const handleCreateRoom = async (e) => {
    e.preventDefault();
    setErrorMsg('');
    const isChat = newRoom.room_type === 'chat';
    const timeoutSec = newRoom.task_mode === 'code' ? 1200 : 600;
    const permMode = newRoom.permission_mode || 'read_only';
    if (permMode === 'full_rw' && !newRoom.confirm_full_rw) {
      setErrorMsg('选择高风险「完全读写 (full_rw)」前必须先勾选二次确认！');
      return;
    }
    const rawWriteScopeList = newRoom.write_scope
      .split(/[\n,]/)
      .map((s) => s.trim())
      .filter(Boolean);
    const writeScopeList =
      rawWriteScopeList.length > 0
        ? rawWriteScopeList
        : permMode === 'workspace_rw'
        ? ['@workspace']
        : [];

    const payload = {
      title: newRoom.title.trim() || (isChat ? '三人自由聊天室' : '未命名猫鲸协作任务'),
      initial_prompt: newRoom.initial_prompt.trim(),
      room_type: newRoom.room_type,
      burst_limit: Math.max(1, Math.min(6, Number(newRoom.burst_limit) || 2)),
      stop_criteria: isChat ? '' : newRoom.stop_criteria.trim(),
      max_turns: isChat ? 0 : Number(newRoom.max_turns) || 6,
      task_mode: newRoom.task_mode,
      permission_mode: permMode,
      confirm_full_rw: permMode === 'full_rw' && Boolean(newRoom.confirm_full_rw),
      turn_timeout_sec: timeoutSec,
      starter: newRoom.starter,
      adapter_xiaoqi: newRoom.adapter_xiaoqi,
      adapter_xiaoyu: newRoom.adapter_xiaoyu,
      write_scope: writeScopeList,
      auto_start: newRoom.auto_start,
    };

    if (mode === 'demo') {
      const id = `R-DEMO-${Date.now().toString().slice(-4)}`;
      const room = {
        ...DEMO_ROOM,
        ...payload,
        id,
        status: payload.auto_start ? 'RUNNING' : 'DRAFT',
        turn_count: 0,
        current_stage: 1,
        stage_start_seq: 0,
        stage_start_turn: 0,
        stage_turn_count: 0,
        stages: [{ room_id: id, stage: 1, stop_criteria: payload.stop_criteria, start_seq: 0, start_turn: 0, ready_msg_id: null, approved_msg_id: null, completed_at: null }],
        burst_remaining: isChat && payload.auto_start ? payload.burst_limit : 0,
        waiting_for_owner: isChat && !payload.auto_start,
        active_speaker: payload.auto_start ? payload.starter : null,
        next_speaker: payload.starter,
        last_agent_sender: null,
        expected_seq: 1,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      };
      const initMsg = {
        room_id: id,
        seq: 1,
        msg_id: `msg-${Date.now()}`,
        sender: 'owner',
        mentions: [payload.starter],
        kind: isChat ? 'chat' : 'owner_cmd',
        reply_to: null,
        turn_no: 0,
        stage: 1,
        content: payload.initial_prompt || `任务启动：${room.title}`,
        refs: writeScopeList,
        created_at: new Date().toISOString(),
      };
      seenMsgIdsRef.current = new Set([initMsg.msg_id]);
      scrollIntentRef.current = 'initial';
      setRooms((prev) => [room, ...prev]);
      setActiveRoomId(id);
      setActiveRoom(room);
      setMessages([initMsg]);
      setMessageMeta(extractWindowMeta({ has_more: false }, [initMsg]));
      setPendingNewCount(0);
      setOlderError('');
      setLatestReport(null);
      setShowCreateModal(false);
      return;
    }

    try {
      const res = await CoralAPI.createRoom(payload, ownerToken);
      setRooms((prev) => [res.room, ...prev]);
      setActiveRoomId(res.room.id);
      setActiveRoom(res.room);
      setShowCreateModal(false);
      setNewRoom((prev) => ({ ...prev, title: '', initial_prompt: '', confirm_full_rw: false }));
    } catch (err) {
      setErrorMsg(`创建房间失败: ${err.message}`);
    }
  };

  const openDeleteModal = (rm, e) => {
    e.stopPropagation();
    setDeleteTargetRoom(rm);
    setDeleteSummaryChecked(false);
    setDeleteWorkspaceChecked(false);
    setDeleteForceChecked(isRoomInFlight(rm));
  };

  const handleConfirmDeleteRoom = async () => {
    if (!deleteTargetRoom || deletingRoom) return;
    setErrorMsg('');
    const targetId = deleteTargetRoom.id;
    if (mode === 'demo') {
      setRooms((prev) => {
        const next = prev.filter((r) => r.id !== targetId);
        if (activeRoomId === targetId) {
          setActiveRoomId(next[0]?.id || null);
          if (!next.length) {
            setActiveRoom(null);
            setMessages([]);
            setLatestReport(null);
          }
        }
        return next;
      });
      if (deleteWorkspaceChecked) {
        const ts = new Date().toISOString().replace(/[-:]/g, '').slice(0, 15).replace('T', '-');
        const aid = `${targetId}_${ts}`;
        setArchiveData((prev) => ({
          ...prev,
          archives: [
            {
              archive_id: aid,
              room_id: targetId,
              title: deleteTargetRoom.title,
              room_type: deleteTargetRoom.room_type || 'task',
              archived_at: new Date().toISOString(),
              archive_path: `archive/deleted_workspaces/${aid}`,
              file_count: 1,
              total_bytes: 1024,
              files_preview: ['workspace/demo.txt'],
            },
            ...prev.archives,
          ],
        }));
      }
      setDeleteTargetRoom(null);
      return;
    }
    setDeletingRoom(true);
    try {
      const res = await CoralAPI.deleteRoom(
        targetId,
        {
          force: deleteForceChecked,
          deleteSummary: deleteSummaryChecked,
          deleteWorkspace: deleteWorkspaceChecked,
        },
        ownerToken
      );
      setRooms((prev) => {
        const next = prev.filter((r) => r.id !== targetId);
        if (activeRoomId === targetId) {
          setActiveRoomId(next[0]?.id || null);
          if (!next.length) {
            setActiveRoom(null);
            setMessages([]);
            setLatestReport(null);
          }
        }
        return next;
      });
      if (res?.workspace_error) {
        setErrorMsg(`房间已删除，但工作区归档失败（原文件未删除）: ${res.workspace_error}`);
      }
      setDeleteTargetRoom(null);
      refreshArchives();
    } catch (err) {
      setErrorMsg(`删除房间失败: ${err.message}`);
    } finally {
      setDeletingRoom(false);
    }
  };

  const handleOpenArchivesView = () => {
    setViewMode('archives');
    if (mode === 'live') refreshArchives();
  };

  const handleArchiveRetained = async (roomId) => {
    if (!roomId || archiveBusyId) return;
    setArchiveError('');
    if (mode === 'demo') return;
    setArchiveBusyId(roomId);
    try {
      await CoralAPI.archiveRetainedWorkspace(roomId, ownerToken);
      await refreshArchives();
    } catch (err) {
      setArchiveError(`移入归档箱失败: ${err.message}`);
    } finally {
      setArchiveBusyId(null);
    }
  };

  const openConfirmDeleteArchive = (item) => {
    setConfirmDeleteArchive(item);
    setConfirmDeleteArchiveChecked(false);
  };

  const handleConfirmDeleteArchive = async () => {
    if (!confirmDeleteArchive || !confirmDeleteArchiveChecked || deletingArchive) return;
    const aid = confirmDeleteArchive.archive_id;
    setArchiveError('');
    if (mode === 'demo') {
      setArchiveData((prev) => ({
        ...prev,
        archives: prev.archives.filter((a) => a.archive_id !== aid),
      }));
      setConfirmDeleteArchive(null);
      return;
    }
    setDeletingArchive(true);
    try {
      await CoralAPI.deleteArchivedWorkspace(aid, ownerToken, true);
      setConfirmDeleteArchive(null);
      await refreshArchives();
    } catch (err) {
      setArchiveError(`永久删除归档失败: ${err.message}`);
    } finally {
      setDeletingArchive(false);
    }
  };

  const refreshApprovals = async (roomId = activeRoomId) => {
    if (mode !== 'live' || !roomId || !(ownerToken || currentToken)) return;
    try {
      const appData = await CoralAPI.listApprovals(roomId, ownerToken || currentToken);
      setApprovalInfo(appData);
    } catch {
      // ignore non-fatal approval fetch errors
    }
  };

  const refreshAgentModels = useCallback(
    async (roomId = activeRoomId) => {
      if (mode === 'demo') {
        setAgentModelsError('');
        setAgentModelsData((prev) => (prev?.agents?.length ? prev : DEMO_AGENT_MODELS));
        return;
      }
      if (!roomId || !currentToken) {
        setAgentModelsData({ room_id: null, agents: [] });
        setAgentModelsError('');
        return;
      }
      setAgentModelsLoading(true);
      setAgentModelsError('');
      try {
        const data = await CoralAPI.getRoomAgentModels(roomId, currentToken);
        setAgentModelsData({
          room_id: data.room_id || roomId,
          agents: Array.isArray(data.agents) ? data.agents : [],
        });
      } catch (err) {
        setAgentModelsError(`读取模型能力失败: ${err.message}`);
      } finally {
        setAgentModelsLoading(false);
      }
    },
    [mode, activeRoomId, currentToken]
  );

  useEffect(() => {
    if (mode === 'demo') {
      setAgentModelsData(DEMO_AGENT_MODELS);
      setAgentModelsError('');
      return;
    }
    if (!activeRoomId || !currentToken) {
      setAgentModelsData({ room_id: null, agents: [] });
      setAgentModelsError('');
      return;
    }
    refreshAgentModels(activeRoomId);
  }, [mode, activeRoomId, currentToken, refreshAgentModels]);

  const handleUpdateAgentModel = async (agentId, patch) => {
    if (!activeRoom || !agentId || !patch || agentModelBusyId) return;
    setAgentModelsError('');
    if (mode === 'demo') {
      setAgentModelsData((prev) => ({
        ...prev,
        agents: (prev.agents || []).map((ag) => {
          if (ag.agent_id !== agentId || ag.locked) return ag;
          return {
            ...ag,
            model: patch.model !== undefined ? patch.model : ag.model,
            reasoning_effort:
              patch.reasoning_effort !== undefined ? patch.reasoning_effort : ag.reasoning_effort,
            source: 'room',
          };
        }),
      }));
      showToast('演示模式：已切换模型/强度（下一轮生效）');
      return;
    }
    setAgentModelBusyId(agentId);
    try {
      const updated = await CoralAPI.updateRoomAgentModel(
        activeRoom.id,
        agentId,
        patch,
        ownerToken
      );
      setAgentModelsData({
        room_id: updated.room_id || activeRoom.id,
        agents: Array.isArray(updated.agents) ? updated.agents : [],
      });
      const changedAg = (updated.agents || []).find((a) => a.agent_id === agentId);
      const effLabel = changedAg?.reasoning_effort ? ` · ${changedAg.reasoning_effort}` : '';
      showToast(`已保存 ${changedAg?.display_name || agentId}（${changedAg?.model || ''}${effLabel}），下一轮生效`);
    } catch (err) {
      setAgentModelsError(`更新模型/强度失败: ${err.message}`);
    } finally {
      setAgentModelBusyId('');
    }
  };

  const handleChangePermissionMode = async (targetMode, confirmFullRw = false) => {
    if (!activeRoom || approvalBusy) return;
    if (targetMode === 'full_rw' && !confirmFullRw) {
      setFullRwConfirmChecked(false);
      setShowFullRwModal(true);
      return;
    }
    setErrorMsg('');
    if (mode === 'demo') {
      setActiveRoom((r) => ({ ...r, permission_mode: targetMode }));
      setShowFullRwModal(false);
      return;
    }
    setApprovalBusy(true);
    try {
      const res = await CoralAPI.updatePermissionMode(
        activeRoom.id,
        { permission_mode: targetMode, confirm_full_rw: Boolean(confirmFullRw) },
        ownerToken
      );
      if (res.room) setActiveRoom(res.room);
      await refreshApprovals(activeRoom.id);
      setShowFullRwModal(false);
    } catch (err) {
      setErrorMsg(`切换权限档位失败: ${err.message}`);
    } finally {
      setApprovalBusy(false);
    }
  };

  const handleStartNewStage = async (e) => {
    e.preventDefault();
    if (!activeRoom) return;
    setErrorMsg('');
    const payload = {
      add_turns: Math.max(1, Math.min(100, Number(newStageForm.add_turns) || 6)),
      stop_criteria: newStageForm.stop_criteria.trim() || undefined,
      starter: newStageForm.starter,
      auto_resume: Boolean(newStageForm.auto_resume),
    };
    if (mode === 'demo') {
      const nextStage = (activeRoom.current_stage || 1) + 1;
      setActiveRoom((r) => ({
        ...r,
        status: payload.auto_resume ? 'RUNNING' : 'PAUSED_BY_OWNER',
        current_stage: nextStage,
        stage_start_turn: r.turn_count,
        stage_turn_count: 0,
        max_turns: r.max_turns + payload.add_turns,
        stop_criteria: payload.stop_criteria || r.stop_criteria,
      }));
      setShowNewStageModal(false);
      return;
    }
    try {
      const res = await CoralAPI.startNewStage(activeRoom.id, payload, ownerToken);
      if (res.room) setActiveRoom(res.room);
      if (res.stage_message) {
        const msgKey = res.stage_message.msg_id || `seq:${res.stage_message.seq}`;
        seenMsgIdsRef.current.add(msgKey);
        scrollIntentRef.current = 'append';
        setMessages((prev) => mergeMessagesBySeq(prev, [res.stage_message]));
      }
      setShowNewStageModal(false);
    } catch (err) {
      setErrorMsg(`开启新阶段失败: ${err.message}`);
    }
  };

  const handleGrantWorkspaceWrite = async () => {
    await handleChangePermissionMode('workspace_rw', false);
  };

  const handleRevokeWorkspaceWrite = async () => {
    await handleChangePermissionMode('read_only', false);
  };

  const handleControl = async (action) => {
    if (!activeRoom) return;
    setErrorMsg('');
    if (mode === 'demo') {
      if (action === 'start') {
        setActiveRoom((r) => ({ ...r, status: 'RUNNING', active_speaker: r.starter }));
      } else if (action === 'pause') {
        setActiveRoom((r) => ({ ...r, status: 'PAUSED_BY_OWNER', active_speaker: null }));
      } else if (action === 'stop') {
        setActiveRoom((r) => ({ ...r, status: 'PAUSED_BY_OWNER', active_speaker: null }));
        setLatestReport({
          ...DEMO_REPORT,
          room_id: activeRoom.id,
          final_status: 'PAUSED_BY_OWNER',
          turn_count: activeRoom.turn_count,
          max_turns: activeRoom.max_turns,
          generated_at: new Date().toISOString(),
        });
      } else if (action === 'extend') {
        setActiveRoom((r) => ({ ...r, max_turns: r.max_turns + 2, status: 'RUNNING' }));
      }
      return;
    }

    try {
      if (action === 'start') {
        const res = await CoralAPI.startRoom(activeRoom.id, {}, ownerToken);
        setActiveRoom(res.room);
      } else if (action === 'pause') {
        const res = await CoralAPI.pauseRoom(activeRoom.id, ownerToken);
        setActiveRoom(res.room);
      } else if (action === 'stop') {
        const res = await CoralAPI.stopRoom(activeRoom.id, '主人通过前端一键急停', ownerToken);
        setActiveRoom(res.room);
        if (res.report) setLatestReport(res.report);
      } else if (action === 'extend') {
        const res = await CoralAPI.extendRoom(activeRoom.id, 2, true, ownerToken);
        setActiveRoom(res.room);
      }
    } catch (err) {
      setErrorMsg(`控制指令失败: ${err.message}`);
    }
  };

  const handleSendMessage = async ({ resume = false } = {}) => {
    if (!activeRoom || !draftText.trim() || sending) return;
    setErrorMsg('');
    const seenRefKeys = new Set();
    const refs = [];
    for (const p of draftRefItems.map((it) => it.path)) {
      const normKey = p.toLowerCase();
      if (!seenRefKeys.has(normKey)) {
        seenRefKeys.add(normKey);
        refs.push(p);
      }
    }
    const text = draftText.trim();
    const mergedMentions = [...draftMentions];
    if (/(?:@小七|@xiaoqi)/i.test(text) && !mergedMentions.includes('xiaoqi')) {
      mergedMentions.push('xiaoqi');
    }
    if (/(?:@小雨|@xiaoyu)/i.test(text) && !mergedMentions.includes('xiaoyu')) {
      mergedMentions.push('xiaoyu');
    }
    const effectiveKind =
      role === 'owner' && activeRoom.room_type === 'chat' && draftKind === 'owner_cmd'
        ? 'chat'
        : draftKind;
    const payload = {
      kind: effectiveKind,
      content: text,
      mentions: mergedMentions,
      reply_to: draftReplyTo.trim() || null,
      refs,
      expected_seq: activeRoom.expected_seq,
      resume: role === 'owner' ? Boolean(resume) : false,
    };

    if (mode === 'demo') {
      const nextSeq = messages.reduce((mx, m) => Math.max(mx, Number(m.seq) || 0), 0) + 1;
      const isAgent = role === 'xiaoqi' || role === 'xiaoyu';
      const newTurn = isAgent ? activeRoom.turn_count + 1 : activeRoom.turn_count;
      const msg = {
        room_id: activeRoom.id,
        seq: nextSeq,
        msg_id: `demo-${Date.now()}`,
        sender: role,
        mentions: draftMentions,
        kind: draftKind,
        reply_to: payload.reply_to,
        turn_no: newTurn,
        content: payload.content,
        refs,
        created_at: new Date().toISOString(),
      };
      seenMsgIdsRef.current.add(msg.msg_id);
      scrollIntentRef.current = 'append';
      setMessages((prev) => mergeMessagesBySeq(prev, [msg]));
      const completed =
        draftKind === 'approved_done' &&
        latestReadyMsg &&
        latestReadyMsg.sender !== role;
      setActiveRoom((r) => ({
        ...r,
        turn_count: newTurn,
        expected_seq: nextSeq,
        last_agent_sender: isAgent ? role : r.last_agent_sender,
        status: completed
          ? 'COMPLETED'
          : newTurn >= r.max_turns
          ? 'PAUSED_LIMIT'
          : r.status,
      }));
      if (completed) {
        setLatestReport({
          ...DEMO_REPORT,
          room_id: activeRoom.id,
          final_status: 'COMPLETED',
          turn_count: newTurn,
          max_turns: activeRoom.max_turns,
          ready_msg_id: latestReadyMsg.msg_id,
          approved_msg_id: msg.msg_id,
          generated_at: new Date().toISOString(),
        });
      }
      setDraftText('');
      setDraftRefItems([]);
      setDraftReplyTo('');
      return;
    }

    setSending(true);
    try {
      const res = await CoralAPI.postMessage(activeRoom.id, payload, currentToken);
      if (res.room) setActiveRoom(res.room);
      if (res.message) {
        const msgKey = res.message.msg_id || `seq:${res.message.seq}`;
        seenMsgIdsRef.current.add(msgKey);
        scrollIntentRef.current = 'append';
        setMessages((prev) => mergeMessagesBySeq(prev, [res.message]));
        setMessageMeta((prev) => {
          const incomingSeq = normalizeSeq(res.message.seq);
          return {
            ...prev,
            oldestSeq:
              prev.oldestSeq !== null && incomingSeq !== null
                ? Math.min(prev.oldestSeq, incomingSeq)
                : prev.oldestSeq ?? incomingSeq,
            latestSeq: Math.max(prev.latestSeq || 0, incomingSeq || 0) || null,
            roomLatestSeq: Math.max(prev.roomLatestSeq || 0, incomingSeq || 0) || null,
            signals: updateSignalsFromMessage(prev.signals, res.message),
          };
        });
      }
      setDraftText('');
      setDraftRefItems([]);
      setDraftReplyTo('');
    } catch (err) {
      setErrorMsg(`发送失败: ${err.message}`);
    } finally {
      setSending(false);
    }
  };

  const toggleMention = (target) => {
    setDraftMentions((prev) =>
      prev.includes(target) ? prev.filter((x) => x !== target) : [...prev, target]
    );
  };

  const canUseNativePicker = mode === 'live' && Boolean(tokens.owner);
  const handlePickLocalPaths = async (pickMode) => {
    if (!canUseNativePicker) {
      showToast(
        mode === 'demo'
          ? '演示模式无法打开本机资源管理器'
          : '请先在右上角 ⚙️ 设置 → Token 登录 中配置 owner Token'
      );
      return;
    }
    if (pickingMode) return;
    setShowAttachDrawer(false);
    setPickingMode(pickMode);
    setErrorMsg('');
    try {
      const res = await CoralAPI.pickLocalPaths(
        { mode: pickMode, initial_dir: null },
        tokens.owner
      );
      if (res?.cancelled || !Array.isArray(res?.paths) || res.paths.length === 0) {
        return;
      }
      const itemKind = pickMode === 'folder' ? 'folder' : 'file';
      setDraftRefItems((prev) => {
        const seen = new Set(prev.map((it) => it.path.toLowerCase()));
        const next = [...prev];
        for (const p of res.paths) {
          const clean = String(p || '').trim();
          if (clean && !seen.has(clean.toLowerCase())) {
            seen.add(clean.toLowerCase());
            next.push({ path: clean, kind: itemKind });
          }
        }
        return next;
      });
      showToast(
        itemKind === 'folder'
          ? '已添加文件夹引用'
          : `已添加 ${res.paths.length} 个文件引用`
      );
    } catch (err) {
      const msg = String(err?.message || err);
      if (msg.includes('PICKER_BUSY') || msg.includes('409')) {
        showToast('资源管理器选择框已打开，请先完成当前选择');
      } else {
        setErrorMsg(`打开资源管理器失败: ${msg}`);
      }
    } finally {
      setPickingMode(null);
    }
  };

  const handleClickDraftRefItem = async (item) => {
    if (item.kind === 'folder') {
      const ok = await copyText(item.path);
      showToast(
        ok ? '已复制文件夹路径（暂不支持目录内容预览）' : '复制失败，请手动复制路径'
      );
      return;
    }
    setPreviewTarget(parseFileTarget(item.path));
  };

  const removeDraftRefItem = (targetPath) => {
    setDraftRefItems((prev) => prev.filter((it) => it.path !== targetPath));
  };

  const handleToggleAutoParallel = async () => {
    if (!activeRoom || activeRoom.room_type === 'chat' || autoParallelBusy) return;
    const nextEnabled = !Boolean(activeRoom.auto_parallel_enabled);
    setErrorMsg('');
    if (mode === 'demo') {
      setActiveRoom((prev) =>
        prev ? { ...prev, auto_parallel_enabled: nextEnabled } : prev
      );
      setRooms((prev) =>
        prev.map((r) => (r.id === activeRoom.id ? { ...r, auto_parallel_enabled: nextEnabled } : r))
      );
      return;
    }
    setAutoParallelBusy(true);
    try {
      const res = await CoralAPI.setAutoParallel(activeRoom.id, nextEnabled, ownerToken);
      if (res?.room) {
        setActiveRoom(res.room);
        setRooms((prev) => prev.map((r) => (r.id === res.room.id ? res.room : r)));
      }
    } catch (err) {
      setErrorMsg(`切换串并自动循环策略失败: ${err.message}`);
    } finally {
      setAutoParallelBusy(false);
    }
  };

  const handleToggleCollabMode = async (targetMode) => {
    if (!activeRoom || activeRoom.room_type === 'chat') return;
    setErrorMsg('');
    if (mode === 'demo') {
      const nextState =
        targetMode === 'async_window'
          ? {
              window_seq: 1,
              window_id: 'W-1',
              barrier_id: 'B-001',
              integrator: 'xiaoqi',
              required_agents: ['xiaoqi', 'xiaoyu'],
              active_speakers: ['xiaoqi', 'xiaoyu'],
              arrived: {},
              closer: null,
              awaiting_closer: false,
            }
          : { ...(activeRoom.collab_state || {}), window_id: null, active_speakers: [], awaiting_closer: false };
      setActiveRoom((prev) =>
        prev
          ? {
              ...prev,
              collab_mode: targetMode,
              active_speakers: targetMode === 'async_window' ? ['xiaoqi', 'xiaoyu'] : [],
              collab_state: nextState,
            }
          : prev
      );
      return;
    }
    setCollabBusy(true);
    try {
      const payload =
        targetMode === 'async_window'
          ? { mode: 'async_window', auto_dispatch: true }
          : { mode: 'sync', auto_dispatch: false };
      const res = await CoralAPI.setCollabMode(activeRoom.id, payload, ownerToken);
      if (res?.room) {
        setActiveRoom(res.room);
        setRooms((prev) => prev.map((r) => (r.id === res.room.id ? res.room : r)));
      }
    } catch (err) {
      setErrorMsg(`切换协作模式失败: ${err.message}`);
    } finally {
      setCollabBusy(false);
    }
  };

  const handleCheckProtocolGate = async () => {
    if (!activeRoom || activeRoom.room_type === 'chat') return;
    setErrorMsg('');
    if (mode === 'demo') {
      const demoGate = {
        ok: true,
        has_protocol_files: true,
        error_codes: [],
        errors: [],
        stale_hids: [],
        checked_files: 6,
      };
      setGateInfo(demoGate);
      showToast('🛡️ 协议门禁通过（已校验 6 个哈希文件）');
      return;
    }
    setGateBusy(true);
    try {
      const res = await CoralAPI.getProtocolGate(activeRoom.id, currentToken);
      setGateInfo(res);
      if (res?.ok) {
        showToast(
          res.has_protocol_files
            ? `🛡️ 协议门禁通过（已校验 ${res.checked_files ?? 0} 个哈希文件）`
            : '🛡️ 协议门禁通过（未启用 v0.2 协议文件）'
        );
      }
    } catch (err) {
      setErrorMsg(`协议门禁体检失败: ${err.message}`);
    } finally {
      setGateBusy(false);
    }
  };

  const isChatRoom = activeRoom?.room_type === 'chat';
  const autoParallelEnabled = !isChatRoom && Boolean(activeRoom?.auto_parallel_enabled);
  const collabMode = !isChatRoom && activeRoom?.collab_mode === 'async_window' ? 'async_window' : 'sync';
  const visibleMessages = useMemo(
    () => messages.filter((m) => m.kind !== 'report'),
    [messages]
  );
  const collabState = activeRoom?.collab_state || {};
  const activeSpeakers = Array.isArray(activeRoom?.active_speakers)
    ? activeRoom.active_speakers
    : activeRoom?.active_speaker
    ? [activeRoom.active_speaker]
    : [];
  const liveDispatchAgent =
    activeRoom?.status === 'RUNNING' &&
    dispatchInfo?.room_id === activeRoom?.id &&
    dispatchInfo?.agent &&
    (activeSpeakers.length === 0 || activeSpeakers.includes(dispatchInfo.agent))
      ? dispatchInfo.agent
      : null;
  const thinkingAgent =
    activeRoom?.status === 'RUNNING' ? activeSpeakers[0] || liveDispatchAgent : null;
  const arrivedMap = collabState?.arrived && typeof collabState.arrived === 'object' ? collabState.arrived : {};
  const requiredAgents =
    Array.isArray(collabState?.required_agents) && collabState.required_agents.length > 0
      ? collabState.required_agents
      : ['xiaoqi', 'xiaoyu'];
  const isPausedRoom = Boolean(
    activeRoom &&
      ['PAUSED_BY_OWNER', 'PAUSED_LIMIT', 'PAUSED_ERROR', 'PAUSED_NEEDS_OWNER_INPUT', 'COMPLETED'].includes(
        activeRoom.status
      )
  );
  const canSendAndResume = Boolean(
    role === 'owner' &&
      activeRoom &&
      ['PAUSED_BY_OWNER', 'PAUSED_ERROR', 'PAUSED_NEEDS_OWNER_INPUT'].includes(activeRoom.status) &&
      (isChatRoom || activeRoom.turn_count < activeRoom.max_turns)
  );
  const canOwnerPostNow = Boolean(
    activeRoom && (activeRoom.status === 'RUNNING' || (role === 'owner' && isPausedRoom))
  );
  const effectivePermissionMode =
    approvalInfo?.permission_mode || activeRoom?.permission_mode || 'read_only';
  const waitingForOwner = Boolean(
    activeRoom?.status === 'PAUSED_NEEDS_OWNER_INPUT' ||
      (isChatRoom &&
        activeSpeakers.length === 0 &&
        (activeRoom?.waiting_for_owner ||
          (activeRoom?.status === 'RUNNING' &&
            !activeRoom?.active_speaker &&
            !activeRoom?.next_speaker &&
            !liveDispatchAgent)))
  );
  const effectiveWriteScope = approvalInfo?.effective_write_scope || [];
  const hasActiveWriteGrant = effectiveWriteScope.length > 0 && Boolean(approvalInfo?.active_approval_id);
  const remainingGrantMins = (() => {
    if (!approvalInfo?.active_expires_at) return null;
    const ms = Date.parse(approvalInfo.active_expires_at) - Date.now();
    if (!Number.isFinite(ms) || ms <= 0) return 0;
    return Math.max(1, Math.ceil(ms / 60000));
  })();
  const turnPct =
    activeRoom && !isChatRoom
      ? Math.min(100, Math.round((activeRoom.turn_count / Math.max(1, activeRoom.max_turns)) * 100))
      : 100;
  const reportStages =
    latestReport?.stages?.length > 0 ? latestReport.stages : activeRoom?.stages || [];
  const hasReportData = Boolean(latestReport || reportStages.length > 0);
  const isCompletedReport =
    activeRoom?.status === 'COMPLETED' || latestReport?.final_status === 'COMPLETED';
  const canRenameRoom = Boolean(activeRoom && (role === 'owner' || mode === 'demo'));
  const startEditRoomTitle = useCallback(() => {
    if (!canRenameRoom || !activeRoom || titleSaving) return;
    titleCancelRef.current = false;
    setTitleDraft(activeRoom.title || '');
    setEditingTitle(true);
  }, [canRenameRoom, activeRoom, titleSaving]);
  const cancelEditRoomTitle = useCallback(() => {
    titleCancelRef.current = true;
    setEditingTitle(false);
    setTitleDraft('');
  }, []);
  const commitRoomTitle = useCallback(async () => {
    if (titleCancelRef.current) {
      titleCancelRef.current = false;
      return;
    }
    if (!activeRoom || titleSaving) return;
    const trimmed = titleDraft.trim();
    if (!trimmed) {
      showToast('房间名不能为空');
      setEditingTitle(false);
      setTitleDraft('');
      return;
    }
    if (trimmed === activeRoom.title) {
      setEditingTitle(false);
      setTitleDraft('');
      return;
    }
    if (trimmed.length > 200) {
      showToast('房间名最多 200 个字符');
      return;
    }
    if (mode === 'demo') {
      const updated = { ...activeRoom, title: trimmed };
      setActiveRoom(updated);
      setRooms((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setEditingTitle(false);
      setTitleDraft('');
      showToast('房间名已更新（演示模式）');
      return;
    }
    setTitleSaving(true);
    setErrorMsg('');
    try {
      const res = await CoralAPI.updateRoomTitle(activeRoom.id, trimmed, ownerToken || currentToken);
      const updated = res?.room || { ...activeRoom, title: trimmed };
      setActiveRoom(updated);
      setRooms((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setEditingTitle(false);
      setTitleDraft('');
      showToast('房间名已更新');
    } catch (err) {
      setErrorMsg(`修改房间名失败: ${err.message}`);
      setEditingTitle(false);
      setTitleDraft('');
    } finally {
      setTitleSaving(false);
    }
  }, [activeRoom, titleDraft, titleSaving, mode, ownerToken, currentToken, showToast]);
  const dynamicIslandState = useMemo(
    () =>
      selectDynamicIslandState({
        activeRoom,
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
      }),
    [
      activeRoom,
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
    ]
  );
  const handleDynamicIslandAction = useCallback(
    (actionType) => {
      if (actionType === 'focus_composer') {
        composerInputRef.current?.focus();
        composerInputRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      } else if (actionType === 'open_report') {
        setShowReportModal(true);
      } else if (actionType === 'dismiss_error') {
        setErrorMsg('');
      } else if (actionType === 'dismiss_gate') {
        setGateInfo(null);
      } else if (actionType === 'resume') {
        handleControl('start');
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [activeRoom, mode, currentToken]
  );

  return (
    <>
      <GlassDefs />
      <div className="app-shell">
      {/* Sidebar */}
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-title">
            <div className="brand-logo" role="img" aria-label="猫鲸双核 Logo" title="猫鲸双核">
              <span className="brand-logo-emoji">🐱</span>
              <span className="brand-logo-emoji">🐋</span>
            </div>
            <div>
              <h1>珊瑚交流群</h1>
              <small>Coral Chat Hub · v0.6.0</small>
            </div>
          </div>
          <div className="brand-actions">
            <button
              className="conn-pill"
              onClick={() => setMode((m) => (m === 'live' ? 'demo' : 'live'))}
              title="点击切换本地实连 / 演示模式"
            >
              <span className={`conn-dot ${mode === 'demo' ? 'demo' : health ? 'live' : 'off'}`} />
              {mode === 'demo' ? '演示模式' : wsConnected ? 'Live WS' : health ? 'HTTP 在线' : '未连接'}
            </button>
            <button
              type="button"
              className="btn btn-sm icon-btn brand-gear-btn"
              onClick={() => openSettings('token')}
              aria-label="打开设置（Token 登录 / 外观 / 存储位置）"
              title="设置（Token 登录 / 外观 / 存储位置）"
            >
              <Settings size={15} />
            </button>
          </div>
        </div>

        <div style={{ display: 'flex', gap: 8 }}>
          <button
            className="btn btn-primary"
            style={{ flex: 1 }}
            disabled={role !== 'owner' && mode === 'live'}
            onClick={() => setShowCreateModal(true)}
            title={role !== 'owner' ? '仅主人账号可新建协作房间' : ''}
          >
            <Plus size={15} /> 新建协作房间
          </button>
          {mode === 'live' && (
            <button
              type="button"
              className="btn icon-btn"
              style={ICON_BTN_STYLE}
              onClick={refreshLive}
              aria-label="刷新房间列表"
              title="刷新房间列表"
            >
              <RefreshCw size={15} />
            </button>
          )}
        </div>

        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', fontSize: 11 }}>
          <span
            className="conn-pill"
            style={{ cursor: 'default', padding: '3px 8px' }}
            title="小七 Antigravity Q1 桥接状态（复用 Google AI Pro 订阅）"
          >
            <span
              className={`conn-dot ${
                health?.adapters?.xiaoqi_q1_ready ? 'live' : health ? 'demo' : 'off'
              }`}
            />
            🐱 Q1: {health?.adapters?.xiaoqi_q1_ready ? '已就绪' : health ? '待接入/Manual' : '离线'}
          </span>
          <span
            className="conn-pill"
            style={{ cursor: 'default', padding: '3px 8px' }}
            title="小雨 DeepSeek Headless CLI 状态"
          >
            <span
              className={`conn-dot ${
                health?.adapters?.xiaoyu_headless_ready || health?.adapters?.xiaoyu === 'headless'
                  ? 'live'
                  : health
                  ? 'demo'
                  : 'off'
              }`}
            />
            🐋 DSH: {health?.adapters?.xiaoyu_headless_ready || health?.adapters?.xiaoyu === 'headless' ? '已就绪' : health ? 'Mock/Manual' : '离线'}
          </span>
        </div>

        <div className="section-label" style={{ marginBottom: 0 }}>
          <span>协作房间 ({rooms.length})</span>
          <span
            style={{
              fontSize: 10,
              maxWidth: 155,
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
            }}
            title={projectRootLabel}
          >
            存储: {hubPaths.project_root || '相对配置'}
          </span>
        </div>

        <div className="room-list">
          {rooms.map((rm) => {
            const rmIsChat = rm.room_type === 'chat';
            return (
              <div key={rm.id} className="room-item-wrap">
                <button
                  className={`room-item ${viewMode === 'chat' && rm.id === activeRoomId ? 'active' : ''}`}
                  onClick={() => {
                    setActiveRoomId(rm.id);
                    setViewMode('chat');
                  }}
                >
                  <div className="room-item-top">
                    <span className="room-item-title">
                      {rmIsChat ? '💬 ' : '🎯 '}
                      {rm.title}
                    </span>
                    <span className={`badge ${rm.status}`}>
                      {rm.status === 'PAUSED_NEEDS_OWNER_INPUT' ? '❓ 待主人回复' : rm.status}
                    </span>
                  </div>
                  <div className="room-item-meta">
                    <span>{rm.id}</span>
                    <span>
                      {rmIsChat
                        ? `闲聊 ${rm.turn_count} 条 · ∞`
                        : `Turn ${rm.turn_count}/${rm.max_turns} · ${rm.task_mode === 'code' ? '1200s' : '600s'}`}
                    </span>
                  </div>
                </button>
                {(role === 'owner' || mode === 'demo') && (
                  <button
                    type="button"
                    className="room-delete-btn"
                    title="显式删除此房间"
                    aria-label={`显式删除房间 ${rm.title}`}
                    onClick={(e) => openDeleteModal(rm, e)}
                  >
                    <Trash2 size={14} />
                  </button>
                )}
              </div>
            );
          })}
          {rooms.length === 0 && (
            <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '12px 4px', lineHeight: 1.6 }}>
              暂无房间。{mode === 'live' && !currentToken ? '请先点右上角 ⚙️ 设置填入本地 Bearer Token，或点击状态胶囊切到「演示模式」预览～' : '点击上方「新建协作房间」开启猫鲸多轮讨论！'}
            </div>
          )}
        </div>

        <div className="sidebar-footer">
          <div
            className={`role-status-chip ${role}`}
            data-role={role}
            title="当前使用身份（请在右上角 ⚙️ 设置 → Token 登录中切换）"
          >
            <RoleAvatar role={role} size="sm" />
            <span>{ROLE_META[role].label}</span>
          </div>
          <button
            className={`btn archive-nav-btn ${viewMode === 'archives' ? 'active' : ''}`}
            onClick={handleOpenArchivesView}
            title="统一管理删除房间后归档的工作区文件（需二次确认才能彻底删除）"
          >
            <span className="archive-nav-left">
              <Archive size={15} />
              <span>归档管理</span>
            </span>
            <span className="archive-count-pill">
              {archiveData.archives.length + archiveData.retained_workspaces.length}
            </span>
          </button>
        </div>
      </aside>

      {/* Main Chat Area / Archive Management Page */}
      <main className="main-stage">
        {viewMode === 'archives' ? (
          <section className="archive-page">
            <header className="room-header">
              <div className="room-header-top">
                <div className="room-title-block">
                  <h2>
                    <Archive size={18} />
                    <span>归档管理</span>
                    <span className="badge TASK">安全删除后悔药</span>
                  </h2>
                  <div className="room-subtitle">
                    归档目录：<code>{archiveData.archive_root || defaultArchiveRoot}</code>（删房时默认保留原目录；勾选归档后移入此处，彻底删除须二次确认）
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <button
                    type="button"
                    className="btn btn-sm icon-btn"
                    style={ICON_BTN_STYLE}
                    disabled={archiveLoading}
                    onClick={refreshArchives}
                    aria-label={archiveLoading ? '刷新归档列表中' : '刷新归档列表'}
                    title={archiveLoading ? '刷新中…' : '刷新归档列表'}
                  >
                    <RefreshCw size={14} />
                  </button>
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => setViewMode('chat')}
                  >
                    <ArrowLeft size={13} /> 返回聊天
                  </button>
                </div>
              </div>
            </header>

            <div className="archive-body">
              {archiveError && (
                <div className="error-banner" style={{ margin: 0 }}>
                  {archiveError}
                </div>
              )}

              <div className="archive-section">
                <div className="archive-section-head">
                  <h3>
                    <Archive size={15} /> 已归档工作区（{archiveData.archives.length}）
                  </h3>
                  <span>删除房间时移入，永久删除须弹窗勾选二次确认</span>
                </div>

                {archiveData.archives.length > 0 ? (
                  <div className="archive-grid">
                    {archiveData.archives.map((item) => (
                      <div key={item.archive_id} className="archive-card">
                        <div className="archive-card-top">
                          <div>
                            <div className="archive-card-title">{item.title || item.room_id}</div>
                            <div className="archive-card-id">
                              {item.room_id} · 归档 ID：<code>{item.archive_id}</code>
                            </div>
                          </div>
                          <span className="badge CHAT">{formatBytes(item.total_bytes)}</span>
                        </div>
                        <div className="archive-meta-row">
                          <span>文件数：{item.file_count}</span>
                          <span>归档时间：{String(item.archived_at || '').replace('T', ' ').slice(0, 19)}</span>
                        </div>
                        <div className="archive-path-line">{item.archive_path}</div>
                        {Array.isArray(item.files_preview) && item.files_preview.length > 0 && (
                          <div className="archive-file-chips">
                            {item.files_preview.slice(0, 8).map((rel) => (
                              <span key={rel} className="archive-file-chip" title={rel}>
                                {rel}
                              </span>
                            ))}
                            {item.file_count > 8 && (
                              <span className="archive-file-chip">+{item.file_count - 8} 个文件</span>
                            )}
                          </div>
                        )}
                        <div className="archive-card-actions">
                          <button
                            className="btn btn-danger btn-sm"
                            disabled={role !== 'owner' && mode === 'live'}
                            onClick={() => openConfirmDeleteArchive(item)}
                            title={role !== 'owner' && mode === 'live' ? '仅主人可彻底删除归档' : '打开二次确认弹窗永久删除'}
                          >
                            <Trash2 size={13} /> 彻底删除
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="archive-empty">
                    暂无已归档工作区。<br />
                    以后删除房间时若勾选「将工作区移入归档箱」，文件会安全转移到这里统一管理，不会再直接永久删除。
                  </div>
                )}
              </div>

              <div className="archive-section">
                <div className="archive-section-head">
                  <h3>
                    <FolderOpen size={15} /> 已删房间 · 仍保留在 rooms\ 的工作区（{archiveData.retained_workspaces.length}）
                  </h3>
                  <span>默认删房时保留的原目录，可先移入归档箱再按需二次确认清理</span>
                </div>

                {archiveData.retained_workspaces.length > 0 ? (
                  <div className="archive-grid">
                    {archiveData.retained_workspaces.map((item) => (
                      <div key={item.room_id} className="archive-card retained">
                        <div className="archive-card-top">
                          <div>
                            <div className="archive-card-title">{item.title || item.room_id}</div>
                            <div className="archive-card-id">房间 ID：<code>{item.room_id}</code></div>
                          </div>
                          <span className="badge PAUSED_BY_OWNER">{formatBytes(item.total_bytes)}</span>
                        </div>
                        <div className="archive-meta-row">
                          <span>文件数：{item.file_count}</span>
                          <span>修改时间：{String(item.modified_at || '').replace('T', ' ').slice(0, 19)}</span>
                        </div>
                        <div className="archive-path-line">{item.path}</div>
                        {Array.isArray(item.files_preview) && item.files_preview.length > 0 && (
                          <div className="archive-file-chips">
                            {item.files_preview.slice(0, 8).map((rel) => (
                              <span key={rel} className="archive-file-chip" title={rel}>
                                {rel}
                              </span>
                            ))}
                          </div>
                        )}
                        <div className="archive-card-actions">
                          <button
                            className="btn btn-warn btn-sm"
                            disabled={(role !== 'owner' && mode === 'live') || archiveBusyId === item.room_id}
                            onClick={() => handleArchiveRetained(item.room_id)}
                          >
                            <Archive size={13} /> {archiveBusyId === item.room_id ? '归档中…' : '移入归档箱'}
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="archive-empty">
                    当前 <code>rooms\</code> 下没有已删房间的遗留工作区。
                  </div>
                )}
              </div>
            </div>
          </section>
        ) : activeRoom ? (
          <>
            <header className="room-header minimal">
              <div className="header-minimal-bar">
                <div className="header-minimal-left">
                  {editingTitle ? (
                    <input
                      ref={titleInputRef}
                      type="text"
                      className="header-room-title-input"
                      value={titleDraft}
                      maxLength={200}
                      disabled={titleSaving}
                      aria-label="编辑房间名"
                      onChange={(e) => setTitleDraft(e.target.value)}
                      onCompositionStart={() => {
                        titleComposingRef.current = true;
                      }}
                      onCompositionEnd={() => {
                        titleComposingRef.current = false;
                      }}
                      onKeyDown={(e) => {
                        if (e.nativeEvent?.isComposing || e.keyCode === 229 || titleComposingRef.current) {
                          return;
                        }
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          e.currentTarget.blur();
                        } else if (e.key === 'Escape') {
                          e.preventDefault();
                          e.stopPropagation();
                          cancelEditRoomTitle();
                        }
                      }}
                      onBlur={commitRoomTitle}
                    />
                  ) : (
                    <h2 className="header-room-title" title={canRenameRoom ? `${activeRoom.title}（点击修改房间名）` : activeRoom.title}>
                      {canRenameRoom ? (
                        <button
                          type="button"
                          className="header-room-title-btn"
                          onClick={startEditRoomTitle}
                          aria-label={`房间名：${activeRoom.title}，点击修改`}
                        >
                          {activeRoom.title}
                        </button>
                      ) : (
                        activeRoom.title
                      )}
                    </h2>
                  )}
                </div>

                <div className="header-minimal-center">
                  <DynamicIsland
                    island={dynamicIslandState}
                    RoleAvatar={RoleAvatar}
                    roleMeta={ROLE_META}
                    onAction={handleDynamicIslandAction}
                    roomKey={`${mode}:${activeRoom.id}`}
                  />
                </div>

                <div className="header-minimal-right">
                  <button
                    type="button"
                    className="btn-estop-circle"
                    disabled={activeRoom.status === 'COMPLETED'}
                    onClick={() => handleControl('stop')}
                    aria-label="急停并汇报"
                    title="急停并汇报：立刻中止任务、强杀在途子进程并生成汇报"
                  >
                    <Square size={11} fill="currentColor" strokeWidth={0} />
                  </button>
                  <div
                    className="header-turn-meter"
                    title={
                      isChatRoom
                        ? `自由聊天室：已聊 ${activeRoom.turn_count} 条，每波最多 ${activeRoom.burst_limit || 2} 句`
                        : `仅计 AI 正式回合（不含主人发言）｜Turn ${activeRoom.turn_count}/${activeRoom.max_turns}${
                            (activeRoom.current_stage || 1) > 1
                              ? ` · S${activeRoom.current_stage} (${activeRoom.stage_turn_count ?? 0})`
                              : ''
                          }`
                    }
                  >
                    <span className="header-turn-text">
                      {isChatRoom ? (
                        <>
                          {activeRoom.turn_count}
                          <span className="header-turn-slash">/∞</span>
                        </>
                      ) : (
                        <>
                          {activeRoom.turn_count}
                          <span className="header-turn-slash">/{activeRoom.max_turns}</span>
                          {activeRoom.status !== 'COMPLETED' && (
                            <button
                              type="button"
                              className="header-extend-plus"
                              onClick={() => handleControl('extend')}
                              aria-label="追加 2 轮"
                              title="追加 2 个有效回合上限"
                            >
                              +
                            </button>
                          )}
                          {(activeRoom.current_stage || 1) > 1 && (
                            <span className="header-stage-chip">S{activeRoom.current_stage}</span>
                          )}
                        </>
                      )}
                    </span>
                    <div className={`header-progress-track${isChatRoom ? ' chat' : ''}`}>
                      <div className="header-progress-fill" style={{ width: `${turnPct}%` }} />
                    </div>
                  </div>
                  <span
                    className={`header-ws-indicator ${
                      mode === 'demo' ? 'demo' : wsConnected ? 'live' : 'off'
                    }`}
                    role="status"
                    aria-label={
                      mode === 'demo'
                        ? '演示模式（未连接后端）'
                        : wsConnected
                        ? '后端 WebSocket 已连接'
                        : '后端 WebSocket 未连接'
                    }
                    title={
                      mode === 'demo'
                        ? '演示模式（未连接后端）'
                        : wsConnected
                        ? '后端 WebSocket 已连接'
                        : '后端 WebSocket 未连接'
                    }
                  >
                    {wsConnected ? <Wifi size={14} strokeWidth={2.2} /> : <WifiOff size={14} strokeWidth={2.1} />}
                  </span>
                </div>
              </div>

              <div className="header-drawer-toggle-row">
                <button
                  type="button"
                  className={`header-drawer-chevron${showHeaderDrawer ? ' open' : ''}`}
                  aria-expanded={showHeaderDrawer}
                  aria-label={showHeaderDrawer ? '收起房间控制与详情' : '展开房间控制与详情'}
                  title={showHeaderDrawer ? '收起房间控制与详情' : '展开房间控制与详情'}
                  onClick={() => setShowHeaderDrawer((v) => !v)}
                >
                  <ChevronDown size={14} />
                </button>
              </div>

              {showHeaderDrawer && (
                <div className="header-controls-drawer">
                  <div className="header-drawer-meta">
                    <span className={`badge ${isChatRoom ? 'CHAT' : 'TASK'}`}>
                      {isChatRoom ? '💬 自由聊天室' : '🎯 协作任务'}
                    </span>
                    {!isChatRoom && (
                      <span className={`badge ${collabMode === 'async_window' ? 'ASYNC' : 'SYNC'}`}>
                        {collabMode === 'async_window'
                          ? `⚡ ASYNC 并行 · ${collabState.window_id || 'W-1'}${collabState.barrier_id ? ` · ${collabState.barrier_id}` : ''}`
                          : collabState.awaiting_closer && collabState.closer
                          ? `🏁 Barrier 验收 · ${ROLE_META[collabState.closer]?.label || collabState.closer}`
                          : autoParallelEnabled
                          ? '⚡ 串并循环 · SYNC对齐'
                          : '🔁 SYNC 串行'}
                      </span>
                    )}
                    {!isChatRoom && (
                      <span
                        className={`header-goal-inline${goalExpanded ? ' expanded' : ''}`}
                        title={activeRoom.stop_criteria || '未设置'}
                        onClick={() => setGoalExpanded((v) => !v)}
                      >
                        <Target size={12} className="room-goal-icon" />
                        <span className="room-goal-tag">终止条件</span>
                        <span className={`room-goal-text${goalExpanded ? ' expanded' : ''}`}>
                          {activeRoom.stop_criteria || '未设置'}
                        </span>
                      </span>
                    )}
                    <span className="room-goal-meta-pill">
                      {isChatRoom ? `每波 ${activeRoom.burst_limit || 2} 句` : activeRoom.task_mode}
                    </span>
                    <span className="room-goal-meta-pill">{activeRoom.turn_timeout_sec}s</span>
                    <span className="status-seq-pill">#{activeRoom.expected_seq}</span>
                    <span className="status-adapters-hint">
                      🐱 {activeRoom.adapter_xiaoqi} · 🐋 {activeRoom.adapter_xiaoyu}
                    </span>
                  </div>

                  <div className="controls-bar">
                    <button
                      className="btn btn-success btn-sm"
                      disabled={activeRoom.status === 'RUNNING' || activeRoom.status === 'COMPLETED'}
                      onClick={() => handleControl('start')}
                    >
                      <Play size={13} /> 启动/恢复
                    </button>
                    <button
                      className="btn btn-warn btn-sm"
                      disabled={activeRoom.status !== 'RUNNING'}
                      onClick={() => handleControl('pause')}
                    >
                      <Pause size={13} /> 暂停
                    </button>
                    {!isChatRoom && (role === 'owner' || mode === 'demo') && (
                      <button
                        className={`btn btn-sm ${autoParallelEnabled ? 'btn-auto-parallel-on' : ''}`}
                        disabled={autoParallelBusy}
                        onClick={handleToggleAutoParallel}
                        title={
                          autoParallelEnabled
                            ? '串并自动循环已开启：双方在 SYNC 对齐并完成 ready_to_parallel -> approve_parallel 双签后由系统自动开启并行窗口（点击关闭）'
                            : '开启串并自动循环策略（不立即并发，先由双方在 SYNC 串行对齐并双签后再自动开启并行）'
                        }
                      >
                        ⚡ 自动并行：{autoParallelEnabled ? '开' : '关'}
                      </button>
                    )}
                    {!isChatRoom &&
                      (role === 'owner' || mode === 'demo') &&
                      collabMode === 'async_window' && (
                        <button
                          className="btn btn-warn btn-sm"
                          disabled={collabBusy}
                          onClick={() => handleToggleCollabMode('sync')}
                          title="紧急中止当前并行窗口并强制切回串行 SYNC 模式"
                        >
                          🔁 强切串行
                        </button>
                      )}
                    {!isChatRoom && (
                      <button
                        className="btn btn-sm"
                        disabled={gateBusy}
                        onClick={handleCheckProtocolGate}
                        title="只读检查工作区 v0.2 协议、ref_hashes SHA-256 与 STALE 门禁"
                      >
                        🛡️ 门禁体检
                      </button>
                    )}
                    {!isChatRoom && activeRoom.status === 'COMPLETED' && (role === 'owner' || mode === 'demo') && (
                      <button
                        className="btn btn-primary btn-sm"
                        onClick={() => {
                          setNewStageForm({
                            add_turns: 6,
                            stop_criteria: activeRoom.stop_criteria || '',
                            starter: activeRoom.starter || 'xiaoyu',
                            auto_resume: true,
                          });
                          setShowNewStageModal(true);
                        }}
                        title="保留原阶段双签记录不可变，显式开启新阶段续用本房"
                      >
                        ✨ 开启新阶段
                      </button>
                    )}
                    {hasReportData && (
                      <button
                        className="btn btn-sm"
                        onClick={() => setShowReportModal(true)}
                        title={isCompletedReport ? '查看任务结案与阶段双签汇报' : '查看最近一次暂停/历史汇报'}
                      >
                        <FileText size={13} /> {isCompletedReport ? '结案汇报' : '历史汇报'}
                      </button>
                    )}
                  </div>
                </div>
              )}
            </header>

            <div className="chat-viewport">
              <section
                className="chat-scroll"
                ref={chatScrollRef}
                onScroll={handleChatScroll}
              >
                {mode === 'live' && messageMeta.hasMore && (
                  <div className="history-loader-bar">
                    <button
                      type="button"
                      className={`history-loader-btn${olderError ? ' error' : ''}`}
                      onClick={handleLoadOlderMessages}
                      disabled={loadingOlder}
                    >
                      {loadingOlder
                        ? '正在加载更早消息...'
                        : olderError
                        ? `加载失败（${olderError}）· 点击重试`
                        : `加载更早消息（当前最早 #${messageMeta.oldestSeq ?? messages[0]?.seq ?? '?'} · 每次 ${MESSAGE_WINDOW_SIZE} 条）`}
                    </button>
                  </div>
                )}
                {mode === 'live' && snapshotReady && !messageMeta.hasMore && visibleMessages.length > 0 && (
                  <div className="history-start-hint">
                    已显示最早消息（当前已加载 {visibleMessages.length} 条）
                  </div>
                )}
                {visibleMessages.map((m) => {
                  const meta = ROLE_META[m.sender] || ROLE_META.system;
                  const msgKey = String(m.msg_id || m.seq);
                  const isRaw = rawMsgKeys.has(msgKey);
                  const isCopied = copiedMsgKey === msgKey;
                  return (
                    <div key={msgKey} className={`msg-row ${m.sender}`}>
                      <RoleAvatar role={m.sender} size="lg" />
                      <div className="bubble">
                        <div className="bubble-meta">
                          <span className="sender-name">{meta.label}</span>
                          <span className={`kind-tag ${m.kind}`}>{m.kind}</span>
                          <span>#{m.seq}</span>
                          {m.turn_no > 0 && <span>Turn {m.turn_no}</span>}
                          {m.reply_to && <span>↩ {m.reply_to.slice(0, 10)}</span>}
                          {m.mentions?.length > 0 && (
                            <span>@{m.mentions.map((x) => ROLE_META[x]?.label || x).join(' @')}</span>
                          )}
                          <div className="bubble-actions">
                            <button
                              type="button"
                              className={`bubble-action-btn${isRaw ? ' active' : ''}`}
                              onClick={() => handleToggleRawMsg(msgKey)}
                              title={isRaw ? '切换为渲染视图' : '查看 Markdown 源码'}
                              aria-label={isRaw ? '切换为渲染视图' : '查看 Markdown 源码'}
                            >
                              {isRaw ? <Eye size={11} /> : <Code2 size={11} />}
                              <span>{isRaw ? '渲染' : '源码'}</span>
                            </button>
                            <button
                              type="button"
                              className="bubble-action-btn"
                              onClick={() => handleCopyMessage(msgKey, m.content)}
                              title="复制原文 Markdown"
                              aria-label="复制原文 Markdown"
                            >
                              {isCopied ? <Check size={11} /> : <Copy size={11} />}
                              <span>{isCopied ? '已复制' : '复制'}</span>
                            </button>
                          </div>
                        </div>
                        <MarkdownBubble
                          content={m.content}
                          showRaw={isRaw}
                          onOpenFile={handleOpenFileTarget}
                          onNotify={showToast}
                          mode={mode}
                          roomId={activeRoom?.id}
                          token={currentToken}
                        />
                        {m.refs && m.refs.length > 0 && (
                          <div className="refs-row">
                            {m.refs.map((refPath, idx) => {
                              const target = parseFileTarget(refPath);
                              const copyVal = formatCopyPath(target);
                              return (
                                <span key={idx} className="ref-chip-wrap">
                                  <button
                                    type="button"
                                    className="ref-chip"
                                    onClick={() => handleOpenFileTarget(target)}
                                    title={`点击预览：${copyVal}`}
                                  >
                                    📎 {refPath}
                                  </button>
                                  <button
                                    type="button"
                                    className="md-chip-copy-btn"
                                    onClick={async (e) => {
                                      e.stopPropagation();
                                      const ok = await copyText(copyVal);
                                      showToast(ok ? `已复制路径：${copyVal}` : '复制失败，请手动选中');
                                    }}
                                    title={`复制路径：${copyVal}`}
                                    aria-label={`复制路径 ${copyVal}`}
                                  >
                                    <Copy size={11} />
                                  </button>
                                </span>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
                <div ref={chatEndRef} />
              </section>
              {pendingNewCount > 0 && (
                <button
                  type="button"
                  className="new-msg-pill"
                  onClick={handleJumpToBottom}
                >
                  <ArrowDown size={13} />
                  <span>有 {pendingNewCount} 条新消息 · 回到底部</span>
                </button>
              )}
            </div>

            {/* Composer */}
            <footer className="composer">
              <div className="composer-tools">
                {/* "+" Attachment Drawer (Native Windows Explorer File / Folder Picker) */}
                <div className="attach-drawer-wrap" ref={attachDrawerRef}>
                  <button
                    type="button"
                    className={`attach-plus-btn ${showAttachDrawer ? 'open' : ''}`}
                    disabled={!canUseNativePicker || Boolean(pickingMode)}
                    aria-label="添加文件或文件夹引用"
                    aria-haspopup="menu"
                    aria-expanded={showAttachDrawer}
                    title={
                      pickingMode
                        ? '正在打开资源管理器，请完成选择…'
                        : !canUseNativePicker
                        ? mode === 'demo'
                          ? '演示模式不支持打开本机资源管理器'
                          : '请先在 ⚙️ 设置 → Token 登录 中配置 owner Token'
                        : '添加引用（引用文件 / 引用文件夹）'
                    }
                    onClick={() => {
                      setShowKindDrawer(false);
                      setShowPermDrawer(false);
                      setShowModelDrawer(false);
                      setShowAttachDrawer((v) => !v);
                    }}
                  >
                    <Plus size={16} />
                  </button>

                  {showAttachDrawer && (
                    <div className="attach-drawer-panel" role="menu" aria-label="添加引用">
                      <div className="attach-drawer-section-label">添加</div>
                      <button
                        type="button"
                        role="menuitem"
                        className="attach-menu-item"
                        disabled={Boolean(pickingMode)}
                        onClick={() => handlePickLocalPaths('files')}
                      >
                        <span className="attach-menu-left">
                          <FilePlus2 size={16} />
                          <span>引用文件</span>
                          <span className="attach-menu-en">file</span>
                        </span>
                        <span className="attach-menu-desc">资源管理器多选</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="attach-menu-item"
                        disabled={Boolean(pickingMode)}
                        onClick={() => handlePickLocalPaths('folder')}
                      >
                        <span className="attach-menu-left">
                          <FolderPlus size={16} />
                          <span>引用文件夹</span>
                          <span className="attach-menu-en">folder</span>
                        </span>
                        <span className="attach-menu-desc">资源管理器单选</span>
                      </button>
                    </div>
                  )}
                </div>

                {/* Four-Point Star Dynamic Room Agent Model & Reasoning Effort Drawer (right of "+") */}
                <div className="model-drawer-wrap" ref={modelDrawerRef}>
                  <button
                    type="button"
                    className={`model-star-btn ${showModelDrawer ? 'open' : ''}`}
                    aria-label="模型与思考强度"
                    aria-haspopup="dialog"
                    aria-expanded={showModelDrawer}
                    title="模型与思考强度（按当前房间 Agent 动态显示）"
                    onClick={() => {
                      setShowAttachDrawer(false);
                      setShowKindDrawer(false);
                      setShowPermDrawer(false);
                      setShowModelDrawer((v) => {
                        const next = !v;
                        if (next && mode === 'live' && activeRoom?.id) {
                          refreshAgentModels(activeRoom.id);
                        }
                        return next;
                      });
                    }}
                  >
                    <FourPointStarIcon size={15} />
                  </button>

                  {showModelDrawer && (
                    <AgentModelDrawer
                      agents={agentModelsData.agents}
                      loading={agentModelsLoading}
                      error={agentModelsError}
                      busyAgentId={agentModelBusyId}
                      canEdit={role === 'owner' || mode === 'demo'}
                      inFlightAgents={[
                        ...(Array.isArray(activeRoom?.active_speakers) ? activeRoom.active_speakers : []),
                        ...(Array.isArray(activeRoom?.collab_state?.active_speakers)
                          ? activeRoom.collab_state.active_speakers
                          : []),
                        ...(activeRoom?.active_speaker ? [activeRoom.active_speaker] : []),
                        ...(dispatchInfo?.agent ? [dispatchInfo.agent] : []),
                      ].filter(Boolean)}
                      RoleAvatar={RoleAvatar}
                      onRefresh={() => refreshAgentModels(activeRoom?.id)}
                      onSelect={handleUpdateAgentModel}
                      onClose={() => setShowModelDrawer(false)}
                    />
                  )}
                </div>

                {/* Compact Instruction Type Icon Trigger */}
                <div className="kind-drawer-wrap" ref={kindDrawerRef}>
                  <button
                    type="button"
                    className={`kind-icon-btn ${showKindDrawer ? 'open' : ''}`}
                    aria-label={`指令类型：${draftKind}`}
                    aria-haspopup="menu"
                    aria-expanded={showKindDrawer}
                    title={`指令类型：${MESSAGE_KINDS.find((k) => k.value === draftKind)?.label || draftKind}（点击切换）`}
                    onClick={() => {
                      setShowAttachDrawer(false);
                      setShowPermDrawer(false);
                      setShowModelDrawer(false);
                      setShowKindDrawer((v) => !v);
                    }}
                  >
                    <Tag size={14} />
                    {draftKind !== (activeRoom?.room_type === 'chat' ? 'chat' : 'owner_cmd') && (
                      <span className="kind-active-dot" aria-hidden="true" />
                    )}
                  </button>

                  {showKindDrawer && (
                    <div className="kind-drawer-panel" role="menu" aria-label="选择指令类型">
                      <div className="attach-drawer-section-label">指令类型</div>
                      {MESSAGE_KINDS.map((k) => (
                        <button
                          key={k.value}
                          type="button"
                          role="menuitemradio"
                          aria-checked={draftKind === k.value}
                          className={`kind-menu-item ${draftKind === k.value ? 'active' : ''}`}
                          onClick={() => {
                            const isDualSign =
                              k.value === 'approved_done' || k.value === 'approve_parallel';
                            if (
                              !isDualSign &&
                              (draftReplyTo === latestReadyMsg?.msg_id ||
                                draftReplyTo === latestParallelReadyMsg?.msg_id)
                            ) {
                              setDraftReplyTo('');
                            }
                            setDraftKind(k.value);
                            setShowKindDrawer(false);
                          }}
                        >
                          <span>{k.label}</span>
                          {draftKind === k.value && <Check size={13} />}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <button
                  type="button"
                  className={`btn btn-sm ${draftMentions.includes('xiaoqi') ? 'btn-primary' : ''}`}
                  onClick={() => toggleMention('xiaoqi')}
                >
                  @小七
                </button>
                <button
                  type="button"
                  className={`btn btn-sm ${draftMentions.includes('xiaoyu') ? 'btn-primary' : ''}`}
                  onClick={() => toggleMention('xiaoyu')}
                >
                  @小雨
                </button>

                {(draftKind === 'approved_done' ||
                  draftKind === 'approve_parallel' ||
                  Boolean(draftReplyTo.trim())) && (
                  <input
                    className="input"
                    style={{ width: 190 }}
                    placeholder="reply_to msg_id (双签必填)"
                    value={draftReplyTo}
                    onChange={(e) => setDraftReplyTo(e.target.value)}
                  />
                )}

                {/* Permission Tier Drawer (pinned far right above composer) */}
                <div className="perm-drawer-wrap" ref={permDrawerRef}>
                  <button
                    type="button"
                    className={`perm-drawer-trigger ${effectivePermissionMode}`}
                    onClick={() => {
                      setShowAttachDrawer(false);
                      setShowKindDrawer(false);
                      setShowModelDrawer(false);
                      setShowPermDrawer((v) => !v);
                    }}
                    title="点击展开权限档位抽屉（严格只读 / 仅工作区读写 / 完全读写）"
                  >
                    {effectivePermissionMode === 'full_rw' ? (
                      <ShieldAlert size={13} />
                    ) : effectivePermissionMode === 'workspace_rw' ? (
                      <Unlock size={13} />
                    ) : (
                      <Lock size={13} />
                    )}
                    <span>
                      {effectivePermissionMode === 'full_rw'
                        ? '完全读写'
                        : effectivePermissionMode === 'workspace_rw'
                        ? '工作区读写'
                        : '严格只读'}
                    </span>
                    {showPermDrawer ? <ChevronDown size={12} /> : <ChevronUp size={12} />}
                  </button>

                  {showPermDrawer && (
                    <div className="perm-drawer-panel" role="dialog" aria-label="权限档位切换">
                      <div className="perm-drawer-head">
                        <span>🛡️ 权限档位切换（下回合生效）</span>
                        <button
                          type="button"
                          className="btn btn-sm"
                          style={{ padding: '2px 5px' }}
                          onClick={() => setShowPermDrawer(false)}
                          aria-label="关闭权限档位抽屉"
                          title="关闭权限档位抽屉"
                        >
                          <X size={11} />
                        </button>
                      </div>
                      <div className="perm-drawer-info">
                        {effectivePermissionMode === 'full_rw' ? (
                          <span>
                            🐋 小雨：<code>danger-full-access</code>（无 OS 黑名单拦截）｜🐱 小七：提示词软约束
                          </span>
                        ) : effectivePermissionMode === 'workspace_rw' || hasActiveWriteGrant ? (
                          <span>
                            工作区 <code>{approvalInfo?.workspace_dir || effectiveWriteScope[0] || `rooms\\${activeRoom.id}\\workspace`}</code>
                            {remainingGrantMins !== null ? `（剩约 ${remainingGrantMins} 分钟）` : ''}
                            <br />
                            🐋 小雨：进程沙盒(含 OS temp 例外)｜🐱 小七：提示词软约束
                          </span>
                        ) : (
                          <span>
                            🐋 小雨：进程只读｜🐱 小七：提示词软约束（禁止写盘）
                          </span>
                        )}
                      </div>
                      {(role === 'owner' || mode === 'demo') ? (
                        <div className="perm-drawer-options">
                          <button
                            type="button"
                            className={`perm-option-btn ${effectivePermissionMode === 'read_only' ? 'active' : ''}`}
                            disabled={approvalBusy || effectivePermissionMode === 'read_only'}
                            onClick={async () => {
                              await handleRevokeWorkspaceWrite();
                              setShowPermDrawer(false);
                            }}
                          >
                            <Lock size={13} />
                            <div>
                              <strong>降回严格只读 (read_only)</strong>
                              <span>禁止修改文件，纯讨论/只读审查</span>
                            </div>
                            {effectivePermissionMode === 'read_only' && <span className="perm-current-tag">当前</span>}
                          </button>
                          <button
                            type="button"
                            className={`perm-option-btn workspace ${effectivePermissionMode === 'workspace_rw' ? 'active' : ''}`}
                            disabled={approvalBusy || effectivePermissionMode === 'workspace_rw'}
                            onClick={async () => {
                              await handleGrantWorkspaceWrite();
                              setShowPermDrawer(false);
                            }}
                          >
                            <Unlock size={13} />
                            <div>
                              <strong>切到工作区读写 (workspace_rw)</strong>
                              <span>限定写入本房 workspace 目录</span>
                            </div>
                            {effectivePermissionMode === 'workspace_rw' && <span className="perm-current-tag">当前</span>}
                          </button>
                          <button
                            type="button"
                            className={`perm-option-btn danger ${effectivePermissionMode === 'full_rw' ? 'active' : ''}`}
                            disabled={approvalBusy || effectivePermissionMode === 'full_rw'}
                            onClick={() => {
                              setShowPermDrawer(false);
                              handleChangePermissionMode('full_rw', false);
                            }}
                          >
                            <ShieldAlert size={13} />
                            <div>
                              <strong>提权完全读写 (full_rw)</strong>
                              <span>高风险，需二次确认弹窗授权</span>
                            </div>
                            {effectivePermissionMode === 'full_rw' && <span className="perm-current-tag">当前</span>}
                          </button>
                        </div>
                      ) : (
                        <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                          仅主人角色可调整房间权限档位。
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {draftRefItems.length > 0 && (
                <div className="draft-refs-row" aria-label="已选文件或文件夹引用">
                  {draftRefItems.map((item) => {
                    const parts = item.path.split(/[\\/]/).filter(Boolean);
                    const baseName = parts[parts.length - 1] || item.path;
                    return (
                      <span
                        key={item.path}
                        className={`draft-ref-chip ${item.kind}`}
                        title={
                          item.kind === 'folder'
                            ? `${item.path}（点击复制路径）`
                            : `${item.path}（点击只读预览）`
                        }
                      >
                        <button
                          type="button"
                          className="draft-ref-chip-btn"
                          onClick={() => handleClickDraftRefItem(item)}
                        >
                          {item.kind === 'folder' ? <FolderOpen size={12} /> : <FileText size={12} />}
                          <span>{baseName}</span>
                        </button>
                        <button
                          type="button"
                          className="draft-ref-remove-btn"
                          aria-label={`移除引用 ${baseName}`}
                          onClick={() => removeDraftRefItem(item.path)}
                        >
                          <X size={11} />
                        </button>
                      </span>
                    );
                  })}
                </div>
              )}

              <div className="composer-row">
                <textarea
                  ref={composerInputRef}
                  className="textarea"
                  placeholder={
                    role === 'owner' && isPausedRoom
                      ? '房间已暂停：输入补充指示（点「发送仅保存」或一键「发送并恢复」）…'
                      : '输入消息内容…（Ctrl + Enter 快速发送）'
                  }
                  value={draftText}
                  onChange={(e) => setDraftText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.ctrlKey && e.key === 'Enter') {
                      e.preventDefault();
                      handleSendMessage({ resume: false });
                    }
                  }}
                />
                <button
                  className="btn btn-primary"
                  style={{ height: 54, padding: '0 16px' }}
                  disabled={!draftText.trim() || sending || (mode === 'live' && !canOwnerPostNow)}
                  title={mode === 'live' && !canOwnerPostNow ? '仅 RUNNING 状态允许非主人角色发言' : ''}
                  onClick={() => handleSendMessage({ resume: false })}
                >
                  <Send size={15} /> {role === 'owner' && isPausedRoom ? '发送(仅保存)' : '发送'}
                </button>
                {canSendAndResume && (
                  <button
                    className="btn btn-success"
                    style={{ height: 54, padding: '0 16px' }}
                    disabled={!draftText.trim() || sending}
                    title="原子保存主人消息并立即恢复房间（默认由提问方优先响应）"
                    onClick={() => handleSendMessage({ resume: true })}
                  >
                    <Play size={15} /> 发送并恢复
                  </button>
                )}
              </div>
            </footer>
          </>
        ) : (
          <div style={{ margin: 'auto', textAlign: 'center', color: 'var(--text-muted)', padding: 24 }}>
            <div style={{ fontSize: 44, marginBottom: 10 }}>🐱✨🐋</div>
            <h2 style={{ color: 'var(--text-main)', margin: '0 0 8px' }}>欢迎来到珊瑚交流群（Coral Chat Hub）</h2>
            <p style={{ maxWidth: 460, lineHeight: 1.7, margin: '0 auto 16px' }}>
              后端就绪后填入 `tokens.local.json` 中的本地 Token 即可实连；现在也可以直接切到演示模式预览完整的三人对话、回合进度条、双签结案与一键急停！
            </p>
            <div style={{ display: 'flex', gap: 10, justifyContent: 'center' }}>
              <button className="btn btn-primary" onClick={() => setMode('demo')}>
                进入本地演示模式
              </button>
              <button className="btn" onClick={() => openSettings('token')}>
                <Settings size={14} /> 打开设置
              </button>
            </div>
          </div>
        )}
      </main>

      {/* Settings Modal (3 Tabs: Token 登录 / 外观 / 存储位置) */}
      {showSettings && (
        <div className="modal-backdrop" onClick={() => setShowSettings(false)}>
          <div
            className="modal settings-modal"
            role="dialog"
            aria-modal="true"
            aria-label="设置"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="settings-modal-header">
              <h3 style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                <Settings size={17} /> 设置
              </h3>
              <button
                type="button"
                className="btn btn-sm icon-btn"
                style={ICON_BTN_STYLE}
                aria-label="关闭设置"
                onClick={() => setShowSettings(false)}
              >
                <X size={15} />
              </button>
            </div>

            <div className="settings-tabs" role="tablist" aria-label="设置分页">
              <button
                type="button"
                role="tab"
                aria-selected={settingsTab === 'token'}
                className={`settings-tab ${settingsTab === 'token' ? 'active' : ''}`}
                onClick={() => setSettingsTab('token')}
              >
                <KeyRound size={14} /> Token 登录
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={settingsTab === 'appearance'}
                className={`settings-tab ${settingsTab === 'appearance' ? 'active' : ''}`}
                onClick={() => setSettingsTab('appearance')}
              >
                <Palette size={14} /> 外观
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={settingsTab === 'storage'}
                className={`settings-tab ${settingsTab === 'storage' ? 'active' : ''}`}
                onClick={() => setSettingsTab('storage')}
              >
                <HardDrive size={14} /> 存储位置
              </button>
            </div>

            <div className="settings-tab-body">
              {settingsTab === 'token' && (
                <form
                  onSubmit={handleSaveSettings}
                  style={{ display: 'flex', flexDirection: 'column', gap: 12 }}
                >
                  <div className="ui-settings-panel" style={UI_SETTINGS_PANEL_STYLE}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                      <strong style={{ fontSize: 13 }}>当前使用身份切换</strong>
                      <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        即时生效 · 左下角同步展示
                      </span>
                    </div>
                    <div className="role-switcher" role="group" aria-label="切换发言身份">
                      {['owner', 'xiaoqi', 'xiaoyu'].map((r) => (
                        <button
                          key={r}
                          type="button"
                          className={`role-btn ${r} ${role === r ? 'active' : ''}`}
                          aria-pressed={role === r}
                          onClick={() => setRole(r)}
                        >
                          <RoleAvatar role={r} size="sm" />
                          <span>{ROLE_META[r].label}</span>
                        </button>
                      ))}
                    </div>
                  </div>

                  <p style={{ margin: 0, fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.55 }}>
                    令牌仅保存在当前浏览器 <code>sessionStorage</code>，来源为后端生成的{' '}
                    <code>{tokensFilePath}</code>。
                  </p>
                  <label className="field">
                    后端 URL（仅本地回环）
                    <input
                      className="input"
                      value={apiBase}
                      onChange={(e) => setApiBaseState(e.target.value)}
                    />
                  </label>
                  {['owner', 'xiaoqi', 'xiaoyu'].map((r) => (
                    <label key={r} className="field">
                      {ROLE_META[r].emoji} {ROLE_META[r].label} ({r}) Token
                      <input
                        className="input"
                        type="password"
                        placeholder={`粘贴 ${r} 的本地 Bearer Token`}
                        value={tokens[r] || ''}
                        onChange={(e) => setTokens((prev) => ({ ...prev, [r]: e.target.value }))}
                      />
                    </label>
                  ))}
                  <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
                    <button type="button" className="btn" onClick={() => setShowSettings(false)}>
                      取消
                    </button>
                    <button type="submit" className="btn btn-primary">
                      保存并重连
                    </button>
                  </div>
                </form>
              )}

              {settingsTab === 'appearance' && (
                <div className="ui-settings-panel" style={UI_SETTINGS_PANEL_STYLE}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                    <strong style={{ fontSize: 13 }}>外观 · iOS 27 Liquid Glass</strong>
                    <span style={{ fontSize: 11, color: 'var(--text-muted, rgba(148,163,196,.9))' }}>
                      本地实时生效 · 自动记忆
                    </span>
                  </div>
                  <div style={UI_SETTINGS_ROW_STYLE}>
                    <span style={{ fontSize: 12.5 }}>主题</span>
                    <div role="group" aria-label="主题切换" style={UI_SEG_GROUP_STYLE}>
                      <button
                        type="button"
                        className={`btn btn-sm ${theme === 'dark' ? 'btn-primary' : ''}`}
                        aria-pressed={theme === 'dark'}
                        onClick={() => applyTheme('dark')}
                      >
                        深海夜色
                      </button>
                      <button
                        type="button"
                        className={`btn btn-sm ${theme === 'light' ? 'btn-primary' : ''}`}
                        aria-pressed={theme === 'light'}
                        onClick={() => applyTheme('light')}
                      >
                        珍珠浅色
                      </button>
                    </div>
                  </div>
                  <div style={{ display: 'grid', gap: 6 }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                      <label htmlFor="hub-glass-slider" style={{ fontSize: 12.5 }}>
                        Liquid Glass 着色强度
                      </label>
                      <output
                        htmlFor="hub-glass-slider"
                        aria-hidden="true"
                        style={{
                          minWidth: 46,
                          padding: '2px 8px',
                          borderRadius: 999,
                          border: '1px solid var(--border, rgba(148,163,224,.2))',
                          fontSize: 12,
                          textAlign: 'center',
                          fontVariantNumeric: 'tabular-nums',
                        }}
                      >
                        {glassLevel}%
                      </output>
                    </div>
                    <input
                      id="hub-glass-slider"
                      className="glass-slider"
                      type="range"
                      min="0"
                      max="100"
                      step="1"
                      value={glassLevel}
                      disabled={transparency === 'reduced'}
                      aria-label="Liquid Glass 着色强度"
                      aria-describedby="hub-glass-slider-hint"
                      aria-valuetext={`${getGlassBandLabel(glassLevel)}，约 ${glassLevel}%`}
                      onChange={(e) => applyGlassLevel(e.target.value)}
                      style={{
                        width: '100%',
                        margin: '4px 0',
                        accentColor: 'var(--coral-accent, var(--xiaoyu, #38bdf8))',
                        cursor: transparency === 'reduced' ? 'not-allowed' : 'pointer',
                        opacity: transparency === 'reduced' ? 0.5 : 1,
                      }}
                    />
                    <div
                      aria-hidden="true"
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        gap: 8,
                        fontSize: 11,
                        color: 'var(--text-muted, rgba(148,163,196,.9))',
                      }}
                    >
                      <span>极致通透</span>
                      <span>默认</span>
                      <span>完全着色</span>
                    </div>
                    <p id="hub-glass-slider-hint" style={UI_FIELD_HINT_STYLE}>
                      {transparency === 'reduced'
                        ? `降透明模式下已强制实色回退；当前偏好：${getGlassBandLabel(glassLevel)}（${glassLevel}）`
                        : `向左更通透，向右更着色；当前：${getGlassBandLabel(glassLevel)}（${glassLevel}）`}
                    </p>
                  </div>
                  <div style={UI_SETTINGS_ROW_STYLE}>
                    <span style={{ fontSize: 12.5 }}>透明效果</span>
                    <div role="group" aria-label="透明效果切换" style={UI_SEG_GROUP_STYLE}>
                      <button
                        type="button"
                        className={`btn btn-sm ${transparency === 'full' ? 'btn-primary' : ''}`}
                        aria-pressed={transparency === 'full'}
                        onClick={() => applyTransparency('full')}
                      >
                        完整玻璃
                      </button>
                      <button
                        type="button"
                        className={`btn btn-sm ${transparency === 'reduced' ? 'btn-primary' : ''}`}
                        aria-pressed={transparency === 'reduced'}
                        onClick={() => applyTransparency('reduced')}
                      >
                        降透明回退
                      </button>
                    </div>
                  </div>
                </div>
              )}

              {settingsTab === 'storage' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  {mode === 'live' && (role !== 'owner' || !tokens.owner) ? (
                    <div className="storage-banner warn" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <span>
                        仅 <strong>主人（owner）</strong> 身份且已填写 owner Token 时，才能读取与修改存储路径配置。
                      </span>
                      <div>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => setSettingsTab('token')}
                        >
                          <KeyRound size={13} /> 前往 Token 登录
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="storage-banner">
                        仅写入配置文件，<strong>重启 <code>start_hub.ps1</code> 后生效</strong>；不会自动迁移或删除旧目录数据（<code>CORAL_HUB_DIR</code> 暂不开放 UI 修改）。
                        {storageInfo?.config_file && (
                          <div className="storage-meta-line" style={{ marginTop: 4 }}>
                            写入目标：<code>{storageInfo.config_file}</code>
                          </div>
                        )}
                      </div>

                      {mode === 'demo' && (
                        <div className="storage-banner warn">
                          演示模式仅展示只读示例，编辑与保存按钮已禁用。
                        </div>
                      )}

                      {storageInfo?.running_rooms > 0 && (
                        <div className="storage-banner warn">
                          当前有 <strong>{storageInfo.running_rooms}</strong> 个房间处于运行中（保存不会热切数据库或工作区，但提交前须二次确认）。
                        </div>
                      )}

                      {storageInfo?.restart_required && (
                        <div className="storage-banner warn">
                          检测到配置文件存在待重启生效的变更，请重启 <code>start_hub.ps1</code> 使新路径生效。
                        </div>
                      )}

                      {Array.isArray(storageInfo?.warnings) && storageInfo.warnings.length > 0 && (
                        <div className="storage-banner warn">
                          {storageInfo.warnings.map((w, i) => (
                            <div key={i}>• {w}</div>
                          ))}
                        </div>
                      )}

                      {storageError && <div className="storage-banner err">{storageError}</div>}
                      {storageNotice && <div className="storage-banner ok">{storageNotice}</div>}

                      {storageLoading && (
                        <div className="storage-meta-line" style={{ padding: '10px 2px' }}>
                          正在读取存储路径配置…
                        </div>
                      )}

                      {!storageLoading &&
                        (storageInfo?.items || []).map((item) => {
                          const meta = STORAGE_FIELD_META[item.field] || { label: item.field, desc: '' };
                          const isLocked = Boolean(item.locked_by_env);
                          const isReset = Boolean(storageResets[item.field]);
                          const isModified =
                            !isLocked &&
                            !isReset &&
                            String(storageDrafts[item.field] ?? '').trim() !== String(item.value || '').trim();
                          const sourceLabel =
                            item.source === 'env'
                              ? '环境变量锁定'
                              : item.source === 'config_file'
                              ? '配置文件'
                              : '默认推导';
                          return (
                            <div key={item.field} className="storage-item-card">
                              <div className="storage-item-head">
                                <span className="storage-item-title">
                                  <span>{meta.label}</span>
                                  <code>{item.env_key}</code>
                                </span>
                                <span className="storage-item-badges">
                                  <span
                                    className={`storage-badge ${
                                      item.source === 'env' ? 'env' : item.source === 'config_file' ? 'file' : ''
                                    }`}
                                    title={item.source_detail || ''}
                                  >
                                    {sourceLabel}
                                  </span>
                                  {item.pending_restart && (
                                    <span className="storage-badge pending">待重启生效</span>
                                  )}
                                  {isReset && <span className="storage-badge pending">将恢复默认</span>}
                                  {isModified && <span className="storage-badge file">已修改</span>}
                                  <span className={`storage-badge ${item.exists ? 'ok' : ''}`}>
                                    {item.exists ? '目录存在' : '待创建'}
                                  </span>
                                </span>
                              </div>
                              {meta.desc && <div className="storage-meta-line">{meta.desc}</div>}
                              <div className="storage-input-row">
                                <input
                                  type="text"
                                  className="input"
                                  disabled={mode === 'demo' || isLocked || storageSaving}
                                  value={isReset ? item.default_value : storageDrafts[item.field] ?? ''}
                                  placeholder={item.default_value}
                                  aria-label={`${meta.label} (${item.env_key})`}
                                  onChange={(e) => {
                                    const val = e.target.value;
                                    setStorageResets((prev) => {
                                      if (!prev[item.field]) return prev;
                                      const next = { ...prev };
                                      delete next[item.field];
                                      return next;
                                    });
                                    setStorageDrafts((prev) => ({ ...prev, [item.field]: val }));
                                    setStorageConfirmOpen(false);
                                    setStorageConfirmChecked(false);
                                  }}
                                />
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={
                                    mode === 'demo' ||
                                    isLocked ||
                                    storageSaving ||
                                    (!isReset && item.source === 'default' && !isModified)
                                  }
                                  title={
                                    isLocked
                                      ? '被系统外部环境变量锁定，无法在 UI 中重置'
                                      : '清除配置覆写，恢复相对默认推导'
                                  }
                                  onClick={() => {
                                    if (!isReset && item.source === 'default' && isModified) {
                                      setStorageDrafts((prev) => ({ ...prev, [item.field]: item.value }));
                                      return;
                                    }
                                    setStorageResets((prev) => ({ ...prev, [item.field]: !prev[item.field] }));
                                    setStorageConfirmOpen(false);
                                    setStorageConfirmChecked(false);
                                  }}
                                >
                                  <RotateCcw size={12} /> {isReset ? '撤销' : '恢复默认'}
                                </button>
                              </div>
                              <div className="storage-meta-line">
                                默认推导：<code>{item.default_value}</code>
                                {isLocked ? ' · 已被外部环境变量覆盖，修改配置文件不会生效' : ''}
                              </div>
                            </div>
                          );
                        })}

                      {storageDiff.emptyErrors.length > 0 && (
                        <div className="storage-banner err">
                          路径不能为空（若想回到默认推导，请点该项右侧「恢复默认」）：
                          {storageDiff.emptyErrors.join(', ')}
                        </div>
                      )}

                      {storageConfirmOpen && (
                        <div className="storage-confirm-box">
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700 }}>
                            <AlertTriangle size={15} /> 二次确认写入存储路径配置
                          </div>
                          <div>
                            {Object.keys(storageDiff.set).length > 0 && (
                              <div>
                                将更新：
                                {Object.entries(storageDiff.set).map(([k, v]) => (
                                  <div key={k}>
                                    • <code>{k}</code> → <code>{v}</code>
                                  </div>
                                ))}
                              </div>
                            )}
                            {storageDiff.reset.length > 0 && (
                              <div>
                                将恢复默认（从所有候选配置文件移除键）：
                                <code>{storageDiff.reset.join(', ')}</code>
                              </div>
                            )}
                          </div>
                          <div style={{ fontSize: 11.5 }}>
                            • 仅改配置，<strong>必须重启 <code>start_hub.ps1</code></strong> 后生效；<br />
                            • <strong>不会自动迁移或删除旧目录数据</strong>；
                            {(Object.prototype.hasOwnProperty.call(storageDiff.set, 'data_dir') ||
                              storageDiff.reset.includes('data_dir')) && (
                              <>
                                <br />• 变更了 <code>data_dir</code>：如需保留历史数据，请在重启前手动复制{' '}
                                <code>coral_hub.db*</code>、<code>tokens.local.json</code>、
                                <code>q1_bridge.local.json</code> 与 <code>context_cache/</code>。
                              </>
                            )}
                            {storageInfo?.running_rooms > 0 && (
                              <>
                                <br />• ⚠️ 当前仍有 <strong>{storageInfo.running_rooms}</strong> 个运行中房间，请待任务安全停顿后再重启后端。
                              </>
                            )}
                          </div>
                          <label style={{ display: 'flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                            <input
                              type="checkbox"
                              checked={storageConfirmChecked}
                              onChange={(e) => setStorageConfirmChecked(e.target.checked)}
                            />
                            <span>我已了解以上提示，确认写入配置文件</span>
                          </label>
                          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={storageSaving}
                              onClick={() => {
                                setStorageConfirmOpen(false);
                                setStorageConfirmChecked(false);
                              }}
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={!storageConfirmChecked || storageSaving}
                              onClick={handleStorageConfirmSave}
                            >
                              {storageSaving ? '写入中…' : '确认写入配置'}
                            </button>
                          </div>
                        </div>
                      )}

                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginTop: 2, flexWrap: 'wrap' }}>
                        <div style={{ display: 'inline-flex', gap: 6 }}>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={storageLoading || storageSaving}
                            onClick={loadStoragePaths}
                          >
                            <RefreshCw size={13} /> 刷新
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={!storageDiff.hasChanges || storageSaving}
                            onClick={() => {
                              hydrateStorageState(storageInfo);
                              setStorageNotice('');
                            }}
                          >
                            撤销草稿
                          </button>
                        </div>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          disabled={
                            mode === 'demo' ||
                            storageLoading ||
                            storageSaving ||
                            !storageDiff.hasChanges ||
                            storageDiff.emptyErrors.length > 0
                          }
                          onClick={() => {
                            setStorageConfirmChecked(false);
                            setStorageConfirmOpen(true);
                          }}
                        >
                          保存更改
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Create Room Modal */}
      {showCreateModal && (
        <div className="modal-backdrop" onClick={() => setShowCreateModal(false)}>
          <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={handleCreateRoom}>
            <h3>新建猫鲸协作房间 / 聊天室</h3>
            <div className="mode-tabs">
              <button
                type="button"
                className={`mode-tab ${newRoom.room_type === 'task' ? 'active' : ''}`}
                onClick={() =>
                  setNewRoom((p) => ({
                    ...p,
                    room_type: 'task',
                    permission_mode: p.task_mode === 'code' ? 'workspace_rw' : 'read_only',
                    confirm_full_rw: false,
                  }))
                }
              >
                🎯 协作任务房（限轮 + 双签）
              </button>
              <button
                type="button"
                className={`mode-tab ${newRoom.room_type === 'chat' ? 'active' : ''}`}
                onClick={() =>
                  setNewRoom((p) => ({
                    ...p,
                    room_type: 'chat',
                    permission_mode: 'read_only',
                    confirm_full_rw: false,
                  }))
                }
              >
                💬 自由聊天室（不限总轮数）
              </button>
            </div>
            <label className="field">
              {newRoom.room_type === 'chat' ? '聊天室主题' : '任务标题'}
              <input
                className="input"
                required
                placeholder={
                  newRoom.room_type === 'chat'
                    ? '例如：三人日常茶话会 / 随时答疑室'
                    : '例如：API 接口重构评审与单元测试对齐'
                }
                value={newRoom.title}
                onChange={(e) => setNewRoom((p) => ({ ...p, title: e.target.value }))}
              />
            </label>
            <label className="field">
              {newRoom.room_type === 'chat' ? '开场第一句话' : '开场任务指令（主人首条消息）'}
              <textarea
                className="textarea"
                required
                placeholder={
                  newRoom.room_type === 'chat'
                    ? '打个招呼或随便聊点什么…（输入 @小七 或 @小雨 可单独点名）'
                    : '描述目标、输入文件位置与期望交付…'
                }
                value={newRoom.initial_prompt}
                onChange={(e) => setNewRoom((p) => ({ ...p, initial_prompt: e.target.value }))}
              />
            </label>
            {newRoom.room_type === 'task' ? (
              <>
                <label className="field">
                  任务终止条件（stop_criteria）
                  <input
                    className="input"
                    value={newRoom.stop_criteria}
                    onChange={(e) => setNewRoom((p) => ({ ...p, stop_criteria: e.target.value }))}
                  />
                </label>
                <div className="field-row">
                  <label className="field">
                    连续发言回合上限 (max_turns)
                    <input
                      className="input"
                      type="number"
                      min={1}
                      max={50}
                      value={newRoom.max_turns}
                      onChange={(e) => setNewRoom((p) => ({ ...p, max_turns: e.target.value }))}
                    />
                  </label>
                  <label className="field">
                    任务模式（自动绑定超时与默认权限）
                    <select
                      className="select"
                      value={newRoom.task_mode}
                      onChange={(e) => {
                        const nextMode = e.target.value;
                        setNewRoom((p) => ({
                          ...p,
                          task_mode: nextMode,
                          // Option 1 (Owner seq=13): code defaults workspace_rw; discuss defaults read_only
                          permission_mode: nextMode === 'code' ? 'workspace_rw' : 'read_only',
                          confirm_full_rw: false,
                        }));
                      }}
                    >
                      <option value="discuss">discuss · 方案讨论（单轮 600s · 默认只读）</option>
                      <option value="code">code · 编码实测（单轮 1200s · 默认工作区读写）</option>
                    </select>
                  </label>
                </div>
              </>
            ) : (
              <div className="field-row">
                <label className="field">
                  每波自动接力上限 (burst_limit，防烧额度)
                  <select
                    className="select"
                    value={newRoom.burst_limit}
                    onChange={(e) => setNewRoom((p) => ({ ...p, burst_limit: Number(e.target.value) }))}
                  >
                    <option value={1}>1 句 · 每次仅 1 位回应后等你</option>
                    <option value={2}>2 句 · 两位各回 1 句后等你（推荐）</option>
                    <option value={4}>4 句 · 两位互聊 2 轮后等你</option>
                    <option value={6}>6 句 · 深度自由交流 6 句后等你</option>
                  </select>
                </label>
                <label className="field">
                  单轮超时护栏
                  <select
                    className="select"
                    value={newRoom.task_mode}
                    onChange={(e) => setNewRoom((p) => ({ ...p, task_mode: e.target.value }))}
                  >
                    <option value="discuss">600s · 日常讨论</option>
                    <option value="code">1200s · 长推理/读代码</option>
                  </select>
                </label>
              </div>
            )}
            <div className="field-row">
              <label className="field">
                首发执笔人
                <select
                  className="select"
                  value={newRoom.starter}
                  onChange={(e) => setNewRoom((p) => ({ ...p, starter: e.target.value }))}
                >
                  <option value="xiaoyu">🐋 小雨先发言</option>
                  <option value="xiaoqi">🐱 小七先发言</option>
                </select>
              </label>
              <label className="field">
                小七 Adapter 模式
                <select
                  className="select"
                  value={newRoom.adapter_xiaoqi}
                  onChange={(e) => setNewRoom((p) => ({ ...p, adapter_xiaoqi: e.target.value }))}
                >
                  <option value="antigravity_q1">antigravity_q1 · 自动 (Google AI Pro)</option>
                  <option value="manual">manual · 手动发言</option>
                  <option value="mock">mock · 本地模拟测试</option>
                </select>
              </label>
            </div>
            <label className="field">
              小雨 Adapter 模式
              <select
                className="select"
                value={newRoom.adapter_xiaoyu}
                onChange={(e) => setNewRoom((p) => ({ ...p, adapter_xiaoyu: e.target.value }))}
              >
                <option value="headless">headless · DSH CLI (DEEPSEEK_API_KEY)</option>
                <option value="mock">mock · 本地模拟测试</option>
                <option value="manual">manual · 手动发言</option>
              </select>
            </label>
            <label className="field">
              房间文件读写权限（三档｜建房固化，中途变更留痕）
              <select
                className="select"
                value={newRoom.permission_mode}
                onChange={(e) =>
                  setNewRoom((p) => ({
                    ...p,
                    permission_mode: e.target.value,
                    confirm_full_rw: false,
                  }))
                }
              >
                <option value="read_only">🔒 read_only · 严格只读（discuss / 聊天室默认）</option>
                <option value="workspace_rw">📂 workspace_rw · 仅工作区读写（code 执行模式默认）</option>
                <option value="full_rw">⚠️ full_rw · 完全读写（高风险，无沙盒拦截，需二次确认）</option>
              </select>
            </label>
            {newRoom.permission_mode === 'workspace_rw' && (
              <div style={{ fontSize: 12, color: '#bbf7d0', lineHeight: 1.5 }}>
                📂 将自动绑定本房专属目录 <code>{workspaceTemplatePath}</code>。
                <br />
                诚实边界：🐋 小雨走进程级 <code>workspace-write</code> 沙盒（含 OS temp 例外）｜🐱 小七为 Antigravity Q1 提示词软约束。
                {newRoom.task_mode === 'discuss' && (
                  <div style={{ color: '#fde68a', marginTop: 4 }}>
                    注意：当前为 <code>discuss</code> 讨论模式，您已显式切换为工作区读写（将在审计日志中留痕）。
                  </div>
                )}
              </div>
            )}
            {newRoom.permission_mode === 'full_rw' && (
              <div className="high-risk-box">
                <strong>⚠️ 高风险警示：完全读写模式（full_rw）</strong>
                <span>
                  1. 🐋 小雨侧将使用 <code>--permission-mode danger-full-access --approval-policy never</code>，进程级沙盒已完全放开，<strong>不再具备 OS 级敏感文件黑名单拦截</strong>，运行期无逐条弹窗确认；
                  <br />
                  2. 🐱 小七侧为 Antigravity Q1 提示词软约束 / 宿主机默认工具权限。
                </span>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={newRoom.confirm_full_rw}
                    onChange={(e) => setNewRoom((p) => ({ ...p, confirm_full_rw: e.target.checked }))}
                  />
                  我已充分了解上述高风险，确认本房以完全读写（full_rw）创建
                </label>
              </div>
            )}
            {newRoom.permission_mode === 'workspace_rw' && (
              <label className="field">
                自定义工作区子路径白名单 write_scope（可选；默认绑定 <code>@workspace</code>）
                <input
                  className="input"
                  placeholder="留空即自动绑定 rooms/<id>/workspace"
                  value={newRoom.write_scope}
                  onChange={(e) => setNewRoom((p) => ({ ...p, write_scope: e.target.value }))}
                />
              </label>
            )}
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
              <input
                type="checkbox"
                checked={newRoom.auto_start}
                onChange={(e) => setNewRoom((p) => ({ ...p, auto_start: e.target.checked }))}
              />
              建房后立即进入 RUNNING 并唤醒首发者
            </label>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn" onClick={() => setShowCreateModal(false)}>
                取消
              </button>
              <button type="submit" className="btn btn-primary">
                {newRoom.room_type === 'chat' ? '开启自由聊天室' : '创建协作房间'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* High-Risk full_rw Mid-Room Upgrade Confirmation Modal */}
      {showFullRwModal && activeRoom && (
        <div className="modal-backdrop" onClick={() => !approvalBusy && setShowFullRwModal(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 480 }}>
            <h3 style={{ color: '#fca5a5' }}>⚠️ 二次确认：中途提权至完全读写 (full_rw)</h3>
            <div className="high-risk-box">
              <span>
                房间 <strong>{activeRoom.title}</strong>（<code>{activeRoom.id}</code>）将从{' '}
                <code>{effectivePermissionMode}</code> 提权为 <code>full_rw</code>（自下一回合生效，审计留痕）。
              </span>
              <span>
                • 🐋 小雨侧将切换为 <code>danger-full-access</code> + <code>--approval-policy never</code>，<strong>无 OS 级黑名单硬拦截</strong>；<br />
                • 🐱 小七侧为 Antigravity Q1 提示词软约束。
              </span>
            </div>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
              <input
                type="checkbox"
                checked={fullRwConfirmChecked}
                onChange={(e) => setFullRwConfirmChecked(e.target.checked)}
              />
              我已了解风险，确认将本房提权至完全读写（full_rw）
            </label>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button
                type="button"
                className="btn"
                disabled={approvalBusy}
                onClick={() => setShowFullRwModal(false)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={!fullRwConfirmChecked || approvalBusy}
                onClick={() => handleChangePermissionMode('full_rw', true)}
              >
                <ShieldAlert size={14} /> {approvalBusy ? '提权中…' : '确认提权 full_rw'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Start New Stage Modal (Opinion 4: immutable old dual-sign archive) */}
      {showNewStageModal && activeRoom && (
        <div className="modal-backdrop" onClick={() => setShowNewStageModal(false)}>
          <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={handleStartNewStage}>
            <h3>✨ 开启第 {(activeRoom.current_stage || 1) + 1} 阶段（续用已结案房间）</h3>
            <p style={{ margin: 0, fontSize: 12.5, color: 'var(--text-muted)', lineHeight: 1.6 }}>
              原第 {activeRoom.current_stage || 1} 阶段的双签记录将<strong>不可变归档保留</strong>，不会删除或覆盖；
              新阶段会在时间线插入分隔线，总回合上限将在当前累计上限（{activeRoom.max_turns} 轮）基础上累加。
            </p>
            <div className="field-row">
              <label className="field">
                本阶段追加回合预算 (add_turns)
                <input
                  className="input"
                  type="number"
                  min={1}
                  max={100}
                  value={newStageForm.add_turns}
                  onChange={(e) => setNewStageForm((p) => ({ ...p, add_turns: e.target.value }))}
                />
              </label>
              <label className="field">
                新阶段首发执笔人
                <select
                  className="select"
                  value={newStageForm.starter}
                  onChange={(e) => setNewStageForm((p) => ({ ...p, starter: e.target.value }))}
                >
                  <option value="xiaoyu">🐋 小雨先发言</option>
                  <option value="xiaoqi">🐱 小七先发言</option>
                </select>
              </label>
            </div>
            <label className="field">
              新阶段停止条件（stop_criteria）
              <input
                className="input"
                value={newStageForm.stop_criteria}
                onChange={(e) => setNewStageForm((p) => ({ ...p, stop_criteria: e.target.value }))}
              />
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
              <input
                type="checkbox"
                checked={newStageForm.auto_resume}
                onChange={(e) => setNewStageForm((p) => ({ ...p, auto_resume: e.target.checked }))}
              />
              开启新阶段后立即进入 RUNNING 并唤醒首发者
            </label>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn" onClick={() => setShowNewStageModal(false)}>
                取消
              </button>
              <button type="submit" className="btn btn-primary">
                ✨ 确认开启新阶段
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Report Details Modal (collapsed by default, triggered from header controls) */}
      {showReportModal && activeRoom && hasReportData && (
        <div className="modal-backdrop" onClick={() => setShowReportModal(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 680 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
              <h3 style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <CheckCircle2 size={18} color="#38bdf8" />
                {isCompletedReport ? '任务阶段 / 结案汇报' : '历史阶段 / 暂停汇报'}
                （{latestReport?.final_status || activeRoom.status}）
              </h3>
              <button
                type="button"
                className="btn btn-sm icon-btn"
                style={ICON_BTN_STYLE}
                onClick={() => setShowReportModal(false)}
                aria-label="关闭汇报"
                title="关闭（Esc）"
              >
                <X size={14} />
              </button>
            </div>
            <div className="report-grid">
              <div>房间号：<code>{latestReport?.room_id || activeRoom.id}</code></div>
              <div>
                消耗回合：
                <strong>
                  {latestReport?.turn_count ?? activeRoom.turn_count} / {latestReport?.max_turns ?? activeRoom.max_turns}
                </strong>
              </div>
              <div>申请双签：<code>{latestReport?.ready_msg_id || '—'}</code></div>
              <div>批准双签：<code>{latestReport?.approved_msg_id || '—'}</code></div>
              <div style={{ gridColumn: '1 / -1' }}>
                归档 Markdown：<code>{latestReport?.summary_md_path || '尚未导出'}</code>
              </div>
              {latestReport?.deliverables?.length > 0 && (
                <div style={{ gridColumn: '1 / -1' }}>
                  交付物：{latestReport.deliverables.map((d, i) => <code key={i} style={{ marginRight: 6 }}>{d}</code>)}
                </div>
              )}
              {latestReport?.open_risks?.length > 0 && (
                <div style={{ gridColumn: '1 / -1', color: '#fde68a' }}>
                  未决风险：{latestReport.open_risks.join('；')}
                </div>
              )}
              {reportStages.length > 0 && (
                <div style={{ gridColumn: '1 / -1', fontSize: 12, color: 'var(--text-muted)' }}>
                  阶段双签归档：
                  {reportStages.map((st) => (
                    <div key={st.stage} style={{ marginTop: 4 }}>
                      • Stage {st.stage}（start_turn={st.start_turn}）：ready=<code>{st.ready_msg_id || '—'}</code> · approved=<code>{st.approved_msg_id || '—'}</code>
                      {st.completed_at ? ` · 结案 ${st.completed_at}` : ' · 进行中'}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Delete Room Confirmation Modal */}
      {deleteTargetRoom && (
        <div className="modal-backdrop" onClick={() => !deletingRoom && setDeleteTargetRoom(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 460 }}>
            <h3 style={{ color: '#fca5a5' }}>确认显式删除房间？</h3>
            <p style={{ margin: 0, fontSize: 13, lineHeight: 1.65, color: 'var(--text-main)' }}>
              即将删除房间 <strong>{deleteTargetRoom.title}</strong>（<code>{deleteTargetRoom.id}</code>，状态 <code>{deleteTargetRoom.status}</code>）。
              数据库中的该房消息记录将被永久清空，<strong>默认保留工作区目录与 <code>summary.md</code> 归档</strong>以防误删。
            </p>
            {isRoomInFlight(deleteTargetRoom) && (
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: '#fde047' }}>
                <input
                  type="checkbox"
                  checked={deleteForceChecked}
                  onChange={(e) => setDeleteForceChecked(e.target.checked)}
                />
                该房正在生成回复，勾选后强杀在途进程并立即删除（force=true）
              </label>
            )}
            <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 12.5, color: 'var(--text-main)' }}>
              <input
                type="checkbox"
                style={{ marginTop: 3 }}
                checked={deleteWorkspaceChecked}
                onChange={(e) => setDeleteWorkspaceChecked(e.target.checked)}
              />
              <span>
                同时将 <code>rooms\{deleteTargetRoom.id}\</code> 工作区<strong>移入归档箱</strong>（默认不勾保留原处；不会立即永久删除，可在左下角「归档管理」二次确认清理）
              </span>
            </label>
            <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 12.5, color: 'var(--text-muted)' }}>
              <input
                type="checkbox"
                style={{ marginTop: 3 }}
                checked={deleteSummaryChecked}
                onChange={(e) => setDeleteSummaryChecked(e.target.checked)}
              />
              <span>
                同时删除 <code>tasks\{deleteTargetRoom.id}_summary.md</code> 结案归档文件（默认保留以防误删）
              </span>
            </label>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 6 }}>
              <button
                type="button"
                className="btn"
                disabled={deletingRoom}
                onClick={() => setDeleteTargetRoom(null)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={deletingRoom}
                onClick={handleConfirmDeleteRoom}
              >
                <Trash2 size={14} /> {deletingRoom ? '删除中…' : '确认删除'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Second-Confirmation Modal for Permanently Deleting an Archived Workspace */}
      {confirmDeleteArchive && (
        <div
          className="modal-backdrop"
          onClick={() => !deletingArchive && setConfirmDeleteArchive(null)}
        >
          <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 500 }}>
            <h3 style={{ color: '#fca5a5' }}>⚠️ 二次确认：彻底删除归档文件？</h3>
            <p style={{ margin: 0, fontSize: 13, lineHeight: 1.65, color: 'var(--text-main)' }}>
              此操作将<strong>永久删除</strong>以下归档目录（不进入 Windows 回收站，无法恢复）：
            </p>
            <div className="archive-path-line">
              <div><strong>房间</strong>：{confirmDeleteArchive.title}（{confirmDeleteArchive.room_id}）</div>
              <div><strong>归档 ID</strong>：{confirmDeleteArchive.archive_id}</div>
              <div><strong>规模</strong>：{confirmDeleteArchive.file_count} 个文件 · {formatBytes(confirmDeleteArchive.total_bytes)}</div>
              <div><strong>路径</strong>：{confirmDeleteArchive.archive_path}</div>
            </div>
            <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 12.5, color: '#fecaca' }}>
              <input
                type="checkbox"
                style={{ marginTop: 3 }}
                checked={confirmDeleteArchiveChecked}
                onChange={(e) => setConfirmDeleteArchiveChecked(e.target.checked)}
              />
              <span>我已确认该归档内容不再需要，同意永久删除且不可恢复</span>
            </label>
            {archiveError && (
              <div className="error-banner" style={{ margin: 0 }}>{archiveError}</div>
            )}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 6 }}>
              <button
                type="button"
                className="btn"
                disabled={deletingArchive}
                onClick={() => setConfirmDeleteArchive(null)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={deletingArchive || !confirmDeleteArchiveChecked}
                onClick={handleConfirmDeleteArchive}
              >
                <Trash2 size={14} /> {deletingArchive ? '彻底删除中…' : '确认彻底删除'}
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Read-Only File Preview Modal (P1 Scheme B: workspace + hub source whitelist) */}
      {previewTarget && (
        <FilePreviewModal
          target={previewTarget}
          roomId={activeRoom?.id}
          token={currentToken}
          mode={mode}
          onClose={() => setPreviewTarget(null)}
          onNotify={showToast}
        />
      )}

      {/* Subtle Liquid Glass Toast */}
      {toastText && (
        <div className="coral-toast" role="status" aria-live="polite">
          {toastText}
        </div>
      )}
      </div>
    </>
  );
}
