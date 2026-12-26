/* 情绪面板：无外部依赖，后端提供的文字只经过 textContent。 */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  };
  const list = (value) => Array.isArray(value) ? value : [];
  const num = (value, fallback = 0) => Number.isFinite(Number(value)) && value !== null ? Number(value) : fallback;
  const clamp = (value, low, high) => Math.min(high, Math.max(low, num(value)));
  const fmt = (value) => Number.isFinite(Number(value)) && value !== null ? Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : '—';
  const storage = {
    get(key) { try { return localStorage.getItem(`emotion-panel:${key}`); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(`emotion-panel:${key}`, value); } catch { /* 隐私模式下仍可使用面板。 */ } }
  };
  const query = new URLSearchParams(location.search);
  // 委屈 / 生气使用虚线，色弱读者也能与实线区分。
  const series = [
    { key: 'valence', label: '愉悦', color: '#4d7c63', dash: false },
    { key: 'calmness', label: '松弛', color: '#5b83a6', dash: false },
    { key: 'hurt', label: '委屈', color: '#9a6e91', dash: true },
    { key: 'anger', label: '生气', color: '#c26a4b', dash: true },
    { key: 'energy', label: '精力', color: '#d49a42', dash: false }
  ];
  const visible = new Set(series.map((item) => item.key));
  let state = null;
  let connectedBase = null;
  let demo = true;
  let explicitDemo = false;
  let busy = false;
  let loading = false;
  let revision = 0;
  let settingsDirty = false;
  let baselineDirty = false;
  let baselineSignature = '';
  let baselineInputs = [];
  let tabIndex = 0;
  let memoryFilter = 'all';
  let editingMemoryId = null;
  let providers = [];
  let providersLoading = false;
  let providerRequest = 0;
  let judgeProviderDirty = false;
  let userPickedCharacter = false;
  let logLimit = 10;
  const logExpandState = new Set();
  let trendHoverIndex = -1;
  let trendLayout = null;
  let copyTimer = 0;
  const knownCompanionPresets = [
    { character_id: 'hajimi', display_name: '哈基米', base: 'http://127.0.0.1:8766' },
    { character_id: 'dafeiyu', display_name: '大肥鱼', base: 'http://127.0.0.1:8767' },
    { character_id: 'gpt', display_name: 'GPT', base: 'http://127.0.0.1:8768' },
    { character_id: 'mang', display_name: '芒', base: 'http://127.0.0.1:8769' }
  ];
  const presetBases = new Set(knownCompanionPresets.map((item) => item.base));
  const discoveredCompanions = new Map(
    knownCompanionPresets.map((item) => [item.character_id, { ...item, online: false }])
  );
  const strengthLabels = ['80–100%', '60–79%', '40–59%', '20–39%', '0–19%'];
  const memoryTiers = {
    high: { label: '深刻印记', hours: 336 },
    mid: { label: '中期挂念', hours: 72 },
    low: { label: '瞬时印象', hours: 24 }
  };
  const memoryFilters = [['all', '全部'], ['pinned', '永久珍藏'], ['high', '深刻印记 (14天)'], ['mid', '中期挂念 (3天)'], ['low', '瞬时印象 (1天)']];
  const tabs = [$('now-tab'), $('origin-tab'), $('settings-tab')];
  const panels = [$('tab-now'), $('tab-origin'), $('tab-settings')];

  function status(message, error = false) {
    $('action-status').textContent = message;
    $('action-status').classList.toggle('error', error);
  }

  function timeValue(value) {
    if (typeof value === 'number') return value < 1e12 ? value * 1000 : value;
    return Date.parse(value);
  }

  function timeLabel(value, short = false) {
    const timestamp = timeValue(value);
    if (!Number.isFinite(timestamp)) return '时间未知';
    return new Date(timestamp).toLocaleString('zh-CN', short
      ? { hour: '2-digit', minute: '2-digit' }
      : { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function characterId() { return $('character').value.trim() || 'hajimi'; }

  function demoState() {
    const now = Date.now();
    const at = (minutes) => new Date(now - minutes * 60000).toISOString();
    return {
      character_id: characterId(), display_name: characterId() === 'hajimi' ? '哈基米' : characterId(), enabled: true, updated_at: at(0),
      axes_meta: [
        { key: 'valence', label: '低落 ↔ 愉悦', kind: 'bipolar', low_label: '低落', high_label: '愉悦', value: 64, baseline: 50, min_base: 35, max_base: 70, min_value: 0, max_value: 100 },
        { key: 'calmness', label: '烦躁 ↔ 松弛', kind: 'bipolar', low_label: '烦躁', high_label: '松弛', value: 66, baseline: 55, min_base: 35, max_base: 75, min_value: 0, max_value: 100 },
        { key: 'hurt', label: '委屈［被压着］', kind: 'unipolar', low_label: '无委屈', high_label: '被压着', value: 24, baseline: 5, min_base: 0, max_base: 20, min_value: 0, max_value: 100 },
        { key: 'anger', label: '生气［往外顶］', kind: 'unipolar', low_label: '无怒意', high_label: '往外顶', value: 8, baseline: 0, min_base: 0, max_base: 20, min_value: 0, max_value: 100 },
        { key: 'energy', label: '精力', kind: 'unipolar', low_label: '疲惫', high_label: '充沛', value: 65, baseline: 65, min_base: 40, max_base: 80, min_value: 0, max_value: 100 },
        { key: 'social_drive', label: '倾诉欲', kind: 'unipolar', low_label: '安静', high_label: '话多', value: 58, baseline: 50, min_base: 25, max_base: 75, min_value: 0, max_value: 100 }
      ],
      speakers: [
        { speaker_id: 'demo-friend', speaker_name: '老朋友（示例）', trust: 76, baseline: 60, min_base: 40, max_base: 80, trust_floor: 25, drop_locked: false, negative_streak: 0 },
        { speaker_id: 'demo-visitor', speaker_name: '小访客（示例）', trust: 25, baseline: 60, min_base: 40, max_base: 80, trust_floor: 25, drop_locked: true, negative_streak: 3 }
      ],
      city_context: { connected: true, place: '小窝', weather: '晴', is_sleeping: false, rain: false },
      subconscious_preview: '刚才那句安慰让我松了一口气。还有一点委屈想慢慢讲，但现在待在小窝里很安心，想和熟悉的人再聊一会儿。',
      judge_logs: [
        { log_id: 'j1', at: at(2), speaker_id: 'demo-friend', speaker_name: '老朋友', trigger_excerpt: '今天已经很努力了，休息一下吧。', reason: '明确的肯定与关心提高了愉悦和松弛；连续波动触发熔断，委屈下降幅度砍半。', changes: [{ axis: 'valence', label: '愉悦', tier: 'medium', delta: 8, fused: false }, { axis: 'hurt', label: '委屈', tier: 'high', delta: -6, fused: true }], skipped: false, fused_any: true },
        { log_id: 'j2', at: at(12), speaker_id: 'demo-visitor', speaker_name: '小访客', trigger_excerpt: '怎么又做错了？', reason: '连续否定带来被压住的委屈，信任跌至安全底线，停跌锁已触发。', changes: [{ axis: 'hurt', label: '委屈', tier: 'high', delta: 12, fused: false }, { axis: 'calmness', label: '松弛', tier: 'low', delta: -3, fused: false }], skipped: false, fused_any: false },
        { log_id: 'j3', at: at(25), speaker_name: '老朋友', trigger_excerpt: '外面天气还好吗？', reason: '参谋请求超时，本轮不改动情绪数值。', changes: [], skipped: true, fused_any: false }
      ],
      memories: [
        { memory_id: 'm1', created_at: at(120), speaker_id: 'demo-friend', speaker_name: '老朋友', tier: 'high', emotion_tag: '愉悦', summary: '努力被看见，也被认真安慰了。', reason: '对方肯定了今天的付出，提醒我照顾自己。', retention_reason: '深刻印记 · 被认真肯定的瞬间，值得珍藏 14 天', strength: 78, remaining_hours: 330, ttl_hours: 336, pinned: false, recall_count: 2 },
        { memory_id: 'm2', created_at: at(480), speaker_name: '老朋友', emotion_tag: '安心', summary: '有人说，会一直耐心听我说话。', reason: '在低落时收到温柔的陪伴承诺。', strength: 92, remaining_hours: 0, ttl_hours: 720, pinned: true, recall_count: 5 },
        { memory_id: 'm3', created_at: at(50), speaker_id: 'demo-visitor', speaker_name: '小访客', tier: 'low', emotion_tag: '委屈', summary: '被催促的时候，有些话没能讲出口。', reason: '连续否定让我感到自己的努力没有被理解。', strength: 18, remaining_hours: 5.2, ttl_hours: 24, pinned: false, recall_count: 0 },
        { memory_id: 'm4', created_at: at(2160), speaker_id: 'demo-friend', speaker_name: '老朋友', tier: 'mid', emotion_tag: '倾诉', summary: '约好过几天再聊聊最近的心事。', reason: '有些挂念还想继续说。', strength: 48, remaining_hours: 36, ttl_hours: 72, pinned: false, recall_count: 2 }
      ],
      trend: Array.from({ length: 13 }, (_, i) => ({ at: at((12 - i) * 10), valence: 52 + i * 1.1 + Math.sin(i) * 4, calmness: 55 + i * 0.9 + Math.cos(i) * 4, hurt: 38 - i * 1.2 + Math.sin(i * 0.7) * 4, anger: 14 - i * 0.5, energy: 73 - i * 0.7 })),
      settings: { enabled: true, enable_memory_recall: true, batch_turns: 2, idle_flush_seconds: 25, inject_cooldown_seconds: 90, max_inject_chars: 150, enable_proactive_care: false, trust_floor: 25, baselines: {} }
    };
  }

  // 只接受 HTTP(S) 引擎，空地址专用于同源 /api 代理。
  function normalizeBase(raw) {
    const value = raw.trim().replace(/\/+$/, '');
    if (!value) return '';
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw new Error('引擎地址须为不含账号密码的 http:// 或 https:// 地址');
    if (url.search || url.hash) throw new Error('引擎地址不能包含查询参数或锚点');
    return value;
  }

  function basePortLabel(base) {
    if (!base) return '同源';
    try { return new URL(base).port || base.replace(/^https?:\/\//, ''); }
    catch { return base; }
  }

  function registerCompanion(cid, displayName, base, online = false) {
    const id = String(cid || '').trim();
    if (!id) return;
    const prev = discoveredCompanions.get(id);
    discoveredCompanions.set(id, {
      character_id: id,
      display_name: String(displayName || prev?.display_name || id),
      base: base !== undefined ? base : (prev?.base || ''),
      online: Boolean(online || prev?.online)
    });
  }

  function renderCompanionOptions() {
    const select = $('character-select');
    const datalist = $('character-options');
    const cid = characterId();
    const entries = [...discoveredCompanions.values()];
    if (select) {
      const options = entries.map((entry) => {
        const suffix = entry.base ? `${basePortLabel(entry.base)}${entry.online ? ' · 在线' : ''}` : (entry.online ? '在线' : '未连');
        const opt = make('option', '', `${entry.display_name} (${suffix})`);
        opt.value = entry.character_id;
        return opt;
      });
      if (!entries.some((entry) => entry.character_id === cid)) {
        const customOpt = make('option', '', `自定义：${cid}`);
        customOpt.value = cid;
        options.push(customOpt);
      }
      select.replaceChildren(...options);
      select.value = cid;
    }
    if (datalist) {
      datalist.replaceChildren(...entries.map((entry) => {
        const opt = make('option', '', `${entry.display_name}${entry.base ? ` (${basePortLabel(entry.base)})` : ''}`);
        opt.value = entry.character_id;
        return opt;
      }));
    }
  }

  async function discoverCompanions() {
    if (explicitDemo) return;
    const targets = new Set(knownCompanionPresets.map((item) => item.base));
    if (/^\/panel(?:\/|$)/.test(location.pathname) && /^https?:$/.test(location.protocol)) {
      targets.add(location.origin);
    }
    await Promise.all([...targets].map(async (base) => {
      try {
        const data = await request(base, '/state', undefined, { timeoutMs: 1400 });
        if (data && data.character_id) {
          registerCompanion(data.character_id, data.display_name || data.character_id, base, true);
        }
      } catch {
        // Offline sibling instance is ignored.
      }
    }));
    renderCompanionOptions();
  }

  function candidates({ preferCharacterMap = false } = {}) {
    const result = [];
    const cid = characterId();
    const mapped = discoveredCompanions.get(cid);
    const requested = $('engine-url').value.trim();
    const isPanelOrigin = /^\/panel(?:\/|$)/.test(location.pathname) && /^https?:$/.test(location.protocol);
    if (isPanelOrigin && !preferCharacterMap && !requested && !query.get('character_id')) {
      return [location.origin];
    }
    if (preferCharacterMap && mapped?.base) result.push(mapped.base);
    if (requested) {
      try { result.push(normalizeBase(requested)); }
      catch (error) { status(`${error.message}；正在尝试自动地址。`, true); }
    }
    if (!preferCharacterMap && mapped?.base) result.push(mapped.base);
    if (isPanelOrigin) result.push(location.origin);
    result.push('', ...knownCompanionPresets.map((item) => item.base));
    return [...new Set(result)];
  }

  function endpoint(base, path) { return `${base || '/api'}${path}`; }

  async function request(base, path, body, { timeoutMs = 4500, allowFailure = false, allowArray = false } = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(endpoint(base, path), {
        method: body === undefined ? 'GET' : 'POST', signal: controller.signal, cache: 'no-store',
        headers: body === undefined ? { Accept: 'application/json' } : { Accept: 'application/json', 'Content-Type': 'application/json' },
        ...(body === undefined ? {} : { body: JSON.stringify(body) })
      });
      if (!response.ok && !allowFailure) throw new Error(`HTTP ${response.status}`);
      if (body !== undefined && response.status === 204) return {};
      const text = await response.text();
      if (body !== undefined && !text.trim()) return {};
      let data;
      try { data = JSON.parse(text); }
      catch (error) {
        if (allowFailure) return { ok: false, error: '接口未返回有效 JSON', raw_response: text.slice(0, 1800) };
        throw error;
      }
      if (!data || typeof data !== 'object' || (!allowArray && Array.isArray(data))) throw new Error('引擎没有返回有效 JSON 对象');
      if (allowFailure && !response.ok) return { ...data, ok: false, error: data.error || data.message || `HTTP ${response.status}` };
      if (!allowFailure && (data.success === false || data.ok === false || data.error)) throw new Error(String(data.error || data.message || '引擎拒绝了本次操作'));
      return data;
    } finally { clearTimeout(timeout); }
  }

  function resetDrafts() {
    closeMemoryEditor();
    logLimit = 10; logExpandState.clear(); trendHoverIndex = -1;
    settingsDirty = false; baselineDirty = false; baselineSignature = '';
    judgeProviderDirty = false; providers = []; providerRequest++; providersLoading = false;
    $('refresh-providers').disabled = false;
    renderProviderOptions();
    $('judge-test-result').replaceChildren(make('p', 'hint', '尚未检测。本次仅作试测，未改动真实情绪与记忆。'));
    $('settings-dirty').textContent = ''; $('baseline-dirty').textContent = '';
  }

  function showDemo(message) {
    state = demoState(); demo = true; connectedBase = null;
    providers = []; providerRequest++; providersLoading = false;
    $('refresh-providers').disabled = false;
    renderProviderOptions();
    $('judge-provider-status').textContent = '离线静态示例无法读取真实模型列表，可试填 ID。';
    $('demo-mode').checked = true;
    $('source-badge').textContent = 'Preview Demo · 离线';
    $('source-badge').classList.add('warning');
    $('connection-detail').textContent = message;
    render();
  }

  async function refresh({ quiet = false } = {}) {
    if (loading || busy || explicitDemo) return;
    const token = revision;
    const cid = characterId();
    const sid = $('speaker').value;
    loading = true;
    $('refresh').disabled = true;
    if (!quiet) $('source-badge').textContent = '正在连接…';
    const errors = [];
    try {
      const candidateBases = candidates({ preferCharacterMap: userPickedCharacter });
      const applyLive = (data, base) => {
        state = data; demo = false; connectedBase = base;
        registerCompanion(data.character_id, data.display_name || data.character_id, base, true);
        $('demo-mode').checked = false;
        $('source-badge').textContent = '在线 · 已连接';
        $('source-badge').classList.remove('warning');
        $('connection-detail').textContent = `当前接口：${endpoint(base, '/state')} · 每 15 秒刷新 · 城市作息为只读信息`;
        render();
        void refreshProviders();
        if (!quiet) status('状态已更新。');
      };

      // Pass 1：按选定 character_id 查找匹配的本地/指定实例。
      for (const base of candidateBases) {
        if (token !== revision) return;
        try {
          const params = new URLSearchParams({ character_id: cid, speaker_id: sid });
          const data = await request(base, `/state?${params}`);
          if (!Array.isArray(data.axes_meta) || typeof data.enabled !== 'boolean' || !data.character_id || String(data.character_id) !== cid) {
            throw new Error('状态结构或角色 ID 不符合契约');
          }
          if (token !== revision) return;
          applyLive(data, base);
          return;
        } catch (error) {
          errors.push(`${base || '同源 /api'}：${error.name === 'AbortError' ? '请求超时' : error.message}`);
        }
      }

      // Pass 2：首次打开或打开单角色 /panel/ 端口时，若未显式指定角色，自动吸附该端口实际托管的角色。
      if (!userPickedCharacter && !query.get('character_id')) {
        const autoBases = [];
        const requested = $('engine-url').value.trim();
        if (requested) {
          try { autoBases.push(normalizeBase(requested)); } catch { /* 已在 Pass 1 提示 */ }
        }
        if (/^\/panel(?:\/|$)/.test(location.pathname) && /^https?:$/.test(location.protocol)) autoBases.push(location.origin);
        autoBases.push('', 'http://127.0.0.1:8766');
        for (const base of [...new Set(autoBases)]) {
          if (token !== revision) return;
          try {
            const fallbackParams = new URLSearchParams();
            if (sid) fallbackParams.set('speaker_id', sid);
            const qStr = fallbackParams.toString();
            const data = await request(base, qStr ? `/state?${qStr}` : '/state');
            if (!Array.isArray(data.axes_meta) || typeof data.enabled !== 'boolean' || !data.character_id) {
              throw new Error('状态结构或角色 ID 不符合契约');
            }
            if (token !== revision) return;
            $('character').value = String(data.character_id);
            storage.set('character', String(data.character_id));
            applyLive(data, base);
            return;
          } catch {
            // Pass 1 已收集核心错误信息。
          }
        }
      }

      if (token !== revision) return;
      showDemo(`连接失败，已展示完整静态示例，不代表真实状态。${errors.join('；')}。跨域直连需后端允许 CORS，HTTPS 页面可能阻止 HTTP 直连。`);
      if (!quiet) status('当前为离线示例，可浏览全部功能；保存和操作不会写入后端。', true);
    } finally {
      loading = false; $('refresh').disabled = false;
      if (token !== revision && !explicitDemo) void refresh();
    }
  }

  // POST 不进行地址 fallback：响应丢失时不能确定是否已执行，避免重复操作。
  async function mutate(path, payload, message, onSuccess) {
    if (demo || connectedBase === null || explicitDemo) {
      status('离线 Preview Demo：这只是静态示例，本次操作未保存、未发送。取消勾选离线模式或点击刷新以连接真实引擎。', true);
      return;
    }
    if (busy || loading) { status('正在处理请求，请稍候再操作。'); return; }
    busy = true;
    document.querySelectorAll('button[type="submit"], #enabled-toggle, #calm, #unlock-trust, [data-mutation]').forEach((node) => { node.disabled = true; });
    const base = connectedBase;
    const token = revision;
    let succeeded = false;
    try {
      await request(base, path, { character_id: state.character_id, ...payload });
      succeeded = true;
      if (token === revision && onSuccess) onSuccess();
      status(message);
    } catch (error) {
      status(`操作未能确认：${error.name === 'AbortError' ? '请求超时' : error.message}。请先刷新核实结果，再决定是否重试。`, true);
    } finally {
      busy = false;
      document.querySelectorAll('button[type="submit"], #enabled-toggle, #calm, #unlock-trust, [data-mutation]').forEach((node) => { node.disabled = false; });
    }
    if (succeeded && token === revision) await refresh({ quiet: true });
  }

  function axisName(axis) {
    return ({ hurt: '委屈［被压着］', anger: '生气［往外顶］' })[axis.key] || axis.label || axis.key;
  }

  // 六轴主副标题：如「委屈［被压着］」拆成 主标题「委屈」+ 副标题「被压着」。
  function axisDisplayName(axis) {
    const label = String(axis.label || axis.key || '');
    const bracket = label.match(/^(.+?)[［\[](.*?)[］\]]$/);
    if (bracket) return { main: bracket[1], sub: bracket[2] };
    const high = axis.high_label || '';
    const low = axis.low_label || '';
    if (axis.kind === 'bipolar') return { main: high || label, sub: low ? `对侧 ${low}` : '' };
    return { main: label, sub: low && high ? `${low} ↔ ${high}` : '' };
  }

  function renderAxes() {
    const fragment = document.createDocumentFragment();
    for (const axis of list(state.axes_meta)) {
      const bipolar = axis.kind === 'bipolar';
      const low = num(axis.min_value, 0);
      const high = num(axis.max_value, 100);
      const span = Math.max(1, high - low);
      const percent = (value) => (clamp(value, low, high) - low) / span * 100;
      const baseline = percent(axis.baseline);
      const current = percent(axis.value);
      const delta = num(axis.value) - num(axis.baseline);
      const row = make('div', `axis-row${bipolar ? ' bipolar' : ''}`);
      const head = make('div', 'axis-head');
      const name = axisDisplayName(axis);
      const nameBox = make('div', 'axis-name');
      nameBox.append(make('strong', '', name.main));
      if (name.sub) nameBox.append(make('span', 'axis-sub', name.sub));
      const figures = make('div', 'axis-figures');
      let badgeClass = 'near';
      let badgeText = '接近基准';
      if (Math.abs(delta) >= 1) {
        badgeClass = delta > 0 ? 'up' : 'down';
        badgeText = delta > 0 ? `+${fmt(delta)}` : `−${fmt(Math.abs(delta))}`;
      }
      const badge = make('span', `delta-badge ${badgeClass}`, badgeText);
      badge.title = `当前 ${fmt(axis.value)} · 基准 ${fmt(axis.baseline)}`;
      figures.append(badge, make('span', 'axis-values', `当前 ${fmt(axis.value)} · 基准 ${fmt(axis.baseline)}`));
      head.append(nameBox, figures);
      const track = make('div', 'axis-track');
      track.setAttribute('aria-hidden', 'true');
      const fill = make('span', 'axis-fill');
      fill.style.left = `${bipolar ? Math.min(baseline, current) : 0}%`;
      fill.style.width = `${bipolar ? Math.abs(current - baseline) : current}%`;
      const marker = make('span', 'axis-marker'); marker.style.left = `${baseline}%`;
      const dot = make('span', 'axis-dot'); dot.style.left = `${current}%`;
      track.append(fill, marker, dot);
      const ends = make('div', 'axis-ends');
      ends.append(
        make('span', '', `${axis.low_label || (bipolar ? '低' : '无')} ${fmt(low)}`),
        make('span', '', `${axis.high_label || '高'} ${fmt(high)}`)
      );
      row.append(head, track, ends);
      fragment.append(row);
    }
    if (!fragment.childNodes.length) fragment.append(make('p', 'empty-state', '暂时没有情绪轴数据。'));
    $('axes').replaceChildren(fragment);
  }

  function actionButton(text, handler, danger = false) {
    const button = make('button', danger ? 'danger' : '', text);
    button.type = 'button'; button.dataset.mutation = 'true'; button.disabled = busy;
    button.addEventListener('click', handler);
    return button;
  }

  function unlock(sid) {
    if (!sid) { status('请先选择一位说话人，或点击信任卡片中的单点解锁。', true); return; }
    void mutate('/actions/unlock_trust', { speaker_id: sid }, '已解除该说话人的信任停跌锁。');
  }

  function renderSpeakers() {
    const fragment = document.createDocumentFragment();
    const selection = $('speaker').value;
    const options = [make('option', '', '所有说话人')]; options[0].value = '';
    for (const speaker of list(state.speakers)) {
      const id = String(speaker.speaker_id ?? '');
      const option = make('option', '', speaker.speaker_name || id); option.value = id; options.push(option);
      const row = make('article', 'speaker-row');
      const heading = make('div', 'section-heading');
      heading.append(make('strong', '', speaker.speaker_name || id), make('span', 'pill', `信任 ${fmt(speaker.trust)}`));
      row.append(heading, make('p', 'hint', `安全锁底线 ${fmt(speaker.trust_floor)} · 回归基准 ${fmt(speaker.baseline)} · 连续负向 ${fmt(speaker.negative_streak)} 次`));
      if (speaker.drop_locked) {
        const actions = make('div', 'button-row');
        actions.append(make('span', 'pill locked', '停跌锁已触发'), actionButton('为此人解锁', () => unlock(id)));
        row.append(actions);
      }
      fragment.append(row);
    }
    if (!fragment.childNodes.length) fragment.append(make('p', 'empty-state', '尚无说话人的信任记录。'));
    $('speakers').replaceChildren(fragment);
    $('speaker').replaceChildren(...options);
    if (options.some((option) => option.value === selection)) $('speaker').value = selection;
  }

  const errorNames = { timeout: '超时', network: '网络异常', empty: '空回复', invalid_json: '格式错误', provider: '接口失败', missing_provider: '未配置模型' };
  const periodLabels = { '1h': '近 1 小时', '24h': '近 24 小时', '7d': '近 7 天' };
  let period = '24h';
  const elapsed = (value) => (num(value) / 1000).toFixed(1) + ' 秒';

  function renderHealth() {
    const health = state.judge_health;
    const q = state.queue_status;
    const last = [...list(state.judge_logs)].reverse().find((x) => x.judge_model);
    const short = (x) => String(x).split('/').pop();
    $('health-models').textContent = '主用 ' + short(state.settings?.judge_provider_id || '对话模型') + '  ·  备用 ' + short(state.settings?.judge_fallback_id || '未设置') + '  ·  最近调用 ' + (last ? short(last.judge_model) : '暂无记录');
    $('health-queue').textContent = q ? '待判 ' + num(q.pending_messages) + ' 条' : '等待接入';
    const details = $('health-details');
    details.replaceChildren();
    $('health-periods').replaceChildren();
    $('health-foot').textContent = '';
    if (!health) {
      $('health-summary').textContent = demo ? '示例模式不计入统计' : '暂无健康统计';
      details.append(make('p', 'hint', demo ? '示例模式不计入统计' : '当前引擎未提供健康统计'));
      return;
    }
    for (const [key, label] of [['1h', '近 1 小时'], ['24h', '近 24 小时'], ['7d', '近 7 天']]) {
      const b = health[key] || {};
      const n = num(b.total);
      const pct = n ? 100 * num(b.ok) / n : 0;
      const btn = make('button', 'health-period');
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(period === key));
      btn.append(make('span', '', label), make('strong', '', n ? pct.toFixed(1) + '%' : '—'), make('small', '', n ? num(b.ok) + ' / ' + n + ' 批成功' : '暂无判分'));
      const bar = make('progress');
      bar.max = 100;
      bar.value = pct;
      bar.setAttribute('aria-label', label + '判分成功率');
      bar.style.accentColor = pct >= 90 ? '#4d7c63' : pct >= 80 ? '#d49a42' : '#c26a4b';
      btn.append(bar);
      btn.onclick = () => { period = key; renderHealth(); };
      $('health-periods').append(btn);
    }
    const b = health[period] || {};
    const total = num(b.total);
    $('health-summary').textContent = `${periodLabels[period] || period} · ${total ? (100 * num(b.ok) / total).toFixed(1) + '% 成功' : '暂无判分'}`;
    const m = num(b.chat_memory) + num(b.city_memory);
    const item = (key, value) => {
      const el = make('div', 'health-item');
      el.append(make('small', 'subtle', key), make('strong', '', value));
      details.append(el);
    };
    item('平均 / 最长耗时', total ? elapsed(b.avg_ms) + ' / ' + elapsed(b.max_ms) : '—');
    item('本地判分', (num(b.local_rescue)) + ' 批');
    item('备用接管 / 挽救', num(b.fallback) + ' / ' + num(b.rescued) + ' 批');
    item('聊天 / 城市入册', num(b.chat_memory) + ' / ' + num(b.city_memory) + ' 条' + (m ? ' · 聊天 ' + Math.round(num(b.chat_memory) * 100 / m) + '%' : ''));
    const errs = Object.entries(b.errors || {}).map(([k, v]) => (errorNames[k] || k) + ' ' + v).join(' · ');
    const dropped = Object.values(q?.discarded || {}).reduce((a, v) => a + num(v), 0);
    $('health-foot').textContent = '尝试异常（含已挽救） · ' + (errs || '暂无') + ' ｜ 队列累计跳过 ' + dropped + ' 条，含过期 ' + num(q?.discarded?.expired) + ' 条。仅统计升级后的已结算批次，连通检测不计入。';
  }

  // 三段式因果卡：暖米色原话引用 → 参谋理由（最多 3 行，可展开全文）→ 带箭头数值 chip。
  function renderLogs() {
    const fragment = document.createDocumentFragment();
    const logs = [...list(state.judge_logs)].sort((a, b) => num(timeValue(b.at)) - num(timeValue(a.at)));
    const shown = logs.slice(0, logLimit);
    shown.forEach((log, index) => {
      const key = String(log.log_id ?? log.at ?? index);
      const expanded = logExpandState.has(key);
      const item = make('li', 'judge-entry');
      const meta = make('div', 'log-meta');
      const time = make('time', '', timeLabel(log.at));
      if (Number.isFinite(timeValue(log.at))) time.dateTime = new Date(timeValue(log.at)).toISOString();
      meta.append(time, make('strong', '', log.speaker_name || log.speaker_id || '未知说话人'));
      if (log.skipped) meta.append(make('span', 'pill warning', (errorNames[list(log.judge_errors).slice(-1)[0]] || '未完成') + ' · 已跳过'));
      if (log.judge_attempts) meta.append(make('span', 'pill', (log.local_rescue ? '本地判分 · ' : log.fallback_used ? '备用接管 · ' : '') + log.judge_attempts + ' 次 · ' + elapsed(log.judge_latency_ms)));
      if (log.fused_any || list(log.changes).some((change) => change.fused)) meta.append(make('span', 'pill warning', '熔断砍半'));
      const quote = make('blockquote', 'quote', log.trigger_excerpt || '（无原话摘录）');
      const reasonText = String(log.reason || '未提供理由');
      const reasonBlock = make('div', 'reason-block');
      const reason = make('p', `reason${expanded ? '' : ' is-clamped'}`, reasonText);
      reasonBlock.append(reason);
      if (reasonText.length > 54) {
        const more = make('button', 'reason-more', expanded ? '收起' : '展开全文');
        more.type = 'button';
        more.setAttribute('aria-expanded', String(expanded));
        more.addEventListener('click', () => {
          const open = !logExpandState.has(key);
          if (open) logExpandState.add(key); else logExpandState.delete(key);
          reason.classList.toggle('is-clamped', !open);
          more.textContent = open ? '收起' : '展开全文';
          more.setAttribute('aria-expanded', String(open));
        });
        reasonBlock.append(more);
      }
      const changes = make('div', 'change-list');
      for (const change of list(log.changes)) {
        const tier = ({ low: '低', medium: '中', mid: '中', high: '高', '低': '低', '中': '中', '高': '高' })[change.tier] || String(change.tier ?? '未标注');
        const adjustment = change.tier === 'correction' ? '指代纠正' : `${tier}档`;
        const delta = num(change.delta);
        const direction = delta > 0 ? 'up' : delta < 0 ? 'down' : 'flat';
        const arrow = delta > 0 ? '↑' : delta < 0 ? '↓' : '→';
        const sign = delta > 0 ? '+' : delta < 0 ? '−' : '';
        const chip = make('span', `change-chip is-${direction}${change.fused ? ' is-fused' : ''}`);
        chip.title = `${change.label || change.axis} · ${adjustment}${change.fused ? ' · 熔断砍半' : ''}`;
        chip.append(
          make('span', 'chip-axis', change.label || change.axis),
          make('span', 'chip-arrow', arrow),
          make('span', 'chip-delta', `${sign}${fmt(Math.abs(delta))}`),
          make('small', 'chip-tier', adjustment)
        );
        changes.append(chip);
      }
      if (!changes.childNodes.length) changes.append(make('span', 'subtle', '本轮无数值改动'));
      item.append(meta, quote, reasonBlock, changes);
      if (log.corrected) item.append(make('p', 'hint', '后续对话已澄清对象，这次误判已纠正。'));
      fragment.append(item);
    });
    if (!fragment.childNodes.length) fragment.append(make('li', 'empty-state', '还没有判分记录，聊天后会在这里显示原因。'));
    $('judge-logs').replaceChildren(fragment);
    const more = $('judge-more');
    const rest = logs.length - shown.length;
    more.hidden = rest <= 0;
    more.textContent = rest > 0 ? `加载更多（还有 ${rest} 条）` : '';
  }

  // 旧数据缺少 tier 时按寿命推断；永久记忆独立于其他生命周期。
  function memoryTier(memory) {
    if (Object.hasOwn(memoryTiers, memory.tier)) return memory.tier;
    return num(memory.ttl_hours) > 72 ? 'high' : num(memory.ttl_hours) > 24 ? 'mid' : 'low';
  }

  function matchesMemoryFilter(memory, filter) {
    return filter === 'all' || (filter === 'pinned' ? Boolean(memory.pinned) : !memory.pinned && memoryTier(memory) === filter);
  }

  let lifeTagFilter = 'all';

  function filteredMemories() {
    const keyword = $('memory-search').value.trim().toLocaleLowerCase();
    return list(state?.memories).filter((memory) => matchesMemoryFilter(memory, memoryFilter)
      && (lifeTagFilter === 'all' || (memory.life_tag || 'chat') === lifeTagFilter)
      && [memory.summary, memory.reason, memory.emotion_tag, memory.life_tag_label, memory.speaker_name, memory.speaker_id]
        .some((value) => String(value ?? '').toLocaleLowerCase().includes(keyword)));
  }

  function closeMemoryEditor() {
    editingMemoryId = null;
    $('memory-editor').hidden = true;
    $('toggle-add-memory').setAttribute('aria-expanded', 'false');
  }

  function openMemoryEditor(memory = null) {
    if (!state || busy) return;
    editingMemoryId = memory?.memory_id ?? null;
    $('memory-editor-title').textContent = memory ? '编辑记忆' : '新增记忆';
    $('memory-speaker').value = memory?.speaker_id || memory?.speaker_name || $('speaker').value || 'default';
    const options = list(state.speakers).map((speaker) => {
      const option = make('option', '', speaker.speaker_name || speaker.speaker_id);
      option.value = String(speaker.speaker_id || 'default');
      return option;
    });
    $('memory-speaker-options').replaceChildren(...options);
    // 旧情绪标签也保留原值，避免编辑摘要时悄悄改写标签。
    const emotions = ['愉悦', '安心', '低落', '烦躁', '委屈', '生气', '疲惫', '倾诉'];
    if (memory?.emotion_tag && !emotions.includes(memory.emotion_tag)) emotions.push(memory.emotion_tag);
    $('memory-emotion').replaceChildren(...emotions.map((emotion) => { const option = make('option', '', emotion); option.value = emotion; return option; }));
    $('memory-emotion').value = memory?.emotion_tag || '愉悦';
    $('memory-tier').value = memory ? memoryTier(memory) : 'low';
    $('memory-summary').value = memory?.summary || '';
    $('memory-reason').value = memory?.reason || '';
    $('memory-pinned').checked = Boolean(memory?.pinned);
    $('memory-editor').hidden = false;
    $('toggle-add-memory').setAttribute('aria-expanded', 'true');
    $('memory-summary').focus();
  }

  // 白名单导出记忆数据，不携带引擎设置、临时 UI 属性或额外后端字段。
  function cleanMemory(memory) {
    const result = {};
    for (const key of ['memory_id', 'speaker_id', 'speaker_name', 'emotion_tag', 'summary', 'reason', 'retention_reason']) {
      if (memory[key] !== undefined && memory[key] !== null) result[key] = String(memory[key]);
    }
    result.tier = memoryTier(memory);
    result.pinned = Boolean(memory.pinned);
    if (Number.isFinite(timeValue(memory.created_at))) result.created_at = new Date(timeValue(memory.created_at)).toISOString();
    for (const key of ['strength', 'remaining_hours', 'ttl_hours', 'recall_count']) {
      if (memory[key] !== undefined && memory[key] !== null && Number.isFinite(Number(memory[key]))) result[key] = Number(memory[key]);
    }
    return result;
  }

  function exportMemories() {
    const memories = filteredMemories().map(cleanMemory);
    const url = URL.createObjectURL(new Blob([JSON.stringify(memories, null, 2)], { type: 'application/json;charset=utf-8' }));
    const link = make('a');
    link.href = url; link.download = `emotion-memories-${new Date().toISOString().slice(0, 10)}.json`;
    try { document.body.append(link); link.click(); }
    finally { link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000); }
    status(`已导出当前筛选的 ${memories.length} 条${demo ? '离线示例' : ''}记忆。`);
  }

  let showAllEvents = false;
  function foldCityRows(rows) {
    const groups = [];
    const seen = new Map();
  
    for (const row of rows) {
      const canFold =
        row.speaker_id === '__city_life__' &&
        !row.pinned &&
        typeof row.note === 'string';
  
      const normalizedNote = canFold ? row.note.replace(/\s+/g, ' ').trim() : '';
      const key = canFold
        ? JSON.stringify([normalizedNote, row.axis, row.direction, row.life_tag])
        : null;
  
      if (normalizedNote && seen.has(key)) {
        const group = seen.get(key);
        group.others.push(row);
        group.firstAt = row.created_at;
      } else {
        const group = { head: row, others: [], firstAt: row.created_at };
        groups.push(group);
        if (normalizedNote) seen.set(key, group);
      }
    }
  
    return groups;
  }

  function renderIntake() {
    const el = $('memory-intake');
    const stats = state?.memory_intake;
    if (!el) return;
    el.hidden = !stats?.city || !stats?.other;
    if (el.hidden) return;
    const {city, other} = stats;
    el.querySelector('summary').textContent =
      '最近 ' + (other.total + city.total) + ' 次判断 · 关联记忆　对话等 ' +
      other.linked + '/' + other.total + '　城市 ' + city.linked + '/' + city.total;
    el.querySelector('p').textContent = '对话等来源中，跳过 ' + other.skipped +
      ' 次，无明显变化 ' + other.no_change + ' 次，有变化但未关联 ' + other.unlinked +
      ' 次。关联包括已有记忆。普通记忆为 24 小时，有明确偏好或约定的有效对话可保留 72 小时。';
  }

  // 记忆卡瘦身为三层：摘要 → 一行元信息 → 生命力进度条；起因/唤回次数/保留理由收进「详情」。
  function renderMemories() {
    renderIntake();
    const fragment = document.createDocumentFragment();
    const allMemories = list(state.memories);
    const avail = list(state?.available_life_tags);
    if (lifeTagFilter !== 'all' && !avail.some((t) => t && t.tag === lifeTagFilter)) {
      lifeTagFilter = 'all';
    }
    const memories = filteredMemories();
    $('memory-count').textContent = `${memories.length} / ${allMemories.length} 条`;
    $('export-memories').title = '导出当前筛选和搜索结果';
    for (const button of $('memory-filters').children) {
      const key = button.dataset.filter;
      const entry = key && memoryFilters.find(([filter]) => filter === key);
      if (!entry) continue;
      button.textContent = `${entry[1]} · ${allMemories.filter((memory) => matchesMemoryFilter(memory, key)).length}`;
      button.setAttribute('aria-pressed', String(key === memoryFilter));
    }
    // 来源筛选与生命周期筛选共用同一排，统一鼠尾草绿色系。
    let tagBar = $('memory-life-tags');
    if (!tagBar && $('memory-filters')) {
      tagBar = make('div', 'life-tag-chips');
      tagBar.id = 'memory-life-tags';
      $('memory-filters').append(tagBar);
    }
    if (tagBar) {
      if (avail.length > 1) {
        tagBar.hidden = false;
        const chips = [
          make('button', `chip-btn${lifeTagFilter === 'all' ? ' is-active' : ''}`, `全部来源 · ${allMemories.length}`),
          ...avail.map((t) => {
            const b = make('button', `chip-btn${lifeTagFilter === t.tag ? ' is-active' : ''}`, `${t.icon || ''} ${t.label} · ${t.count}`);
            b.type = 'button';
            b.onclick = () => { lifeTagFilter = t.tag; renderMemories(); };
            return b;
          }),
        ];
        chips[0].type = 'button';
        chips[0].onclick = () => { lifeTagFilter = 'all'; renderMemories(); };
        tagBar.replaceChildren(...chips);
      } else {
        lifeTagFilter = 'all';
        tagBar.hidden = true;
        tagBar.replaceChildren();
      }
    }
    const ordered = [...memories].sort((a, b) => (timeValue(b.created_at) || 0) - (timeValue(a.created_at) || 0));
    const folded = foldCityRows(ordered);
    const toggle = $('unfold-city');
    if (toggle) {
      const hiddenCount = ordered.length - folded.length;
      toggle.hidden = hiddenCount === 0;
      toggle.setAttribute('aria-pressed', String(showAllEvents));
      toggle.textContent = showAllEvents ? '折叠重复经历' : '展开重复经历（' + hiddenCount + '）';
      toggle.onclick = () => { showAllEvents = !showAllEvents; renderMemories(); };
    }
    const display = showAllEvents ? ordered.map(head => ({head, others: []})) : folded;
    for (const {head: memory, others, firstAt} of display) {
      const tier = memoryTiers[memoryTier(memory)];
      const card = make('article', `memory-card${memory.pinned ? ' is-pinned' : ''}`);
      const head = make('div', 'memory-head');
      head.append(make('p', 'memory-summary', memory.summary || '（无摘要）'));
      if (memory.pinned) {
        const bookmark = make('span', 'memory-bookmark', '🔖');
        bookmark.setAttribute('aria-label', '永久珍藏');
        bookmark.title = '永久珍藏';
        head.append(bookmark);
      }
      const meta = make('div', 'memory-meta-line');
      meta.append(
        make('span', '', memory.speaker_name || memory.speaker_id || '未知说话人'),
        make('span', 'sep', '·'),
        make('span', '', timeLabel(memory.created_at)),
        make('span', 'tag tag-emotion', memory.emotion_tag || '未分类')
      );
      if (memory.life_tag && memory.life_tag !== 'chat' && memory.life_tag_label) {
        meta.append(make('span', 'tag tag-life', `${memory.life_tag_icon || ''} ${memory.life_tag_label}`.trim()));
      }
      if (!memory.pinned) meta.append(make('span', 'tag tag-tier', tier.label));
      if (others.length) meta.append(make('span', 'tag tag-group', '同类经历 ×' + (others.length + 1)));
      const percent = memory.pinned ? 100 : clamp(memory.strength, 0, 100);
      const life = make('div', 'life-block');
      const lifeHead = make('div', 'life-head');
      const lifeLabel = make('span');
      lifeLabel.append('生命力 ', make('strong', '', memory.pinned ? '永久' : `${Math.round(percent)}%`));
      const remain = memory.pinned ? '不会自动淡忘' : `还剩 ${num(memory.remaining_hours).toFixed(1)}h${percent < 25 ? ' · 快淡忘了' : ''}`;
      lifeHead.append(lifeLabel, make('span', '', remain));
      const strength = make('div', 'strength-track');
      strength.setAttribute('aria-hidden', 'true');
      const fill = make('div', `strength-fill ${memory.pinned ? 'pinned' : percent >= 60 ? 'healthy' : percent >= 25 ? 'fading' : 'critical'}`);
      fill.style.width = `${percent}%`;
      strength.append(fill);
      life.append(lifeHead, strength);
      const retention = memory.retention_reason || `${memory.pinned ? '永久珍藏 · 不会自动淡忘' : `${tier.label} · 共 ${fmt(num(memory.ttl_hours, tier.hours))}h`} · 已唤回 ${fmt(num(memory.recall_count))} 次`;
      const more = make('details', 'memory-more');
      more.append(make('summary', '', '详情'));
      const moreBody = make('div', 'memory-more-body');
      moreBody.append(
        make('p', '', `起因：${memory.reason || '未记录'}`),
        make('p', '', `已唤回 ${fmt(num(memory.recall_count))} 次 · 当前强度 ${fmt(memory.strength)} / 100 · 共 ${fmt(num(memory.ttl_hours, tier.hours))}h`),
        make('p', 'retention-reason', `保留理由：${retention}`)
      );
      if (others.length) moreBody.append(make('p', '', '本组最早 ' + timeLabel(firstAt) + ' · 操作只影响最新一条，展开后可逐条查看。'));
      more.append(moreBody);
      const actions = make('div', 'button-row');
      const pinButton = actionButton(memory.pinned ? '取消永久' : '锁死永久记住', () => { void mutate('/memory/pin', { memory_id: memory.memory_id, pinned: !memory.pinned }, memory.pinned ? '已取消永久锁定。' : '已将这条记忆永久锁定。'); });
      if (memory.pinned) pinButton.classList.add('pin-btn', 'is-pinned');
      const forgetButton = actionButton('淡忘', () => { if (demo || window.confirm('确定淡忘这条记忆吗？此操作可能无法撤回。')) void mutate('/memory/forget', { memory_id: memory.memory_id }, '已淡忘这条记忆。'); });
      forgetButton.classList.add('forget-btn');
      actions.append(actionButton('编辑', () => openMemoryEditor(memory)), pinButton, forgetButton);
      card.append(head, meta, life, more, actions);
      fragment.append(card);
    }
    if (!memories.length) fragment.append(make('p', 'empty-state', allMemories.length ? '没有匹配的记忆，试试其他生命周期或关键词。' : '还没有情绪记忆，值得记住的瞬间会慢慢积累。'));
    $('memories').replaceChildren(fragment);
  }

  // 每次从当前记忆重算，避免旧版接口或局部概览留下过期的兜底数字。
  function computeMemoryOverview() {
    const memories = list(state?.memories);
    const speakers = list(state?.speakers);
    const groups = new Map(); const emotions = new Map();
    const buckets = strengthLabels.map((label) => ({ label, count: 0 }));
    let pinned = 0; let expiring = 0; let recalls = 0;
    for (const memory of memories) {
      const known = speakers.find((speaker) => memory.speaker_id
        ? String(speaker.speaker_id) === String(memory.speaker_id)
        : speaker.speaker_name === memory.speaker_name);
      const sameSpeaker = !memory.speaker_id && memory.speaker_name
        ? memories.find((item) => item.speaker_id && item.speaker_name === memory.speaker_name) : null;
      const id = String(memory.speaker_id || known?.speaker_id || sameSpeaker?.speaker_id || memory.speaker_name || 'unknown');
      if (!groups.has(id)) groups.set(id, { speaker_id: id, speaker_name: memory.speaker_name || known?.speaker_name || id, total: 0, pinned_count: 0 });
      const group = groups.get(id); group.total++;
      if (memory.pinned) { pinned++; group.pinned_count++; }
      else if (memory.remaining_hours !== undefined && memory.remaining_hours !== null
        && Number.isFinite(Number(memory.remaining_hours)) && num(memory.remaining_hours) >= 0 && num(memory.remaining_hours) <= 24) expiring++;
      recalls += Math.max(0, num(memory.recall_count));
      const strength = memory.pinned ? 100 : clamp(memory.strength, 0, 100);
      buckets[4 - Math.min(4, Math.floor(strength / 20))].count++;
      const tag = String(memory.emotion_tag || '未分类');
      emotions.set(tag, (emotions.get(tag) || 0) + 1);
    }
    return { total: memories.length, pinned_count: pinned, expiring_soon_count: expiring, total_recalls: recalls,
      speaker_count: groups.size, strength_buckets: buckets,
      emotion_distribution: [...emotions].map(([tag, count]) => ({ tag, count })), speaker_distribution: [...groups.values()] };
  }

  function overviewCount(value, fallback = 0) {
    return value !== '' && value !== null && value !== undefined && Number.isFinite(Number(value)) && Number(value) >= 0 ? Number(value) : fallback;
  }

  function overviewBar(label, count, max, detail) {
    const row = make('div', 'overview-bar');
    const track = make('div', 'overview-bar-track');
    const fill = make('div', 'overview-bar-fill'); fill.style.width = `${max > 0 ? clamp(count / max * 100, 0, 100) : 0}%`;
    track.setAttribute('aria-hidden', 'true'); track.append(fill);
    row.append(make('span', 'overview-bar-label', label), track, make('span', 'overview-bar-count', detail ?? fmt(count)));
    return row;
  }

  function renderMemoryOverview() {
    const fallback = computeMemoryOverview();
    const overview = state.memory_overview || {};
    const kpis = [['total', '总记忆'], ['pinned_count', '永久珍藏'], ['expiring_soon_count', '快淡忘 (≤24h)'], ['total_recalls', '累计唤回'], ['speaker_count', '涉及说话人']];
    $('memory-overview-kpis').replaceChildren(...kpis.map(([key, label]) => {
      const card = make('div', 'overview-kpi'); card.append(make('span', '', label), make('strong', '', fmt(overviewCount(overview[key], fallback[key])))); return card;
    }));
    const source = overview.strength_buckets;
    const buckets = fallback.strength_buckets.map((bucket, index) => {
      const key = bucket.label.replace('–', '-').replace('%', '');
      const entry = Array.isArray(source) ? source.find((item) => String(item?.label ?? item?.range ?? '').replace('–', '-').replace('%', '') === key)
        ?? (source[index]?.label === undefined && source[index]?.range === undefined ? source[index] : undefined)
        : source?.[bucket.label] ?? source?.[key] ?? source?.[`${key}%`];
      return { ...bucket, count: overviewCount(entry?.count ?? entry, bucket.count) };
    });
    const maxStrength = Math.max(0, ...buckets.map((bucket) => bucket.count));
    $('overview-strength').replaceChildren(...buckets.map((bucket) => overviewBar(bucket.label, bucket.count, maxStrength)));
    const emotions = (Array.isArray(overview.emotion_distribution) ? overview.emotion_distribution : fallback.emotion_distribution).map((entry) => ({
      ...entry, count: overviewCount(entry.count, fallback.emotion_distribution.find((item) => item.tag === entry.tag)?.count)
    }));
    const maxEmotion = Math.max(0, ...emotions.map((entry) => overviewCount(entry.count)));
    $('overview-emotions').replaceChildren(...(emotions.length ? emotions.map((entry) => overviewBar(entry.tag || '未分类', overviewCount(entry.count), maxEmotion)) : [make('p', 'empty-state', '还没有情绪标签，记下新瞬间后会在这里显示。')]));
    const speakers = Array.isArray(overview.speaker_distribution) ? overview.speaker_distribution : fallback.speaker_distribution;
    const maxSpeaker = Math.max(0, ...speakers.map((entry) => overviewCount(entry.total ?? entry.count)));
    $('overview-speakers').replaceChildren(...(speakers.length ? speakers.map((entry) => {
      const local = fallback.speaker_distribution.find((item) => item.speaker_id === entry.speaker_id || item.speaker_name === entry.speaker_name);
      const total = overviewCount(entry.total ?? entry.count, local?.total);
      const pinned = overviewCount(entry.pinned_count, local?.pinned_count);
      const row = make('div', 'overview-speaker');
      row.append(overviewBar(entry.speaker_name || entry.speaker_id || '未知说话人', total, Math.max(maxSpeaker, total), `${fmt(total)} 条 · 永久 ${fmt(pinned)} 条`)); return row;
    }) : [make('p', 'empty-state', '暂无涉及的说话人，记忆会慢慢积累。')]));
  }

  function syncProviderSelection() {
    const id = $('judge-provider-id').value.trim();
    $('judge-provider-select').value = providers.some((provider) => String(provider.id) === id) ? id : '';
  }

  function renderProviderOptions() {
    $('fallback-list').replaceChildren(...providers.map(p=>new Option(String(p.model || p.id),String(p.id))));
    const empty = make('option', '', '留空（复用当前主对话模型）'); empty.value = '';
    $('judge-provider-select').replaceChildren(empty, ...providers.map((provider) => {
      const option = make('option', '', `${provider.id} (${provider.model || '模型未标注'})`); option.value = String(provider.id); return option;
    }));
    syncProviderSelection();
  }

  function guideKey() { return 'guide:'+connectedBase+':'+state?.character_id; }
  function updateGuide(unavailable = false) {
    const configured = String(state?.settings?.judge_provider_id || '').trim();
    const missing = configured && !providers.some(p=>String(p.id)===configured);
    const note = unavailable ? '暂时无法读取模型列表，请检查连接。' :
      !providers.length ? '没有找到可用的判分模型。' :
      missing ? '当前指定的模型不在可选列表，请核对。' :
      !configured ? '正在复用对话模型。也可以为情绪判分单独指定模型。' : '';
    $('guide-note').textContent = note;
    $('judge-guide').hidden = demo || !note || (!missing && !unavailable && providers.length > 0 && storage.get(guideKey()) === 'later');
  }
  $('guide-config').onclick = () => {
    selectTab(2);
    requestAnimationFrame(() => {
      $('judge-probe-card').scrollIntoView({ behavior: 'smooth', block: 'start' });
      $('judge-provider-select').focus({ preventScroll: true });
    });
  };
  $('guide-later').onclick = () => { storage.set(guideKey(),'later'); $('judge-guide').hidden = true; };
  async function refreshProviders() {
    if (demo || explicitDemo || connectedBase === null) {
      $('judge-provider-status').textContent = '离线静态示例无法联网读取模型列表，可直接试填 ID。'; return;
    }
    if (providersLoading || busy) return;
    const base = connectedBase; const token = revision; const sequence = ++providerRequest;
    providersLoading = true; $('refresh-providers').disabled = true;
    try {
      const data = await request(base, '/providers', undefined, { allowArray: true });
      if (token !== revision || sequence !== providerRequest || demo || base !== connectedBase) return;
      providers = list(Array.isArray(data) ? data : data.providers).filter((provider) => provider && provider.id !== undefined && provider.id !== null && String(provider.id));
      renderProviderOptions(); updateGuide();
      $('judge-provider-status').textContent = `已读取 ${providers.length} 个模型；也可手填其他 Provider ID。`;
    } catch {
      if (token === revision && sequence === providerRequest) updateGuide(true);
      if (token === revision && sequence === providerRequest) $('judge-provider-status').textContent = '暂未获取模型列表（旧版接口可能不支持），仍可手填 ID 后导入或检测。';
    } finally {
      if (sequence === providerRequest) { providersLoading = false; $('refresh-providers').disabled = false; }
    }
  }

  function renderJudgeResult(data, example = false) {
    const passed = !example && (data.ok === true || data.success === true) && !data.error && data.json_valid !== false;
    const parsed = data.parsed || data.result || data;
    const heading = make('div', 'section-heading');
    heading.append(make('span', `pill ${example ? 'warning' : passed ? 'probe-pass' : 'probe-fail'}`, example ? '离线 Demo · 结果示例' : passed ? '检测通过 · JSON 合规' : '检测失败'), make('span', 'subtle', `耗时 ${fmt(data.latency_ms)} ms`));
    const nodes = [heading, make('p', '', `命中模型 ID：${data.provider_id || data.model_id || '未返回（留空时复用主对话模型）'}`)];
    const display = (value) => typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    for (const [key, label] of [['deltas', '判分 deltas'], ['reason', '理由 reason'], ['memory_note', '记忆备注 memory_note'], ['soothing', '安抚 soothing']]) {
      if (parsed[key] !== undefined) nodes.push(make('strong', '', label), make('pre', '', display(parsed[key])));
    }
    if (data.error || (!passed && !example)) nodes.push(make('p', 'reason', `错误：${display(data.error || data.message || '模型未通过 JSON 合规检测')}`));
    const raw = data.raw_preview ?? data.raw_response ?? data.raw ?? data.raw_text ?? data.raw_excerpt;
    if (raw !== undefined && raw !== null && String(raw) !== '') nodes.push(make('strong', '', '原始返回摘要'), make('pre', '', display(raw).slice(0, 1800)));
    if (example) nodes.push(make('p', 'hint', '静态示例无法联网调用真实模型。以下字段仅说明成功响应的展示方式，耗时和判分均非真实检测结果。'));
    nodes.push(make('p', 'hint', '本次仅作试测，未改动真实情绪与记忆。'));
    $('judge-test-result').replaceChildren(...nodes);
  }

  async function runJudgeTest() {
    if (busy || loading) { status('正在处理请求，请稍候再操作。'); return; }
    if (demo || explicitDemo || connectedBase === null) {
      renderJudgeResult({ provider_id: '示例模型（未调用）', parsed: { deltas: { valence: 3, calmness: 2 }, reason: '被惦记与照顾带来安心（示例）。', memory_note: '雨天收到热可可（示例）。', soothing: true } }, true); return;
    }
    const sample = $('test-judge-sample').value.trim();
    if (!sample) { status('请先填写试测例句。', true); return; }
    const token = revision; const base = connectedBase;
    busy = true;
    const controls = [...document.querySelectorAll('button[type="submit"], #enabled-toggle, #calm, #unlock-trust, [data-mutation]')];
    const disabled = controls.map((node) => node.disabled); controls.forEach((node) => { node.disabled = true; });
    $('judge-test-result').replaceChildren(make('p', 'hint', '正在检测小模型判分，请稍候（最多 60 秒，不自动重试）…'));
    try {
      const data = await request(base, '/actions/test_judge', { character_id: state.character_id, provider_id: $('judge-provider-id').value.trim(), sample_text: sample }, { timeoutMs: 60000, allowFailure: true });
      if (token === revision) renderJudgeResult(data);
    } catch (error) {
      const msg = error.name === 'AbortError'
        ? '请求超时；本次未自动重试。'
        : error.message === 'Failed to fetch'
          ? '请求未到达引擎（Failed to fetch）：请确认目标实例已重载且端口服务正在运行，或改用 http://127.0.0.1:8766/panel/ 打开。'
          : error.message;
      if (token === revision) renderJudgeResult({ ok: false, provider_id: $('judge-provider-id').value.trim(), error: msg });
    } finally {
      busy = false; controls.forEach((node, index) => { node.disabled = disabled[index]; });
    }
  }

  function renderBaselines() {
    const axes = list(state.axes_meta);
    const signature = JSON.stringify(axes.map((axis) => [axis.key, axis.min_base, axis.max_base]));
    if (baselineDirty && signature === baselineSignature) return;
    if (baselineDirty) { baselineDirty = false; $('baseline-dirty').textContent = '安全范围已更新，请重新调整。'; }
    baselineSignature = signature;
    baselineInputs = [];
    const fragment = document.createDocumentFragment();
    axes.forEach((axis, index) => {
      const row = make('div', 'baseline-row');
      const label = make('label', '', axisName(axis));
      const output = make('output');
      const input = make('input'); input.type = 'range'; input.id = `baseline-${index}`;
      label.htmlFor = input.id; output.htmlFor = input.id;
      const min = Number(axis.min_base); const max = Number(axis.max_base);
      const valid = axis.min_base !== null && axis.max_base !== null && Number.isFinite(min) && Number.isFinite(max) && min <= max;
      input.min = valid ? String(min) : '0'; input.max = valid ? String(max) : '0'; input.step = 'any'; input.disabled = !valid;
      input.value = valid ? String(clamp(state.settings?.baselines?.[axis.key] ?? axis.baseline, min, max)) : '0';
      const sync = () => { output.textContent = fmt(input.value); input.setAttribute('aria-valuetext', `基准 ${fmt(input.value)}，禁止低于 ${fmt(min)} 或高于 ${fmt(max)}`); };
      sync();
      input.addEventListener('input', () => { sync(); baselineDirty = true; $('baseline-dirty').textContent = '有未保存的基准调整'; });
      label.append(output);
      const range = make('div', 'baseline-range'); range.append(make('span', '', valid ? `下限 ${fmt(min)}` : '缺少有效安全范围'), make('span', '', valid ? `上限 ${fmt(max)} · 禁止越界` : '已禁用调整'));
      row.append(label, input, range); fragment.append(row);
      baselineInputs.push({ axis, input, min, max, valid });
    });
    if (!axes.length) fragment.append(make('p', 'empty-state', '引擎尚未提供可调整的基准。'));
    $('baseline-sliders').replaceChildren(fragment);
    $('save-baselines').disabled = !baselineInputs.some((entry) => entry.valid);
  }

  function renderSettings() {
    if (settingsDirty) return;
    const settings = state.settings || {};
    $('settings-enabled').checked = Boolean(settings.enabled ?? state.enabled);
    $('batch-turns').value = String(num(settings.batch_turns, 2));
    $('idle-flush-seconds').value = String(num(settings.idle_flush_seconds, 25));
    $('inject-cooldown-seconds').value = String(num(settings.inject_cooldown_seconds, 90));
    $('enable-proactive-care').checked = settings.enable_proactive_care === true;
    $('enable-memory-recall').checked = settings.enable_memory_recall ?? true;
  }

  function render() {
    $('companion-name').textContent = state.display_name || state.character_id;
    const values = Object.fromEntries(list(state.axes_meta).map((axis) => [axis.key, num(axis.value)]));
    const mood = values.anger >= 40 ? '有点生气' : values.hurt >= 40 ? '有些委屈' : values.energy <= 20 ? '想歇一会' : values.valence < 38 ? '有点低落' : values.calmness < 38 ? '有些烦躁' : values.valence >= 62 ? '心情轻快' : '平稳自在';
    $('mood-badge').textContent = mood;
    const city = state.city_context || {};
    $('compact-weather').textContent = city.connected ? `${city.place || '地点未知'} · ${city.weather || (city.rain ? '雨' : '天气未知')}${city.is_sleeping ? ' · 休息中' : ''}` : '未连城市时钟';
    const preview = Array.from(String(state.subconscious_preview || ''));
    $('compact-summary').textContent = preview.length ? (preview.length > 26 ? `${preview.slice(0, 25).join('')}…` : preview.join('')) : `${mood}，慢慢来就好。`;
    $('compact-summary').title = preview.slice(0, 150).join('') || mood;
    $('subconscious-preview').textContent = preview.slice(0, 150).join('') || '暂无体感提示。';
    $('preview-count').textContent = `${Math.min(preview.length, 150)} / 150 字`;
    $('preview-count').title = preview.length > 150 ? '后端预览超过契约长度，已安全截取前 150 字。' : '按 Unicode 字符计数';
    $('enabled-toggle').textContent = state.enabled ? '已启用' : '已暂停';
    $('enabled-toggle').setAttribute('aria-pressed', String(state.enabled));
    $('enabled-toggle').classList.toggle('primary', state.enabled);
    $('updated-at').textContent = `${demo ? '示例时间' : '更新于'} ${timeLabel(state.updated_at)}`;
    renderCompanionOptions();
    renderHealth();
    if (!judgeProviderDirty) $('judge-fallback').value=state.settings?.judge_fallback_id || '';
    renderAxes(); renderSpeakers(); renderLogs(); renderMemoryOverview(); renderMemories(); renderBaselines(); renderSettings();
    if (!judgeProviderDirty) $('judge-provider-id').value = String(state.settings?.judge_provider_id || '');
    syncProviderSelection();
    requestAnimationFrame(drawTrend);
  }

  // 五轴趋势：平滑折线 + 末端数值标签 + 加粗 0 轴 + 基准虚线带；委屈/生气用虚线区分。
  function drawTrend() {
    if (!state || panels[0].hidden || $('widget-content').hidden) return;
    const canvas = $('trend-chart');
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    const context = canvas.getContext('2d');
    if (!context) { $('trend-description').textContent = '当前浏览器不支持 Canvas，请使用支持 Canvas 的浏览器查看趋势。'; return; }
    context.setTransform(dpr, 0, 0, dpr, 0, 0);
    context.clearRect(0, 0, width, height);
    const points = list(state.trend)
      .map((point) => ({ ...point, timestamp: timeValue(point.at) }))
      .filter((point) => Number.isFinite(point.timestamp))
      .sort((a, b) => a.timestamp - b.timestamp);
    if (trendHoverIndex >= points.length) trendHoverIndex = -1;
    const active = series.filter((item) => visible.has(item.key));
    const hasNegative = points.some((point) => active.some((item) => typeof point[item.key] === 'number' && point[item.key] < 0));
    const low = hasNegative ? -100 : 0;
    const compact = width < 520;
    const left = 44;
    const right = width - (compact ? 46 : 86);
    const top = 26;
    const bottom = height - 34;
    const start = points[0]?.timestamp || Date.now();
    const end = points[points.length - 1]?.timestamp || start;
    const x = (timestamp) => end === start ? (left + right) / 2 : left + (timestamp - start) / (end - start) * (right - left);
    const y = (value) => bottom - (clamp(value, low, 100) - low) / (100 - low) * (bottom - top);
    trendLayout = points.length ? { points, x, y, left, right, top, bottom, active } : null;

    // 网格与纵轴刻度
    context.font = '12px "Microsoft YaHei", sans-serif';
    context.textAlign = 'right';
    context.textBaseline = 'middle';
    const step = hasNegative ? 50 : 25;
    for (let value = low; value <= 100; value += step) {
      const py = y(value);
      context.strokeStyle = value === 0 ? '#c3cec6' : '#e7ece5';
      context.lineWidth = 1;
      context.beginPath(); context.moveTo(left, py); context.lineTo(right, py); context.stroke();
      context.fillStyle = '#5c6b63';
      context.fillText(String(value), left - 8, py);
    }

    // 基准虚线带（45～55）
    const bandTop = y(55);
    const bandBottom = y(45);
    context.fillStyle = 'rgba(77, 124, 99, 0.06)';
    context.fillRect(left, bandTop, right - left, bandBottom - bandTop);
    context.save();
    context.setLineDash([4, 4]);
    context.strokeStyle = 'rgba(92, 107, 99, 0.5)';
    context.lineWidth = 1;
    context.beginPath();
    context.moveTo(left, bandTop); context.lineTo(right, bandTop);
    context.moveTo(left, bandBottom); context.lineTo(right, bandBottom);
    context.stroke();
    context.restore();
    context.fillStyle = '#7c8b82';
    context.textAlign = 'right';
    context.textBaseline = 'bottom';
    context.fillText('基准带', right - 2, bandTop - 2);

    // 加粗 0 轴
    if (low <= 0 && 0 <= 100) {
      const py = y(0);
      context.strokeStyle = '#7c8b82';
      context.lineWidth = 1.75;
      context.beginPath(); context.moveTo(left, py); context.lineTo(right, py); context.stroke();
    }
    context.fillStyle = '#5c6b63';
    context.textAlign = 'left';
    context.textBaseline = 'middle';
    context.fillText('数值', 6, 12);

    const ticks = width < 480 ? 3 : 5;
    if (points.length) {
      for (let i = 0; i < ticks; i++) {
        const timestamp = start + (end - start) * i / (ticks - 1);
        context.textAlign = i === 0 ? 'left' : i === ticks - 1 ? 'right' : 'center';
        context.fillStyle = '#5c6b63';
        context.fillText(timeLabel(timestamp, true), left + (right - left) * i / (ticks - 1), bottom + 20);
      }
    }

    // 平滑折线（Catmull-Rom 转三次贝塞尔），断点处自然断开
    const endLabels = [];
    for (const item of active) {
      context.strokeStyle = item.color;
      context.lineWidth = 2.2;
      context.lineJoin = 'round';
      context.lineCap = 'round';
      context.setLineDash(item.dash ? [6, 5] : []);
      let segment = [];
      const flush = () => {
        if (!segment.length) return;
        if (segment.length === 1) {
          context.beginPath();
          context.arc(segment[0].x, segment[0].y, 2.5, 0, Math.PI * 2);
          context.fillStyle = item.color;
          context.fill();
        } else {
          context.beginPath();
          context.moveTo(segment[0].x, segment[0].y);
          for (let i = 0; i < segment.length - 1; i++) {
            const p0 = segment[i - 1] || segment[i];
            const p1 = segment[i];
            const p2 = segment[i + 1];
            const p3 = segment[i + 2] || p2;
            const c1x = p1.x + (p2.x - p0.x) / 6;
            const c1y = clamp(p1.y + (p2.y - p0.y) / 6, top - 4, bottom + 4);
            const c2x = p2.x - (p3.x - p1.x) / 6;
            const c2y = clamp(p2.y - (p3.y - p1.y) / 6, top - 4, bottom + 4);
            context.bezierCurveTo(c1x, c1y, c2x, c2y, p2.x, p2.y);
          }
          context.stroke();
        }
        endLabels.push({ item, ...segment[segment.length - 1] });
        segment = [];
      };
      for (const point of points) {
        const value = point[item.key];
        if (typeof value !== 'number' || !Number.isFinite(value)) { flush(); continue; }
        segment.push({ x: x(point.timestamp), y: y(value), value });
      }
      flush();
    }
    context.setLineDash([]);

    // 末端数值标签：按 y 排序后错开，避免互相覆盖
    context.font = '600 12px "Microsoft YaHei", sans-serif';
    context.textBaseline = 'middle';
    const placed = endLabels.sort((a, b) => a.y - b.y);
    const gap = 15;
    for (let i = 1; i < placed.length; i++) {
      if (placed[i].y - placed[i - 1].y < gap) placed[i].y = placed[i - 1].y + gap;
    }
    const overflow = placed.length ? placed[placed.length - 1].y - (bottom - 2) : 0;
    if (overflow > 0) for (const entry of placed) entry.y -= overflow;
    const underflow = placed.length ? (top + 2) - placed[0].y : 0;
    if (underflow > 0) for (const entry of placed) entry.y += underflow;
    for (const entry of placed) {
      const text = compact ? fmt(entry.value) : `${entry.item.label} ${fmt(entry.value)}`;
      const textWidth = context.measureText(text).width;
      let lx = entry.x + 8;
      let align = 'left';
      if (lx + textWidth > width - 2) { lx = entry.x - 8; align = 'right'; }
      context.textAlign = align;
      context.lineWidth = 3;
      context.strokeStyle = 'rgba(255, 255, 255, 0.92)';
      context.strokeText(text, lx, entry.y);
      context.fillStyle = entry.item.color;
      context.fillText(text, lx, entry.y);
    }

    // 悬停十字线与各轴读数点
    const hoverPoint = trendHoverIndex >= 0 ? points[trendHoverIndex] : null;
    if (hoverPoint) {
      const hx = x(hoverPoint.timestamp);
      context.save();
      context.strokeStyle = 'rgba(31, 42, 36, 0.35)';
      context.lineWidth = 1;
      context.setLineDash([3, 3]);
      context.beginPath(); context.moveTo(hx, top - 6); context.lineTo(hx, bottom + 4); context.stroke();
      context.restore();
      for (const item of active) {
        const value = hoverPoint[item.key];
        if (typeof value !== 'number' || !Number.isFinite(value)) continue;
        context.beginPath();
        context.arc(hx, y(value), 4.5, 0, Math.PI * 2);
        context.fillStyle = '#ffffff';
        context.fill();
        context.lineWidth = 2.5;
        context.strokeStyle = item.color;
        context.stroke();
      }
    }

    const last = points[points.length - 1];
    const description = !points.length ? '暂无历史数据，情绪变化后会在此显示。' : !active.length ? '所有曲线已隐藏，请点亮上方图例。' : `共 ${points.length} 个时间点；最新：${active.map((item) => `${item.label} ${fmt(last[item.key])}`).join('、')}。数值范围 0～100。`;
    $('trend-description').textContent = description;
    canvas.setAttribute('aria-label', description);
    if (!points.length || !active.length) {
      context.fillStyle = '#5c6b63';
      context.font = '13px "Microsoft YaHei", sans-serif';
      context.textAlign = 'center';
      context.textBaseline = 'middle';
      context.fillText(!points.length ? '暂无趋势数据' : '请点亮要显示的曲线', width / 2, height / 2);
    }
    updateTrendTooltip();
  }

  function updateTrendTooltip() {
    const tip = $('trend-tooltip');
    const layout = trendLayout;
    if (!layout || trendHoverIndex < 0 || trendHoverIndex >= layout.points.length || !layout.active.length) {
      tip.hidden = true;
      return;
    }
    const point = layout.points[trendHoverIndex];
    const rows = layout.active.map((item) => {
      const value = point[item.key];
      const row = make('div', 'tt-row');
      const swatch = make('span', `tt-swatch${item.dash ? ' is-dashed' : ''}`);
      swatch.style.setProperty('--c', item.color);
      row.append(
        swatch,
        make('span', 'tt-label', item.label),
        make('span', 'tt-value', typeof value === 'number' && Number.isFinite(value) ? fmt(value) : '—')
      );
      return row;
    });
    tip.replaceChildren(make('div', 'tt-time', timeLabel(point.timestamp)), ...rows);
    tip.hidden = false;
    const wrap = $('trend-wrap');
    const hx = layout.x(point.timestamp);
    const tipWidth = tip.offsetWidth;
    const tipHeight = tip.offsetHeight;
    let left = hx + 14;
    if (left + tipWidth > wrap.clientWidth - 4) left = hx - tipWidth - 14;
    left = clamp(left, 4, Math.max(4, wrap.clientWidth - tipWidth - 4));
    const top = clamp(layout.top, 4, Math.max(4, wrap.clientHeight - tipHeight - 4));
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  }

  function trendPointer(event) {
    if (!trendLayout) return;
    const rect = $('trend-chart').getBoundingClientRect();
    const px = event.clientX - rect.left;
    const { points, x, left, right } = trendLayout;
    if (px < left - 14 || px > right + 14) {
      if (trendHoverIndex !== -1) { trendHoverIndex = -1; drawTrend(); }
      return;
    }
    let best = 0;
    let bestDistance = Infinity;
    for (let i = 0; i < points.length; i++) {
      const distance = Math.abs(x(points[i].timestamp) - px);
      if (distance < bestDistance) { bestDistance = distance; best = i; }
    }
    trendHoverIndex = best;
    drawTrend();
  }

  function setCollapsed(collapsed) {
    $('app-shell').classList.toggle('is-collapsed', collapsed);
    $('widget-content').hidden = collapsed;
    $('toggle-window').textContent = collapsed ? '展开小窗' : '收起成一条';
    $('toggle-window').setAttribute('aria-expanded', String(!collapsed));
    if (collapsed) $('conn-menu').open = false;
    storage.set('collapsed', String(collapsed));
    if (!collapsed) requestAnimationFrame(drawTrend);
  }

  function selectTab(index, focus = false) {
    tabIndex = index;
    tabs.forEach((tab, i) => {
      tab.setAttribute('aria-selected', String(i === index));
      tab.classList.toggle('is-active', i === index);
      tab.tabIndex = i === index ? 0 : -1;
      panels[i].hidden = i !== index;
    });
    if (focus) tabs[index].focus();
    if (index === 0) {
      requestAnimationFrame(drawTrend);
    } else {
      trendHoverIndex = -1;
      $('trend-tooltip').hidden = true;
    }
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => selectTab(index));
    tab.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0
        : event.key === 'End' ? tabs.length - 1
          : event.key === 'ArrowRight' ? (tabIndex + 1) % tabs.length
            : (tabIndex - 1 + tabs.length) % tabs.length;
      selectTab(next, true);
    });
  });
  // 图例改为可点击显隐的彩色胶囊。
  for (const item of series) {
    const pill = make('button', 'legend-pill');
    pill.type = 'button';
    pill.dataset.series = item.key;
    pill.setAttribute('aria-pressed', 'true');
    pill.style.setProperty('--c', item.color);
    pill.title = item.dash ? `${item.label}（虚线）` : item.label;
    const swatch = make('span', `legend-swatch${item.dash ? ' is-dashed' : ''}`);
    pill.append(swatch, document.createTextNode(item.label));
    pill.addEventListener('click', () => {
      if (visible.has(item.key)) visible.delete(item.key); else visible.add(item.key);
      pill.setAttribute('aria-pressed', String(visible.has(item.key)));
      drawTrend();
    });
    $('trend-controls').append(pill);
  }
  for (const [key, label] of memoryFilters) {
    const button = make('button', 'memory-filter', label);
    button.type = 'button'; button.dataset.filter = key;
    button.addEventListener('click', () => { memoryFilter = key; if (state) renderMemories(); });
    $('memory-filters').append(button);
  }
  $('memory-search').addEventListener('input', () => { if (state) renderMemories(); });
  $('judge-provider-select').addEventListener('change', () => {
    $('judge-provider-id').value = $('judge-provider-select').value; judgeProviderDirty = true;
  });
  $('judge-provider-id').addEventListener('input', () => { judgeProviderDirty = true; syncProviderSelection(); });
  $('refresh-providers').addEventListener('click', () => { void refreshProviders(); });
  $('judge-fallback').addEventListener('input',()=>{judgeProviderDirty=true;});
  async function fixedProbe(id) {
    if (!id || busy || loading || demo || explicitDemo || connectedBase === null) return false;
    const token = revision, base = connectedBase, cid = state.character_id;
    busy = true;
    $('judge-provider-status').textContent='正在发送固定例句检测模型，不会入册…';
    try {
      const result = await request(base, '/actions/test_judge', {character_id:cid,provider_id:id,sample_text:'你今天挺好看的！'}, { timeoutMs:60000,allowFailure:true });
      if (token !== revision || base !== connectedBase || cid !== state.character_id) return false;
      renderJudgeResult(result);
      const ok = result.ok === true && !result.error && result.json_valid !== false && result.provider_id === id;
      $('judge-provider-status').textContent=ok?'检测通过。':'检测未通过，原设置保持不变。';
      return ok;
    } catch {
      if(token === revision) $('judge-provider-status').textContent='检测失败，请检查提供商。原设置保持不变。';
      return false;
    } finally {busy=false;}
  }
  $('test-backup').onclick=()=>{
    const id=$('judge-fallback').value.trim();
    if(id) void fixedProbe(id); else $('judge-provider-status').textContent='请先选择备用模型。';
  };
  $('save-judge-provider').addEventListener('click', async () => {
    const id = $('judge-provider-id').value.trim();
    const fallback=$('judge-fallback').value.trim();
    if(id && id===fallback){$('judge-provider-status').textContent='主备相同，请改选备用或留空。';return;}
    const token=revision;
    for (const [target,prev] of [[id,state.settings?.judge_provider_id],[fallback,state.settings?.judge_fallback_id]]) {
      if(target && target!==prev && !await fixedProbe(target)) return;
      if(token!==revision || id!==$('judge-provider-id').value.trim() || fallback!==$('judge-fallback').value.trim()) return;
    }
    void mutate('/settings', { patch: { judge_provider_id: id, judge_fallback_id: fallback } }, '参谋小模型已导入并保存。', () => {
      if ($('judge-provider-id').value.trim() === id) judgeProviderDirty = false;
      $('judge-guide').hidden=true;
    });
  });
  $('run-judge-test').addEventListener('click', () => { void runJudgeTest(); });
  $('health-toggle').addEventListener('click', () => {
    const more = $('health-more');
    const open = more.hidden;
    more.hidden = !open;
    $('health-toggle').setAttribute('aria-expanded', String(open));
    $('health-toggle').textContent = open ? '收起 ▴' : '详情 ▾';
  });
  $('judge-more').addEventListener('click', () => {
    logLimit += 10;
    if (state) renderLogs();
  });
  $('copy-preview').addEventListener('click', async () => {
    const text = $('subconscious-preview').textContent || '';
    const button = $('copy-preview');
    let copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch { copied = false; }
    if (!copied) {
      const area = make('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      area.style.pointerEvents = 'none';
      document.body.append(area);
      area.select();
      try { copied = document.execCommand('copy'); } catch { copied = false; }
      area.remove();
    }
    button.textContent = copied ? '已复制 ✓' : '复制失败';
    status(copied ? '已复制当前体感注入预览。' : '复制失败，请手动选择文字复制。', !copied);
    clearTimeout(copyTimer);
    copyTimer = setTimeout(() => { button.textContent = '复制'; }, 1800);
  });
  document.addEventListener('pointerdown', (event) => {
    const menu = $('conn-menu');
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && $('conn-menu').open) {
      $('conn-menu').open = false;
      $('conn-menu').querySelector('summary').focus();
    }
  });
  const trendCanvas = $('trend-chart');
  trendCanvas.addEventListener('pointermove', trendPointer);
  trendCanvas.addEventListener('pointerdown', trendPointer);
  const clearTrendHover = () => {
    if (trendHoverIndex !== -1) { trendHoverIndex = -1; drawTrend(); }
  };
  trendCanvas.addEventListener('pointerleave', clearTrendHover);
  trendCanvas.addEventListener('pointercancel', clearTrendHover);
  $('toggle-add-memory').addEventListener('click', () => { if (!$('memory-editor').hidden && editingMemoryId === null) closeMemoryEditor(); else openMemoryEditor(); });
  $('cancel-memory-editor').addEventListener('click', closeMemoryEditor);
  $('export-memories').addEventListener('click', exportMemories);
  $('clear-memories').addEventListener('click', () => {
    if (window.confirm('确定清空当前角色的所有非永久记忆吗？永久珍藏会保留，搜索和筛选不会限制清空范围。此操作可能无法撤回。')) {
      void mutate('/memory/clear', { include_pinned: false }, '已清空非永久记忆。');
    }
  });
  $('memory-editor').addEventListener('submit', (event) => {
    event.preventDefault();
    if (!$('memory-editor').reportValidity()) return;
    const summary = $('memory-summary').value.trim();
    const tier = $('memory-tier').value;
    if (!summary || summary.length > 120 || !Object.hasOwn(memoryTiers, tier)) { status('请填写 1～120 字的摘要并选择有效记忆深度。', true); return; }
    const payload = {
      speaker_id: $('memory-speaker').value.trim() || 'default', emotion_tag: $('memory-emotion').value,
      tier, ttl_hours: memoryTiers[tier].hours, summary, reason: $('memory-reason').value.trim(), pinned: $('memory-pinned').checked
    };
    const editing = editingMemoryId !== null;
    if (editing) payload.memory_id = editingMemoryId;
    void mutate(editing ? '/memory/edit' : '/memory/add', payload, editing ? '记忆已更新。' : '已新增记忆。', closeMemoryEditor);
  });
  $('toggle-window').addEventListener('click', () => setCollapsed(!$('widget-content').hidden));
  $('refresh').addEventListener('click', () => { explicitDemo = false; void refresh(); });
  $('enabled-toggle').addEventListener('click', () => { if (state) void mutate('/settings', { patch: { enabled: !state.enabled } }, state.enabled ? '引擎已暂停。' : '引擎已启用。'); });
  $('calm').addEventListener('click', () => { void mutate('/actions/calm', {}, '已请求恢复平稳。'); });
  $('unlock-trust').addEventListener('click', () => unlock($('speaker').value));
  $('speaker').addEventListener('change', () => { revision++; if (!explicitDemo) void refresh(); });
  function selectCompanion(nextCid) {
    const clean = String(nextCid || '').trim() || 'hajimi';
    userPickedCharacter = true;
    $('character').value = clean;
    $('speaker').value = '';
    storage.set('character', clean);
    const mapped = discoveredCompanions.get(clean);
    const curEngine = $('engine-url').value.trim().replace(/\/+$/, '');
    if (mapped?.base && (!curEngine || presetBases.has(curEngine) || curEngine === connectedBase)) {
      $('engine-url').value = mapped.base;
      storage.set('engine', mapped.base);
    }
    revision++; resetDrafts();
    connectedBase = null; demo = true;
    if (explicitDemo) showDemo('手动离线示例 · 所有数据均为演示，不会保存。'); else void refresh();
  }
  $('character-select').addEventListener('change', () => selectCompanion($('character-select').value));
  $('character').addEventListener('change', () => selectCompanion($('character').value));
  $('engine-url').addEventListener('change', () => {
    userPickedCharacter = false;
    revision++; resetDrafts();
    storage.set('engine', $('engine-url').value.trim());
    connectedBase = null; demo = true;
    if (explicitDemo) showDemo('手动离线示例 · 所有数据均为演示，不会保存。'); else void refresh();
  });
  $('demo-mode').addEventListener('change', () => {
    explicitDemo = $('demo-mode').checked; revision++; resetDrafts();
    if (explicitDemo) { showDemo('手动离线 Preview Demo · 所有数据均为演示，不会保存。'); status('已进入离线示例，操作不会发送到引擎。'); }
    else { connectedBase = null; demo = true; void refresh(); }
  });
  $('settings-form').addEventListener('input', () => { settingsDirty = true; $('settings-dirty').textContent = '有未保存的调度调整'; });
  $('settings-form').addEventListener('submit', (event) => {
    event.preventDefault();
    if (!$('settings-form').reportValidity()) return;
    const patch = { enabled: $('settings-enabled').checked, enable_memory_recall: $('enable-memory-recall').checked, batch_turns: Number($('batch-turns').value), idle_flush_seconds: Number($('idle-flush-seconds').value), inject_cooldown_seconds: Number($('inject-cooldown-seconds').value), enable_proactive_care: $('enable-proactive-care').checked };
    if (![patch.batch_turns, patch.idle_flush_seconds, patch.inject_cooldown_seconds].every(Number.isSafeInteger)) { status('调度参数必须是有效整数。', true); return; }
    void mutate('/settings', { patch }, '调度参数已保存。', () => { settingsDirty = false; $('settings-dirty').textContent = ''; });
  });
  $('baseline-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const baselines = Object.create(null);
    for (const { axis, input, min, max, valid } of baselineInputs) {
      if (!valid) continue;
      const value = Number(input.value);
      if (!Number.isFinite(value) || value < min || value > max) { status('基准超出引擎安全上下限，已阻止保存。', true); return; }
      baselines[axis.key] = value;
    }
    if (!Object.keys(baselines).length) { status('没有可保存的有效基准。', true); return; }
    void mutate('/settings', { patch: { baselines } }, '基准回归点已保存。', () => { baselineDirty = false; $('baseline-dirty').textContent = ''; });
  });
  const isOwnPanel = /^\/panel(?:\/|$)/.test(location.pathname) && /^https?:$/.test(location.protocol);
  $('character').value = query.get('character_id') || (isOwnPanel ? '' : storage.get('character')) || 'hajimi';
  $('engine-url').value = query.get('engine') || (isOwnPanel ? '' : storage.get('engine')) || '';
  if (query.get('character_id')) userPickedCharacter = true;
  renderCompanionOptions();
  setCollapsed(storage.get('collapsed') === 'true');
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(() => requestAnimationFrame(drawTrend)).observe($('trend-chart'));
  window.addEventListener('resize', () => requestAnimationFrame(drawTrend));
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !explicitDemo) void refresh({ quiet: true }); });
  setInterval(() => { if (!document.hidden && !explicitDemo) void refresh({ quiet: true }); }, 15000);
  void refresh().then(() => discoverCompanions());
})();
