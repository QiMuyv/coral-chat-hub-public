import test from 'node:test';
import assert from 'node:assert/strict';
import { selectDynamicIslandState } from '../src/utils/dynamicIslandState.js';

function makeRoom(overrides = {}) {
  return {
    id: 'room-1',
    room_type: 'task',
    status: 'RUNNING',
    collab_mode: 'sync',
    collab_state: {},
    turn_count: 2,
    max_turns: 12,
    stage: 2,
    ...overrides,
  };
}

function makeInput(overrides = {}) {
  return {
    activeRoom: makeRoom(),
    isChatRoom: false,
    collabMode: 'sync',
    collabState: { required_agents: ['xiaoqi', 'xiaoyu'], arrived: {} },
    activeSpeakers: ['xiaoyu'],
    requiredAgents: ['xiaoqi', 'xiaoyu'],
    arrivedMap: {},
    thinkingAgent: 'xiaoyu',
    waitingForOwner: false,
    wsConnected: true,
    mode: 'live',
    gateInfo: null,
    errorMsg: '',
    hasReportData: false,
    isCompletedReport: false,
    ...overrides,
  };
}

const OWNER_INPUT_ROOM = () =>
  makeRoom({
    status: 'PAUSED_NEEDS_OWNER_INPUT',
    owner_input_asker: 'xiaoyu',
    owner_question: '按方案 A 还是方案 B 继续？',
  });

const GATE_FAIL = () => ({
  ok: false,
  has_protocol_files: true,
  error_codes: ['STALE_REF', 'SCHEMA'],
  stale_hids: ['h1'],
  errors: ['ref_hashes 已过期', 'ownership 清单格式不匹配'],
  checked_files: 6,
});

test('priority: needs_owner_input beats error, offline, gate and working', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: OWNER_INPUT_ROOM(),
      errorMsg: '接口错误',
      wsConnected: false,
      gateInfo: GATE_FAIL(),
    })
  );
  assert.equal(state.key, 'needs_owner_input');
});

test('priority: error beats offline, gate and working; error is trimmed', () => {
  const state = selectDynamicIslandState(
    makeInput({
      errorMsg: '  网络请求失败  ',
      wsConnected: false,
      gateInfo: GATE_FAIL(),
    })
  );
  assert.equal(state.key, 'error');
  assert.equal(state.tooltip, '网络请求失败');
  assert.deepEqual(state.detailLines, ['网络请求失败']);
  assert.equal(state.tone, 'danger');
  assert.equal(state.icon, 'alert');
  assert.equal(state.showText, false);
  assert.equal(state.autoExpand, false);
  assert.equal(state.action, null);
  assert.deepEqual(state.secondaryActions, [
    { type: 'dismiss_error', label: '清除错误' },
  ]);
});

test('priority: ws_offline only in live mode and beats gate_fail / working', () => {
  const offline = selectDynamicIslandState(
    makeInput({ wsConnected: false, gateInfo: GATE_FAIL() })
  );
  assert.equal(offline.key, 'ws_offline');
  assert.equal(offline.tone, 'muted');
  assert.equal(offline.icon, 'wifi-off');
  assert.equal(offline.showText, false);
  assert.equal(offline.action, null);
  assert.deepEqual(offline.secondaryActions, []);
  assert.match(offline.detailTitle, /实时连接/);

  const liveConnected = selectDynamicIslandState(
    makeInput({ wsConnected: true, gateInfo: GATE_FAIL() })
  );
  assert.equal(liveConnected.key, 'gate_fail');
});

test('demo mode never reports ws_offline even when wsConnected is false', () => {
  const working = selectDynamicIslandState(
    makeInput({ mode: 'demo', wsConnected: false, gateInfo: null })
  );
  assert.equal(working.key, 'working');

  const gate = selectDynamicIslandState(
    makeInput({ mode: 'demo', wsConnected: false, gateInfo: GATE_FAIL() })
  );
  assert.equal(gate.key, 'gate_fail');

  const live = selectDynamicIslandState(
    makeInput({ mode: 'live', wsConnected: false })
  );
  assert.equal(live.key, 'ws_offline');
});

test('priority: gate_fail beats working_parallel and working', () => {
  const state = selectDynamicIslandState(
    makeInput({
      collabMode: 'async_window',
      gateInfo: GATE_FAIL(),
    })
  );
  assert.equal(state.key, 'gate_fail');
});

test('gate_fail exposes error codes, stale hashes, errors and checked count', () => {
  const state = selectDynamicIslandState(
    makeInput({ gateInfo: GATE_FAIL() })
  );
  assert.equal(state.key, 'gate_fail');
  assert.equal(state.tone, 'danger');
  assert.equal(state.icon, 'shield-alert');
  assert.equal(state.showText, false);
  assert.equal(state.label, '协议门禁拦截');
  assert.equal(state.autoExpand, true);
  assert.equal(state.canCollapse, true);
  assert.equal(state.action, null);
  assert.deepEqual(state.secondaryActions, [
    { type: 'dismiss_gate', label: '清除门禁提示' },
  ]);
  assert.match(state.tooltip, /STALE_REF/);
  assert.ok(state.detailLines.some((line) => line.includes('错误码：STALE_REF、SCHEMA')));
  assert.ok(state.detailLines.some((line) => line.includes('过期哈希：h1')));
  assert.ok(state.detailLines.includes('ref_hashes 已过期'));
  assert.ok(state.detailLines.includes('ownership 清单格式不匹配'));
  assert.ok(state.detailLines.some((line) => line.includes('已校验 6 个哈希文件')));
});

test('gate_fail handles missing files, overflowing errors, and ok gate', () => {
  const many = selectDynamicIslandState(
    makeInput({
      gateInfo: {
        ok: false,
        has_protocol_files: false,
        error_codes: [],
        stale_hids: [],
        errors: ['e1', 'e2', 'e3', 'e4', 'e5'],
      },
    })
  );
  assert.equal(many.key, 'gate_fail');
  assert.ok(many.detailLines.includes('e1'));
  assert.ok(many.detailLines.includes('e4'));
  assert.ok(many.detailLines.some((line) => line.includes('另有 1 条错误')));
  assert.ok(many.detailLines.some((line) => line.includes('未找到协议清单文件')));

  const empty = selectDynamicIslandState(
    makeInput({ gateInfo: { ok: false } })
  );
  assert.equal(empty.key, 'gate_fail');
  assert.ok(empty.detailLines.some((line) => line.includes('协议门禁体检未通过')));

  const passed = selectDynamicIslandState(
    makeInput({ gateInfo: { ok: true, checked_files: 6 } })
  );
  assert.equal(passed.key, 'working');
});

test('needs_owner_input auto-expands with asker, question and reply action', () => {
  const state = selectDynamicIslandState(
    makeInput({ activeRoom: OWNER_INPUT_ROOM() })
  );
  assert.equal(state.key, 'needs_owner_input');
  assert.equal(state.tone, 'amber');
  assert.equal(state.icon, 'question');
  assert.equal(state.showText, false);
  assert.equal(state.agent, 'xiaoyu');
  assert.equal(state.label, '等待主人回复');
  assert.equal(state.autoExpand, true);
  assert.equal(state.canCollapse, true);
  assert.equal(state.detailTitle, '需要主人回复');
  assert.equal(state.action?.type, 'focus_composer');
  assert.equal(state.action?.label, '回复');
  assert.deepEqual(state.secondaryActions, []);
  assert.ok(state.detailLines.includes('提问方：小雨'));
  assert.ok(state.detailLines.some((line) => line.includes('按方案 A 还是方案 B 继续？')));
  assert.ok(state.detailLines.some((line) => line.includes('发送并恢复')));
  assert.match(state.tooltip, /小雨：按方案 A 还是方案 B 继续？/);
  assert.match(state.ariaLabel, /^灵动岛：等待主人回复/);
});

test('needs_owner_input falls back gracefully without asker or question', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'PAUSED_NEEDS_OWNER_INPUT' }),
    })
  );
  assert.equal(state.key, 'needs_owner_input');
  assert.equal(state.agent, null);
  assert.ok(state.detailLines.some((line) => line.includes('请主人查看上方最新回复')));
  assert.ok(state.tooltip.includes('请主人查看上方最新回复'));
  assert.equal(state.action?.type, 'focus_composer');
});

test('needs_owner_input resolves asker labels for xiaoqi', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({
        status: 'PAUSED_NEEDS_OWNER_INPUT',
        owner_input_asker: 'xiaoqi',
        owner_question: '要保留演示模式吗？',
      }),
    })
  );
  assert.equal(state.agent, 'xiaoqi');
  assert.ok(state.detailLines.includes('提问方：小七'));
  assert.match(state.tooltip, /^小七：/);
});

test('working shows agent label, tone, text and details', () => {
  const xiaoqi = selectDynamicIslandState(
    makeInput({ activeSpeakers: ['xiaoqi'], thinkingAgent: null })
  );
  assert.equal(xiaoqi.key, 'working');
  assert.equal(xiaoqi.tone, 'coral');
  assert.equal(xiaoqi.icon, 'working');
  assert.equal(xiaoqi.showText, true);
  assert.equal(xiaoqi.agent, 'xiaoqi');
  assert.equal(xiaoqi.label, '小七 working…');
  assert.equal(xiaoqi.tooltip, '小七正在执笔思考…');
  assert.equal(xiaoqi.autoExpand, false);
  assert.equal(xiaoqi.canCollapse, true);
  assert.equal(xiaoqi.action, null);
  assert.deepEqual(xiaoqi.secondaryActions, []);
  assert.ok(xiaoqi.detailLines.includes('当前执笔：小七'));
  assert.ok(xiaoqi.detailLines.some((line) => line.includes('轮次：2/12 · S2')));

  const xiaoyu = selectDynamicIslandState(makeInput());
  assert.equal(xiaoyu.tone, 'cyan');
  assert.equal(xiaoyu.label, '小雨 working…');
  assert.equal(xiaoyu.agent, 'xiaoyu');
});

test('working falls back to generic AI label when no agent is known', () => {
  const state = selectDynamicIslandState(
    makeInput({ activeSpeakers: [], thinkingAgent: null })
  );
  assert.equal(state.key, 'working');
  assert.equal(state.agent, null);
  assert.equal(state.label, 'AI working…');
  assert.equal(state.tooltip, '正在执行任务…');
  assert.equal(state.tone, 'blue');
  assert.deepEqual(state.slots, []);
});

test('non-parallel states return empty slots to keep popovers clean', () => {
  for (const state of [
    selectDynamicIslandState(makeInput({ activeRoom: OWNER_INPUT_ROOM() })),
    selectDynamicIslandState(makeInput({ errorMsg: 'boom' })),
    selectDynamicIslandState(makeInput({ wsConnected: false })),
    selectDynamicIslandState(makeInput({ gateInfo: GATE_FAIL() })),
    selectDynamicIslandState(makeInput()),
    selectDynamicIslandState(
      makeInput({ activeRoom: makeRoom({ status: 'PAUSED_BY_OWNER' }) })
    ),
    selectDynamicIslandState(
      makeInput({
        activeRoom: makeRoom({ status: 'COMPLETED' }),
        isCompletedReport: true,
      })
    ),
    selectDynamicIslandState(
      makeInput({
        activeRoom: makeRoom({ status: 'DRAFT' }),
        activeSpeakers: [],
        thinkingAgent: null,
      })
    ),
  ]) {
    assert.deepEqual(state.slots, [], state.key);
  }
});

test('working_parallel builds slots from stable active/arrived state', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ collab_mode: 'async_window' }),
      collabMode: 'async_window',
      collabState: {
        window_id: 'W-2',
        barrier_id: 'B-005',
        closer: 'xiaoqi',
        required_agents: ['xiaoqi', 'xiaoyu'],
        arrived: { xiaoqi: true },
      },
      activeSpeakers: ['xiaoyu'],
      thinkingAgent: null,
      requiredAgents: ['xiaoqi', 'xiaoyu'],
      arrivedMap: { xiaoqi: true },
    })
  );
  assert.equal(state.key, 'working_parallel');
  assert.equal(state.tone, 'blue');
  assert.equal(state.icon, 'parallel');
  assert.equal(state.showText, true);
  assert.equal(state.agent, null);
  assert.equal(state.label, '并行协作中');
  assert.match(state.tooltip, /小雨 正在并行执行/);
  assert.deepEqual(state.slots, [
    { agent: 'xiaoqi', state: 'arrived' },
    { agent: 'xiaoyu', state: 'working' },
  ]);
  assert.equal(state.detailTitle, '异步并行窗口');
  assert.ok(state.detailLines.includes('窗口：W-2 · B-005'));
  assert.ok(state.detailLines.includes('小七：已到达'));
  assert.ok(state.detailLines.includes('小雨：执行中'));
  assert.ok(state.detailLines.includes('Closer：小七'));
  assert.equal(state.action, null);
  assert.deepEqual(state.secondaryActions, []);
});

test('working_parallel handles all-arrived window and defaults', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ collab_mode: 'async_window' }),
      collabMode: 'async_window',
      collabState: { window_id: 'W-1', barrier_id: 'B-001', arrived: { xiaoqi: true, xiaoyu: true } },
      requiredAgents: undefined,
      activeSpeakers: [],
      thinkingAgent: null,
      arrivedMap: { xiaoqi: true, xiaoyu: true },
    })
  );
  assert.equal(state.key, 'working_parallel');
  assert.match(state.tooltip, /2\/2 已到达汇合点/);
  assert.deepEqual(state.slots, [
    { agent: 'xiaoqi', state: 'arrived' },
    { agent: 'xiaoyu', state: 'arrived' },
  ]);
  assert.ok(state.detailLines.includes('窗口：W-1 · B-001'));
});

test('chat rooms never enter working_parallel', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({
        room_type: 'chat',
        collab_mode: 'async_window',
        waiting_for_owner: true,
      }),
      isChatRoom: true,
      collabMode: 'async_window',
      activeSpeakers: [],
      thinkingAgent: null,
      waitingForOwner: true,
      requiredAgents: undefined,
    })
  );
  assert.equal(state.key, 'waiting_owner');
  assert.equal(state.showText, false);
  assert.equal(state.tone, 'blue');
  assert.equal(state.icon, 'message');
  assert.equal(state.label, '等待主人');
  assert.equal(state.action?.type, 'focus_composer');
  assert.equal(state.action?.label, '发消息');
  assert.ok(state.detailLines.some((line) => line.includes('自由聊天室')));
});

test('paused_error shows danger icon, resume action and details', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'PAUSED_ERROR' }),
      activeSpeakers: [],
      thinkingAgent: null,
    })
  );
  assert.equal(state.key, 'paused_error');
  assert.equal(state.tone, 'danger');
  assert.equal(state.icon, 'alert');
  assert.equal(state.showText, false);
  assert.equal(state.label, '错误暂停');
  assert.equal(state.autoExpand, false);
  assert.equal(state.detailTitle, '房间因错误暂停');
  assert.equal(state.action?.type, 'resume');
  assert.equal(state.action?.label, '恢复房间');
  assert.deepEqual(state.secondaryActions, []);
  assert.ok(state.detailLines.some((line) => line.includes('PAUSED_ERROR')));
  assert.ok(state.detailLines.some((line) => line.includes('恢复房间')));
});

test('stage reads backend current_stage first with legacy stage fallback', () => {
  const working = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ stage: undefined, current_stage: 11 }),
    })
  );
  assert.ok(working.detailLines.includes('轮次：2/12 · S11'));

  const legacy = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ stage: 3, current_stage: undefined }),
    })
  );
  assert.ok(legacy.detailLines.includes('轮次：2/12 · S3'));

  const pausedLimit = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({
        status: 'PAUSED_LIMIT',
        turn_count: 6,
        max_turns: 6,
        stage: undefined,
        current_stage: 11,
      }),
      activeSpeakers: [],
      thinkingAgent: null,
    })
  );
  assert.ok(
    pausedLimit.detailLines.some((line) => line.includes('已使用 6/6 轮（S11）'))
  );

  const completed = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({
        status: 'COMPLETED',
        stage: undefined,
        current_stage: 4,
      }),
      isCompletedReport: true,
    })
  );
  assert.ok(completed.detailLines.includes('房间已结案（第 4 阶段）。'));
});

test('paused_limit shows turn usage and optional report action', () => {
  const withReport = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({
        status: 'PAUSED_LIMIT',
        turn_count: 6,
        max_turns: 6,
        stage: 2,
      }),
      activeSpeakers: [],
      thinkingAgent: null,
      hasReportData: true,
    })
  );
  assert.equal(withReport.key, 'paused_limit');
  assert.equal(withReport.tone, 'amber');
  assert.equal(withReport.icon, 'hourglass');
  assert.equal(withReport.showText, false);
  assert.equal(withReport.label, '轮次已满');
  assert.equal(withReport.detailTitle, '轮次上限已暂停');
  assert.equal(withReport.action?.type, 'open_report');
  assert.equal(withReport.action?.label, '查看阶段汇报');
  assert.ok(withReport.detailLines.some((line) => line.includes('已使用 6/6 轮（S2）')));
  assert.ok(withReport.detailLines.some((line) => line.includes('追加轮次')));

  const withoutReport = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'PAUSED_LIMIT' }),
      activeSpeakers: [],
      thinkingAgent: null,
      hasReportData: false,
    })
  );
  assert.equal(withoutReport.action, null);
});

test('paused_owner shows muted pause icon, resume action and wins over completed', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'PAUSED_BY_OWNER' }),
      activeSpeakers: [],
      thinkingAgent: null,
      isCompletedReport: true,
    })
  );
  assert.equal(state.key, 'paused_owner');
  assert.equal(state.tone, 'muted');
  assert.equal(state.icon, 'pause');
  assert.equal(state.showText, false);
  assert.equal(state.label, '已暂停');
  assert.equal(state.autoExpand, false);
  assert.equal(state.detailTitle, '房间已暂停');
  assert.equal(state.action?.type, 'resume');
  assert.equal(state.action?.label, '恢复房间');
  assert.ok(state.detailLines.some((line) => line.includes('PAUSED_BY_OWNER')));
  assert.ok(state.detailLines.some((line) => line.includes('未读消息')));
});

test('completed is icon-only with emerald flag and direct report action', () => {
  const state = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'COMPLETED', stage: 3 }),
      activeSpeakers: [],
      thinkingAgent: null,
      hasReportData: true,
      isCompletedReport: true,
    })
  );
  assert.equal(state.key, 'completed');
  assert.equal(state.tone, 'emerald');
  assert.equal(state.icon, 'flag');
  assert.equal(state.showText, false);
  assert.equal(state.label, '已结案');
  assert.equal(state.autoExpand, false);
  assert.equal(state.detailTitle, '任务已结案');
  assert.equal(state.action?.type, 'open_report');
  assert.equal(state.action?.label, '查看结案汇报');
  assert.deepEqual(state.secondaryActions, []);
  assert.ok(state.detailLines.includes('房间已结案（第 3 阶段）。'));

  const reportOnly = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'DRAFT', stage: 2 }),
      activeSpeakers: [],
      thinkingAgent: null,
      isCompletedReport: true,
    })
  );
  assert.equal(reportOnly.key, 'completed');
  assert.equal(reportOnly.action?.label, '查看结案汇报');
});

test('waiting_owner derives from waiting_for_owner when explicit flag omitted', () => {
  const state = selectDynamicIslandState({
    activeRoom: makeRoom({
      room_type: 'chat',
      waiting_for_owner: true,
      max_turns: null,
      turn_count: null,
    }),
    mode: 'demo',
    wsConnected: false,
  });
  assert.equal(state.key, 'waiting_owner');
  assert.equal(state.action?.type, 'focus_composer');
  assert.equal(state.autoExpand, false);
});

test('idle covers no room and unknown draft states', () => {
  const noRoom = selectDynamicIslandState({
    activeRoom: null,
    mode: 'live',
    wsConnected: true,
  });
  assert.equal(noRoom.key, 'idle');
  assert.equal(noRoom.tone, 'muted');
  assert.equal(noRoom.icon, 'dot');
  assert.equal(noRoom.showText, false);
  assert.equal(noRoom.autoExpand, false);
  assert.equal(noRoom.canCollapse, false);
  assert.equal(noRoom.label, '空闲');
  assert.equal(noRoom.detailTitle, '未选择房间');
  assert.equal(noRoom.action, null);
  assert.deepEqual(noRoom.secondaryActions, []);

  const draft = selectDynamicIslandState(
    makeInput({
      activeRoom: makeRoom({ status: 'DRAFT' }),
      activeSpeakers: [],
      thinkingAgent: null,
    })
  );
  assert.equal(draft.key, 'idle');
  assert.equal(draft.canCollapse, true);
  assert.equal(draft.detailTitle, '房间空闲');
});

test('all 12 states obey showText, autoExpand, shape and action contracts', () => {
  const cases = [
    { expected: 'needs_owner_input', input: { activeRoom: OWNER_INPUT_ROOM() } },
    { expected: 'error', input: { errorMsg: 'boom' } },
    { expected: 'ws_offline', input: { wsConnected: false } },
    { expected: 'gate_fail', input: { gateInfo: GATE_FAIL() } },
    {
      expected: 'working_parallel',
      input: {
        activeRoom: makeRoom({ collab_mode: 'async_window' }),
        collabMode: 'async_window',
      },
    },
    { expected: 'working', input: {} },
    {
      expected: 'paused_error',
      input: { activeRoom: makeRoom({ status: 'PAUSED_ERROR' }) },
    },
    {
      expected: 'paused_limit',
      input: { activeRoom: makeRoom({ status: 'PAUSED_LIMIT' }) },
    },
    {
      expected: 'paused_owner',
      input: { activeRoom: makeRoom({ status: 'PAUSED_BY_OWNER' }) },
    },
    {
      expected: 'completed',
      input: {
        activeRoom: makeRoom({ status: 'COMPLETED' }),
        isCompletedReport: true,
      },
    },
    {
      expected: 'waiting_owner',
      input: {
        activeRoom: makeRoom({ room_type: 'chat' }),
        isChatRoom: true,
        activeSpeakers: [],
        thinkingAgent: null,
        waitingForOwner: true,
      },
    },
    {
      expected: 'idle',
      input: {
        activeRoom: makeRoom({ status: 'DRAFT' }),
        activeSpeakers: [],
        thinkingAgent: null,
      },
    },
  ];
  const validTones = new Set([
    'amber',
    'danger',
    'cyan',
    'coral',
    'emerald',
    'blue',
    'muted',
  ]);
  const validIcons = new Set([
    'question',
    'alert',
    'wifi-off',
    'shield-alert',
    'parallel',
    'working',
    'pause',
    'hourglass',
    'flag',
    'message',
    'dot',
  ]);
  const validActionTypes = new Set([
    'focus_composer',
    'open_report',
    'dismiss_error',
    'dismiss_gate',
    'resume',
  ]);

  for (const { expected, input } of cases) {
    const state = selectDynamicIslandState(makeInput(input));
    assert.equal(state.key, expected);
    assert.equal(
      state.showText,
      expected === 'working' || expected === 'working_parallel',
      `${expected}: showText`
    );
    assert.equal(
      state.autoExpand,
      expected === 'needs_owner_input' || expected === 'gate_fail',
      `${expected}: autoExpand`
    );
    assert.ok(validTones.has(state.tone), `${expected}: tone`);
    assert.ok(validIcons.has(state.icon), `${expected}: icon`);
    assert.equal(typeof state.label, 'string');
    assert.ok(state.label.length > 0);
    assert.equal(typeof state.tooltip, 'string');
    assert.ok(state.tooltip.length > 0);
    assert.equal(typeof state.ariaLabel, 'string');
    assert.ok(state.ariaLabel.includes(state.label));
    assert.equal(typeof state.detailTitle, 'string');
    assert.ok(state.detailTitle.length > 0);
    assert.ok(Array.isArray(state.detailLines));
    assert.ok(state.detailLines.every((line) => typeof line === 'string' && line.length > 0));
    assert.ok(Array.isArray(state.slots));
    assert.ok(
      state.slots.every(
        (slot) =>
          typeof slot.agent === 'string' &&
          ['working', 'arrived', 'idle'].includes(slot.state)
      )
    );
    assert.ok(Array.isArray(state.secondaryActions));
    for (const action of [
      ...(state.action ? [state.action] : []),
      ...state.secondaryActions,
    ]) {
      assert.ok(validActionTypes.has(action.type), `${expected}: action type`);
      assert.equal(typeof action.label, 'string');
      assert.ok(action.label.length > 0);
    }
    assert.equal(typeof state.canCollapse, 'boolean');
  }
});
