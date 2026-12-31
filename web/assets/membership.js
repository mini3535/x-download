(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const admin = document.body.dataset.admin === 'true';
  const dialog = byId('policy-dialog');
  const form = byId('policy-form');
  const fields = form.elements;
  let members = [];
  let editing = null;

  const presets = {
    standard: {label: '普通会员', days: 30, downloads: 10, sessions: 1},
    vip: {label: 'VIP', days: 365, downloads: 100, sessions: 2},
    lifetime: {label: '永久会员', days: null, downloads: null, sessions: 2},
    trial: {label: '体验会员', days: 7, downloads: 5, sessions: 1},
  };
  const platforms = {
    'douyin.com': '抖音', 'iesdouyin.com': '抖音', 'tiktok.com': 'TikTok',
    'youtube.com': 'YouTube', 'youtu.be': 'YouTube', 'bilibili.com': '哔哩哔哩', 'b23.tv': '哔哩哔哩',
    'kuaishou.com': '快手', 'kuaishou.cn': '快手', 'kwai.com': '快手', 'gifshow.com': '快手',
    'weixin.qq.com': '微信视频号', 'x.com': 'X', 'twitter.com': 'X', 'instagram.com': 'Instagram',
    'twitch.tv': 'Twitch', 'douyu.com': '斗鱼', 'huya.com': '虎牙', 'facebook.com': 'Facebook',
  };
  const tierName = tier => presets[tier]?.label || presets.standard.label;
  const date = value => value == null ? '永久' : new Date(value * 1000).toLocaleString();
  const usage = account => account.used_today + ' / ' + (account.daily_limit ?? '不限');
  const memberPath = name => '/api/admin/members/' + encodeURIComponent(name);

  function notice(message, bad = false) {
    const output = byId('member-message');
    output.hidden = !message;
    output.textContent = message;
    output.classList.toggle('is-error', bad);
  }

  async function request(path, body) {
    const response = await fetch(path, body === undefined ? {cache: 'no-store'} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    if (response.status === 401) {
      location.replace('/login');
      throw new Error('登录已过期，请重新登录。');
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || '操作失败，请稍后重试。');
    return data;
  }

  function cell(row, label, text, detail) {
    const td = row.insertCell();
    td.dataset.label = label;
    if (detail !== undefined) {
      const strong = document.createElement('strong');
      const small = document.createElement('small');
      strong.textContent = text;
      small.textContent = detail;
      td.append(strong, small);
    } else if (text) td.textContent = text;
    return td;
  }

  function emptyState(table, count, text) {
    const td = table.insertRow().insertCell();
    td.colSpan = count;
    td.textContent = text;
  }

  function state(account) {
    if (!account.enabled) return ['已停用', 'off'];
    if (account.member_until != null && account.member_until * 1000 <= Date.now()) return ['会员已过期', 'off'];
    if (account.active) return ['正常', 'active'];
    if (account.invite_until == null) return ['等待邀请', 'pending'];
    if (account.invite_until * 1000 <= Date.now()) return ['邀请已过期', 'off'];
    return ['待激活', 'pending'];
  }

  function rowButton(label, handler) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.onclick = () => handler(button);
    return button;
  }

  function renderMembers(rows) {
    members = rows;
    byId('member-count').textContent = rows.length + ' 个账号';
    const table = byId('members');
    table.replaceChildren();
    for (const account of rows) {
      const row = table.insertRow();
      row.dataset.account = account.name;
      const [label, tone] = state(account);
      cell(row, '账号', account.name, account.role === 'admin' ? '管理员' : tierName(account.tier));
      const status = cell(row, '状态');
      const badge = document.createElement('span');
      badge.className = 'members-badge ' + tone;
      badge.textContent = label;
      status.append(badge);
      if (!account.active && account.invite_until) {
        const deadline = document.createElement('small');
        deadline.textContent = '邀请截止 ' + date(account.invite_until);
        status.append(deadline);
      }
      cell(row, '今日下载', usage(account));
      cell(row, '会员到期', date(account.member_until));
      cell(row, '在线会话', account.sessions + ' / ' + account.max_sessions);
      const actions = cell(row, '操作');
      if (account.role === 'admin') {
        actions.textContent = '由服务器终端管理';
        continue;
      }
      const group = document.createElement('div');
      group.className = 'members-row-actions';
      const renew = tone === 'off' && label === '会员已过期';
      const reissue = rowButton(account.active ? '重置密码' : '重发邀请', button => changeAccount(account, button, 'invitation'));
      reissue.disabled = !account.enabled || renew;
      group.append(rowButton(renew ? '续期' : '设置会员', () => openForm(account, renew)), reissue,
        rowButton(account.enabled ? '停用' : '启用', button => changeAccount(account, button, 'enabled')));
      actions.append(group);
    }
    if (!rows.length) emptyState(table, 6, '还没有账号。');
  }

  function renderHistory(rows) {
    const table = byId('history');
    table.replaceChildren();
    for (const record of rows) {
      const row = table.insertRow();
      const kind = {video: '视频', gallery: '图集', live: '直播录制', asset: '素材', convert: '文件转换', wallpaper: '壁纸提取'}[record.kind];
      const status = {started: '已受理', ready: '可下载', failed: '失败', refunded: '已退回'}[record.status];
      cell(row, '作品与来源', record.title || '未命名作品', platforms[record.source] || '其他来源');
      if (admin) cell(row, '账号', record.name);
      cell(row, '时间', date(record.created_at));
      cell(row, '类型与状态', (kind || '文件') + ' · ' + (status || '未知状态'));
    }
    if (!rows.length) emptyState(table, admin ? 4 : 3, '暂无下载记录。');
  }

  function renderSummary(account) {
    byId('summary-tier').textContent = tierName(account.tier);
    byId('summary-usage').textContent = usage(account);
    byId('summary-reset').textContent = '下次重置 ' + date(account.quota_resets_at);
    byId('summary-expiry').textContent = date(account.member_until);
    byId('summary-sessions').textContent = account.max_sessions + ' 个会话';
    byId('member-summary').hidden = false;
  }

  async function refresh(button, success = '', section = 'all') {
    if (button) button.disabled = true;
    try {
      if (admin) {
        const requests = [];
        if (section !== 'history') requests.push(request('/api/admin/members').then(data => renderMembers(data.members)));
        if (section !== 'members') requests.push(request('/api/admin/downloads').then(data => renderHistory(data.records)));
        await Promise.all(requests);
      } else {
        const data = await request('/api/me/downloads');
        renderSummary(data.membership);
        renderHistory(data.records);
      }
      notice(success);
    } catch (error) {
      notice(success ? success + ' 刷新失败，请重试。' : error.message, true);
    } finally {
      if (button) button.disabled = false;
    }
  }

  function applyPreset() {
    const preset = presets[fields.tier.value];
    fields.expiry.value = preset.days == null ? 'forever' : 'days';
    fields.member_days.value = preset.days ?? '';
    fields.daily_limit.value = preset.downloads ?? '';
    fields.max_sessions.value = preset.sessions;
    syncExpiry();
  }

  function syncExpiry() {
    fields.expiry.disabled = fields.tier.value === 'lifetime';
    if (fields.expiry.disabled) fields.expiry.value = 'forever';
    const showDays = fields.expiry.value === 'days';
    byId('days-field').hidden = !showDays;
    fields.member_days.disabled = !showDays;
    fields.member_days.required = showDays;
  }

  function openForm(account, renew = false) {
    editing = account || null;
    form.reset();
    byId('policy-error').textContent = '';
    byId('policy-title').textContent = account ? (renew ? '续期 ' : '设置 ') + account.name : '创建一次性邀请';
    byId('policy-subtitle').textContent = account
      ? '切换会员类型会载入预设值。每日下载次数留空表示不限。'
      : '成员打开链接后自行设置密码。每日下载次数留空表示不限。';
    byId('name-field').hidden = fields.name.disabled = Boolean(account);
    byId('hours-field').hidden = fields.hours.disabled = Boolean(account);
    fields.name.required = fields.hours.required = !account;
    fields.expiry.options[0].disabled = !account;
    byId('policy-save').textContent = account ? '保存会员设置' : '生成链接';
    if (account) {
      fields.tier.value = account.tier;
      fields.expiry.value = renew ? 'days' : 'keep';
      fields.member_days.value = renew ? presets[account.tier].days : '';
      fields.daily_limit.value = account.daily_limit ?? '';
      fields.max_sessions.value = account.max_sessions;
      syncExpiry();
    } else applyPreset();
    dialog.showModal();
  }

  function formValues() {
    const values = {
      tier: fields.tier.value,
      daily_limit: fields.daily_limit.value === '' ? null : fields.daily_limit.valueAsNumber,
      max_sessions: fields.max_sessions.valueAsNumber,
    };
    if (fields.expiry.value === 'forever') values.member_days = null;
    if (fields.expiry.value === 'days') values.member_days = fields.member_days.valueAsNumber;
    if (!editing) {
      values.name = fields.name.value.trim().toLowerCase();
      values.hours = fields.hours.valueAsNumber;
    }
    return values;
  }

  function showInvite(url) {
    byId('invite-url').value = url;
    byId('issued-invite').hidden = false;
    byId('copy-invite').focus();
  }

  async function changeAccount(account, button, action) {
    const isInvite = action === 'invitation';
    const reset = Boolean(account.active);
    const enabled = !account.enabled;
    if (isInvite && reset && !confirm('重置 ' + account.name + ' 的密码会使其在所有浏览器退出。继续吗？')) return;
    if (!isInvite && !enabled && !confirm('停用 ' + account.name + ' 并使其退出登录？')) return;
    button.disabled = true;
    try {
      const result = await request(memberPath(account.name) + '/' + action, isInvite ? {reset} : {enabled});
      if (isInvite) showInvite(result.url);
      const success = isInvite ? (reset ? '密码重置链接已生成。' : '新邀请已生成，旧链接已失效。') : (enabled ? '账号已启用。' : '账号已停用。');
      await refresh(null, success, 'members');
    } catch (error) {
      notice(error.message, true);
    } finally {
      button.disabled = false;
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    const button = byId('policy-save');
    if (button.disabled) return;
    const values = formValues();
    byId('policy-error').textContent = '';
    button.disabled = byId('policy-cancel').disabled = true;
    try {
      const result = await request(editing ? memberPath(editing.name) + '/policy' : '/api/admin/invitations', values);
      dialog.close();
      if (!editing) showInvite(result.url);
      await refresh(null, editing ? '会员设置已保存。' : '邀请已生成，请将完整链接私发给本人。', 'members');
    } catch (error) {
      byId('policy-error').textContent = error.message;
    } finally {
      button.disabled = byId('policy-cancel').disabled = false;
    }
  };

  dialog.addEventListener('cancel', event => { if (byId('policy-save').disabled) event.preventDefault(); });
  fields.tier.onchange = applyPreset;
  fields.expiry.onchange = syncExpiry;
  byId('invite-open').onclick = () => openForm();
  byId('policy-cancel').onclick = () => dialog.close();
  byId('refresh').onclick = event => refresh(event.currentTarget, '', 'members');
  byId('refresh-history').onclick = event => refresh(event.currentTarget, '', 'history');
  byId('copy-invite').onclick = async () => {
    const input = byId('invite-url');
    try {
      await navigator.clipboard.writeText(input.value);
      notice('邀请链接已复制。');
    } catch {
      input.select();
      notice('请手动复制已选中的完整链接。');
    }
  };
  byId('hide-invite').onclick = () => {
    byId('issued-invite').hidden = true;
    byId('invite-url').value = '';
    byId('invite-open').focus();
  };
  if (admin) {
    document.title = '会员管理 · x-download';
    byId('page-title').textContent = '会员管理';
    byId('page-intro').textContent = '设置会员权益、发出一次性邀请，并查看全站下载记录。';
    byId('history-title').textContent = '全站下载记录';
    byId('history-owner').hidden = byId('member-admin').hidden = byId('my-membership').hidden = false;
  }
  refresh();
})();
