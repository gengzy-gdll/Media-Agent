const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { JSDOM } = require('jsdom');
const frontend = path.resolve(__dirname, '..');
const source = (name) => process.env.FRONTEND_BASELINE
  ? execFileSync('git', ['show', `${process.env.FRONTEND_BASELINE}:frontend/assets/${name}`], { cwd: frontend, encoding: 'utf8' })
  : fs.readFileSync(path.join(frontend, 'assets', name), 'utf8');
const topic = { id: 'demo', title: '虚构测试议题', context: '仅用于测试', options: [
  { key: 'support', label: '支持' }, { key: 'oppose', label: '反对' },
  { key: 'undecided', label: '暂不判断' },
] };
const small = { n: null, n_bucket: '<10', suppressed: true, groups: null };
const cells = topic.options.map((o, i) => ({ id: o.key, label: o.label,
  percent: i === 0 ? 60 : null, suppressed: i !== 0 }));
const mixed = { n: 20, suppressed: false, groups: {
  initial: { suppressed: false, cells }, final: { suppressed: false, cells },
  changed: { suppressed: true, cells: [
    { id: 'changed', label: '改变立场', percent: null, suppressed: true },
    { id: 'unchanged', label: '未改变立场', percent: null, suppressed: true },
  ] },
} };
const emptyStats = { profile: {}, weekly: null, sessions: [], debates: [], opinions: [] };
// Backend demonstration responses supplied with bbb23cf; kept byte-for-byte.
const actualStats = require('./fixtures/stats-v1-sample.json');
const actualFinish = require('./fixtures/stats-v1-finish-distribution.json');
const fixedPartial = require('./fixtures/stats-v1-partial-cb9375e.json');
async function until(predicate) {
  for (let i = 0; i < 80; i++) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  assert.ok(predicate(), 'UI did not reach expected state');
}
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
function mount(t, hash, options = {}) {
  const dom = new JSDOM(fs.readFileSync(path.join(frontend, 'index.html'), 'utf8'), {
    url: `http://localhost/${hash}`, runScripts: 'outside-only', pretendToBeVisual: true,
  });
  t.after(() => dom.window.close());
  const w = dom.window, doc = w.document, calls = [];
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollIntoView = () => {};
  const user = { id: 1, username: 'test', nickname: '测试用户', ...options.user };
  w.localStorage.setItem('echo_user', JSON.stringify(user));
  w.localStorage.setItem('echo_token', 'mock-only');
  w.fetch = async (url, init) => {
    const call = { url, method: init.method, body: init.body ? JSON.parse(init.body) : undefined };
    calls.push(call);
    const custom = await options.respond?.(call);
    if (custom !== undefined) return { ok: !custom.status || custom.status < 400, status: custom.status || 200, json: async () => custom.body };
    const settings = { allow_stats: true, allow_weekly: true, allow_history: true, ...options.settings };
    const replies = {
      '/api/auth/me': user, '/api/me/profile': user, '/api/me/settings': settings,
      '/api/me/notifications': { unread: 0, items: [] }, '/api/stats/me': emptyStats,
      '/api/topics': [topic], '/api/topics/demo': topic, '/api/topics/demo/opinions': [],
      '/api/stats/topics/demo': { overall: options.overall || small, options: topic.options },
      '/api/stats/topics/demo?group_by=age_group': { options: topic.options, groups: [
        { group: '18-22', ...small }, { group: '23-30', ...mixed },
      ] },
      '/api/sessions/demo': options.session,
    };
    assert.ok(Object.hasOwn(replies, url), `Unexpected request: ${url}`);
    return { ok: true, status: 200, json: async () => replies[url] };
  };
  w.eval(source('api.js'));
  w.eval(source('app.js'));
  return { w, doc, calls, app: doc.getElementById('app') };
}

test('admin text edits leave options to the server; new drafts keep default options', async (t) => {
  const detail = { ...topic, domain: 'ai', summary: '演示摘要', status: 'draft', version: 1,
    options: [
      { key: 'allow', id: 'allow', label: '允许', kind: 'stance' },
      { key: 'conditional', id: 'conditional', label: '有条件允许', kind: 'stance' },
      { key: 'deny', id: 'deny', label: '禁止', kind: 'stance' },
      { key: 'undecided', id: 'undecided', label: '暂不判断', kind: 'defer' },
    ] };
  const { doc, calls } = mount(t, '#/admin', { user: { is_admin: true }, respond: ({ url, method }) => {
    if (url === '/api/admin/topics/demo') return { body: detail };
    if (url === '/api/admin/topics') return { body: method === 'POST' ? { id: 'new' } : [detail] };
    if (url === '/api/admin/review-logs' || url === '/api/admin/users') return { body: [] };
  } });
  await until(() => doc.querySelector('[data-edit="demo"]'));
  doc.querySelector('[data-edit="demo"]').click();
  await until(() => doc.getElementById('nt-title')?.value === topic.title);
  doc.getElementById('nt-title').value = '修改后的标题';
  doc.getElementById('nt-save').click();
  await until(() => calls.some(c => c.method === 'PUT'));
  const update = calls.find(c => c.method === 'PUT');
  assert.equal(update.body.title, '修改后的标题');
  assert.equal(Object.hasOwn(update.body, 'options'), false);
  await until(() => doc.getElementById('nt-title')?.value === '');
  doc.getElementById('new-topic').click();
  doc.getElementById('nt-id').value = 'new';
  doc.getElementById('nt-title').value = '新议题';
  doc.getElementById('nt-save').click();
  await until(() => calls.some(c => c.method === 'POST'));
  assert.deepEqual(calls.find(c => c.method === 'POST').body.options,
    [{ key: 'support', label: '支持' }, { key: 'oppose', label: '反对' }]);
  await until(() => doc.getElementById('nt-title')?.value === '');
});

test('small samples hide counts and all bars, including legacy exact n', async (t) => {
  for (const n of [null, 7]) {
    const { app } = mount(t, '#/stats/groups', { overall: { ...small, n } });
    await until(() => app.textContent.includes('虚构测试议题'));
    assert.match(app.textContent, /样本不足 10 暂不展示统计/);
    assert.equal(app.querySelectorAll('.bar').length, 0);
    assert.doesNotMatch(app.textContent, /7 人|null|undefined|NaN|%/);
  }
});

test('suppressed cells have no width or zero, server percentages are not renormalized', async (t) => {
  const { app } = mount(t, '#/stats/groups', { overall: mixed });
  await until(() => app.querySelector('.bar-row'));
  assert.equal(app.querySelectorAll('.bar').length, 2);
  assert.equal((app.textContent.match(/比例隐藏/g) || []).length, 6);
  assert.equal(app.querySelector('.bar i').style.width, '60%');
  assert.doesNotMatch(app.innerHTML, /100%|NaN|undefined/);
});

test('fixed backend partial suppression keeps visible bars but hides all raw summaries', async (t) => {
  const { app } = mount(t, '#/stats/groups', { overall: fixedPartial });
  await until(() => app.querySelector('.bar-row'));
  assert.deepEqual([...app.querySelectorAll('.bar i')].map(e => e.style.width),
    ['60%', '60%', '50%', '50%']);
  assert.equal((app.textContent.match(/比例隐藏/g) || []).length, 4);
  assert.doesNotMatch(app.textContent, /改变立场 \d+ 人|暂不判断 \d+ 人|null|undefined|NaN/);
});

test('fact verification belongs to each claim, including facts without a source', async (t) => {
  const statuses = ['verified', 'pending', 'disputed', 'unverifiable', 'not_applicable', undefined];
  const { app } = mount(t, '#/topic/demo', { respond: ({ url }) => {
    if (url === '/api/topics/demo') return { body: { ...topic,
      facts: statuses.map((verification, i) => ({ text: `演示事实 ${i}`, verification,
        source_ids: i < 2 ? ['shared'] : [] })),
      sources: [{ id: 'shared', title: '同一份来源', url: 'https://example.com/source', verified: true }],
      opinions: [{ label: '演示持方', text: '演示观点' }],
      hypotheses: [{ text: '演示假设', note: '演示依据' }],
    } };
  } });
  await until(() => app.querySelector('.fact-item'));
  const facts = [...app.querySelectorAll('.fact-item')];
  assert.deepEqual(facts.map(e => e.querySelector('.claim-verification')?.textContent),
    ['事实核验：已核验', '事实核验：待核实', '事实核验：有争议', '事实核验：不可核验', '事实核验：不适用', '事实核验：未标注']);
  assert.equal(app.querySelectorAll('a.src-chip.src-ok').length, 0);
  assert.ok(facts[0].querySelector('.claim-verification.src-ok'));
  for (const a of app.querySelectorAll('.fact-item a')) assert.equal(a.textContent, '来源：同一份来源');
  assert.match(app.textContent, /演示观点/);
  assert.match(app.textContent, /演示假设/);
});

test('real zero stays 0%; absent cells stay hidden', async (t) => {
  const overall = { ...mixed, groups: { ...mixed.groups, final: { suppressed: false, cells: [
    { id: 'support', label: '支持', percent: 0, suppressed: false },
    { id: 'oppose', label: '反对', suppressed: false },
  ] } } };
  const { app } = mount(t, '#/stats/groups', { overall });
  await until(() => app.querySelector('.bar-row'));
  const rows = [...app.querySelectorAll('.bar-row')].slice(3);
  assert.match(rows[0].textContent, /0%/);
  assert.equal(rows[0].querySelector('i').style.width, '0%');
  assert.match(rows[1].textContent, /比例隐藏/);
  assert.equal(rows[1].querySelector('i'), null);
});

test('whole-group flags override cell values and suppress raw summary counts', async (t) => {
  const overall = { ...mixed, switched: 2, no_judgment: 1, groups: {
    ...mixed.groups, initial: { suppressed: true, cells },
  } };
  const { app } = mount(t, '#/stats/groups', { overall });
  await until(() => app.querySelector('.bar-row'));
  assert.equal(app.querySelectorAll('.bar').length, 1);
  assert.equal(app.querySelector('.bar-row').querySelector('i'), null);
  assert.doesNotMatch(app.textContent, /改变立场 2 人|暂不判断 1 人/);
});

test('age groups respect whole and cell suppression and can reopen', async (t) => {
  const { app, doc } = mount(t, '#/stats/groups');
  await until(() => doc.querySelector('[data-group]'));
  const button = doc.querySelector('[data-group]');
  button.click();
  await until(() => app.querySelector('tbody'));
  const rows = app.querySelectorAll('tbody tr');
  assert.match(rows[0].textContent, /样本不足 10 暂不展示统计/);
  assert.doesNotMatch(rows[0].textContent, /null|0 人/);
  assert.match(rows[1].textContent, /60%/);
  assert.equal((rows[1].textContent.match(/比例隐藏/g) || []).length, 2);
  button.click(); assert.equal(app.querySelector('tbody'), null);
  button.click(); await until(() => app.querySelector('tbody'));
});

function session(state, rounds = 1) {
  return { id: 'demo', topic, state, max_rounds: 4, rounds_used: rounds,
    intensity: 'balanced', initial_stance: 'undecided', messages: [
      { role: 'agent', state, content: '虚构澄清或条件问题', created_at: '2026-12-02T00:00:00Z' },
    ] };
}
test('backend stats-v1 response renders exact overall percentages and labels', async (t) => {
  const { app } = mount(t, '#/stats/groups', { overall: actualStats.overall });
  await until(() => app.querySelector('.bar-row'));
  assert.deepEqual([...app.querySelectorAll('.bar i')].map(e => e.style.width),
    ['50%', '50%', '0%', '50%', '50%', '0%', '33%', '67%']);
  assert.match(app.textContent, /共 36 人完成判断/);
  assert.match(app.textContent, /支持禁止/);
  assert.match(app.textContent, /支持放开/);
  assert.match(app.textContent, /改变立场 12 人/);
  assert.doesNotMatch(app.textContent, /undefined|NaN|null/);
});

test('backend stats-v1 age response hides the small group and keeps visible cells', async (t) => {
  const { app, doc } = mount(t, '#/stats/groups', { respond: ({ url }) => {
    if (url.startsWith('/api/stats/topics/demo')) return { body: actualStats };
  } });
  await until(() => doc.querySelector('[data-group]'));
  doc.querySelector('[data-group]').click();
  await until(() => app.querySelector('tbody'));
  const rows = [...app.querySelectorAll('tbody tr')];
  assert.equal(rows.length, 3);
  assert.deepEqual([...rows[0].querySelectorAll('td')].map(e => e.textContent.trim()),
    ['18-22 岁', '14 人', '50%', '50%', '0%']);
  assert.deepEqual([...rows[1].querySelectorAll('td')].map(e => e.textContent.trim()),
    ['23-30 岁', '13 人', '46%', '54%', '0%']);
  assert.match(rows[2].textContent, /31-45/);
  assert.match(rows[2].textContent, /样本不足 10 暂不展示统计/);
  assert.doesNotMatch(rows[2].textContent, /7 人|%|null|undefined|仅显示计数/);
});

test('backend finish distribution renders without topic options in the response', async (t) => {
  const { doc, app } = mount(t, '#/session/demo', { session: session('rejudgment', 4), respond: ({ url }) => {
    if (url.endsWith('/rejudgment')) return { body: {} };
    if (url.endsWith('/finish')) return { body: { feedback: { distribution: actualFinish } } };
  } });
  await until(() => doc.querySelector('[data-key="undecided"]'));
  doc.querySelector('[data-key="undecided"]').click();
  doc.getElementById('btn-rejudge-final').click();
  await until(() => app.querySelector('.bar-row'));
  assert.deepEqual([...app.querySelectorAll('.bar i')].map(e => e.style.width),
    ['49%', '51%', '0%', '49%', '51%', '0%', '32%', '68%']);
  assert.match(app.textContent, /共 37 人完成判断/);
  assert.match(app.textContent, /支持禁止/);
  assert.doesNotMatch(app.textContent, /undefined|NaN|null/);
});

test('defer follows server states with dynamic rounds and neutral agent labels', async (t) => {
  for (const [state, rounds] of [['reason_clarification', 1], ['reason_clarification', 2], ['condition_change', 3], ['condition_change', 4]]) {
    const { app } = mount(t, '#/session/demo', { session: session(state, rounds) });
    await until(() => app.querySelector('#btn-send'));
    assert.equal(app.querySelectorAll('.round-dots i').length, 4);
    assert.equal(app.querySelectorAll('.round-dots .used').length, rounds);
    assert.doesNotMatch(app.textContent, /反方|回应反方/);
    assert.match(app.textContent, state === 'reason_clarification' ? /理由澄清/ : /条件变化/);
  }
});

test('initial defer is submitted via judgment, without hard-coded max_rounds', async (t) => {
  const { doc, calls } = mount(t, '#/topic/demo', { respond: ({ url }) => {
    if (url === '/api/topics/demo') return { body: { ...topic, options: topic.options.slice(0, 2) } };
    if (url === '/api/sessions') return { body: { id: 'demo' } };
    if (url === '/api/sessions/demo/judgment') return { body: session('reason_clarification') };
    if (url === '/api/sessions/demo') return { body: session('reason_clarification') };
  } });
  await until(() => doc.querySelector('[data-key="undecided"]'));
  const defer = doc.querySelector('[data-key="undecided"]');
  assert.equal(defer.tagName, 'BUTTON');
  defer.click();
  // lsw 12-08：点选立场即记录判断（理由可留空），之后从提示链接进入会话
  await until(() => calls.some(c => c.url.endsWith('/judgment')));
  await until(() => defer.getAttribute('aria-pressed') === 'true');
  await until(() => doc.querySelector('#judge-hint a[href="#/session/demo"]'));
  assert.equal(calls.find(c => c.url.endsWith('/judgment')).body.stance, 'undecided');
  assert.equal(Object.hasOwn(calls.find(c => c.url === '/api/sessions').body, 'max_rounds'), false);
});

test('unchanged defer does not demand certainty; feedback also suppresses samples', async (t) => {
  const { doc, app, calls } = mount(t, '#/session/demo', { session: session('rejudgment', 4), respond: ({ url }) => {
    if (url.endsWith('/rejudgment')) return { body: {} };
    if (url.endsWith('/finish')) return { body: { feedback: { distribution: { overall: small } } } };
  } });
  await until(() => doc.querySelector('[data-key="undecided"]'));
  doc.querySelector('[data-key="undecided"]').click();
  const submit = doc.getElementById('btn-rejudge-final');
  assert.equal(submit.disabled, false);
  assert.equal(doc.getElementById('certainty-box').style.display, 'none');
  submit.click();
  await until(() => app.textContent.includes('样本不足 10 暂不展示统计'));
  assert.equal(app.querySelectorAll('.bar').length, 0);
  assert.equal(calls.find(c => c.url.endsWith('/rejudgment')).body.certainty_shift, '');
});

test('feedback uses server cells and cell suppression when topic has only two options', async (t) => {
  const s = session('rejudgment', 4);
  s.topic = { ...topic, options: topic.options.slice(0, 2) };
  const { doc, app } = mount(t, '#/session/demo', { session: s, respond: ({ url }) => {
    if (url.endsWith('/rejudgment')) return { body: {} };
    if (url.endsWith('/finish')) return { body: { feedback: { distribution: { overall: mixed, options: topic.options } } } };
  } });
  await until(() => doc.querySelector('[data-key="undecided"]'));
  doc.querySelector('[data-key="undecided"]').click();
  doc.getElementById('btn-rejudge-final').click();
  await until(() => app.querySelector('.bar-row'));
  assert.equal(app.querySelectorAll('.bar-row').length, 8);
  assert.equal(app.querySelectorAll('.bar').length, 2);
  assert.equal((app.textContent.match(/比例隐藏/g) || []).length, 6);
  assert.equal(app.querySelector('.bar i').style.width, '60%');
});

for (const sub of ['groups', 'weekly', 'sessions', 'debates']) {
  test(`${sub}: dismissed consent resolves without granting permission`, async (t) => {
    const { doc, calls, app } = mount(t, `#/stats/${sub}`, { settings: { allow_stats: false, allow_weekly: false, allow_history: false } });
    await until(() => doc.querySelector('.modal-mask'));
    doc.querySelector('.modal-mask').click();
    await until(() => app.querySelector('.page-title'));
    assert.equal(doc.querySelector('.modal-mask'), null);
    assert.equal(calls.filter(c => c.method === 'PATCH').length, 0);
  });
}

test('consent is keyboard accessible and Escape declines', async (t) => {
  const { doc, w, calls } = mount(t, '#/stats/weekly', { settings: { allow_weekly: false } });
  await until(() => doc.querySelector('[role="dialog"]'));
  const dialog = doc.querySelector('[role="dialog"]');
  assert.equal(doc.activeElement.dataset.x, 'cancel');
  dialog.dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Tab', bubbles: true }));
  assert.equal(doc.activeElement.dataset.x, 'ok');
  dialog.dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  await until(() => !doc.querySelector('.modal-mask'));
  assert.equal(calls.filter(c => c.method === 'PATCH').length, 0);
  await until(() => doc.getElementById('app').textContent.includes('本周统计'));
});

test('consent failure stays actionable, retry saves only the requested item once', async (t) => {
  let attempt = 0;
  const hold = deferred();
  const { doc, calls, app } = mount(t, '#/stats/weekly', { settings: { allow_weekly: false }, respond: async ({ method }) => {
    if (method !== 'PATCH') return;
    if (++attempt === 1) return { status: 500, body: { detail: '保存失败' } };
    await hold.promise; return { body: { allow_weekly: true } };
  } });
  await until(() => doc.querySelector('[data-x="ok"]'));
  doc.querySelector('[data-x="ok"]').click();
  await until(() => doc.querySelector('[role="alert"]')?.textContent.includes('保存失败'));
  assert.ok(doc.querySelector('.modal-mask'));
  const ok = doc.querySelector('[data-x="ok"]');
  ok.click(); ok.click();
  assert.equal(ok.disabled, true);
  doc.querySelector('.modal-mask').click(); assert.ok(doc.querySelector('.modal-mask'));
  hold.resolve();
  await until(() => !doc.querySelector('.modal-mask'));
  await until(() => app.textContent.includes('本周统计'));
  assert.equal(calls.filter(c => c.method === 'PATCH').length, 2);
  assert.deepEqual(calls.filter(c => c.method === 'PATCH').map(c => c.body), [{ allow_weekly: true }, { allow_weekly: true }]);
});

test('leaving consent page does not let stale response overwrite next route', async (t) => {
  const { doc, w, app, calls } = mount(t, '#/stats/weekly', { settings: { allow_weekly: false } });
  await until(() => doc.querySelector('.modal-mask'));
  w.location.hash = '#/';
  await until(() => app.textContent.includes('初萌新绿'));
  assert.equal(doc.querySelector('.modal-mask'), null);
  assert.equal(calls.filter(c => c.url === '/api/stats/me').length, 0);
});

for (const [id, field] of [['history', 'allow_history'], ['stats', 'allow_stats'], ['weekly', 'allow_weekly']]) {
  test(`settings ${field}: prevents duplicate writes and rolls back failed change`, async (t) => {
    const hold = deferred();
    const { doc, calls } = mount(t, '#/me/privacy', { respond: async ({ method }) => {
      if (method === 'PATCH') { await hold.promise; return { status: 500, body: { detail: '保存失败' } }; }
    } });
    await until(() => doc.getElementById(`sw-${id}`));
    const checkbox = doc.getElementById(`sw-${id}`);
    assert.ok(checkbox.getAttribute('aria-label'));
    checkbox.click(); checkbox.click();
    assert.equal(checkbox.disabled, true);
    hold.resolve();
    await until(() => !checkbox.disabled);
    assert.equal(checkbox.checked, true);
    assert.deepEqual(calls.filter(c => c.method === 'PATCH').map(c => c.body), [{ [field]: false }]);
  });
}
