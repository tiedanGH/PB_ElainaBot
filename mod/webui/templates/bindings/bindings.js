/* ──── 绑定 ──── */
(function () {
  let data = null;

  function appidOptions(sel) {
    const el = document.getElementById(sel);
    const cur = el.value;
    el.innerHTML = (data.appids || []).map(a => `<option value="${esc(a.appid)}">${esc(a.name)}（${esc(a.appid)}）</option>`).join('')
      || '<option value="">（本插件未绑定机器人）</option>';
    if (cur) el.value = cur;
  }

  function render() {
    appidOptions('bd-appid');
    appidOptions('bg-appid');
    const users = data.users || [];
    document.getElementById('bd-users').innerHTML = users.length
      ? '<tr><th>昵称</th><th>openid</th><th>QQ 号</th><th>来源</th><th>更新时间</th><th></th></tr>'
        + users.map(u => `<tr><td>${esc(u.nickname || '-')}</td><td class="mono">${esc(u.openid)}</td><td class="mono">${esc(u.qq)}</td>`
          + `<td>${u.source === 'self' ? badge('自助', 'accent') : badge('面板')}</td>`
          + `<td class="muted nowrap">${esc(fmtTime(u.updated))}</td><td class="nowrap"><button class="btn small danger" `
          + `data-unbind-user="${esc(u.openid)}" data-appid="${esc(u.appid)}">解除</button></td></tr>`).join('')
      : '<tr><td class="empty">还没有绑定的用户</td></tr>';
    const unbound = data.unbound || [];
    document.getElementById('bd-unbound').innerHTML = unbound.length
      ? '<tr><th>昵称</th><th>openid</th><th>所在群</th><th class="num">次数</th><th>最近</th><th></th></tr>'
        + unbound.map(u => `<tr><td>${esc(u.nickname || '-')}</td><td class="mono">${esc(u.openid)}</td>`
          + `<td>${esc(u.group_label || (u.group_openid ? u.group_openid : '私聊'))}</td><td class="num">${u.count}</td>`
          + `<td class="muted nowrap">${esc(fmtTime(u.last))}</td><td><button class="btn small" data-fill-user="${esc(u.openid)}" `
          + `data-appid="${esc(u.appid)}">填入</button></td></tr>`).join('')
      : '<tr><td class="empty">没有记录</td></tr>';
    const groups = data.groups || [];
    document.getElementById('bd-groups').innerHTML = groups.length
      ? '<tr><th>群名</th><th>group_openid</th><th>群号</th><th>状态</th><th></th></tr>'
        + groups.map(g => `<tr><td>${esc(g.group_name || '（未知群名）')}</td><td class="mono">${esc(g.group_openid)}</td>`
          + `<td class="mono">${esc(g.group_no || '')}</td><td class="nowrap">${g.whitelisted ? badge('白名单', 'ok') : badge('不在白名单')}`
          + ` ${g.full === true ? badge('全量', 'ok') : (g.full === false ? badge('非全量', 'warn') : '')}`
          + ` ${g.proactive === true ? badge('已授权主动', 'ok') : (g.proactive === false ? badge('未授权主动', 'warn') : '')}</td>`
          + `<td class="nowrap">${g.group_no ? `<button class="btn small" data-edit-group="${esc(g.group_openid)}" data-no="${esc(g.group_no)}" data-appid="${esc(g.appid)}">编辑</button> `
            + `<button class="btn small danger" data-unbind-group="${esc(g.group_openid)}" data-appid="${esc(g.appid)}">解除</button>`
            : `<button class="btn small" data-edit-group="${esc(g.group_openid)}" data-no="" data-appid="${esc(g.appid)}">绑定</button>`}</td></tr>`).join('')
      : '<tr><td class="empty">还没有记录到群</td></tr>';
  }

  async function load() {
    const q = document.getElementById('bd-search').value.trim();
    data = await getJSON('/bindings', q ? 'q=' + encodeURIComponent(q) : '');
    render();
  }

  document.getElementById('bd-bind').addEventListener('click', e => runPost(e.target, '/bindings', {
    action: 'bind_user', appid: document.getElementById('bd-appid').value,
    openid: document.getElementById('bd-openid').value.trim(), qq: document.getElementById('bd-qq').value.trim(),
    force: document.getElementById('bd-force').checked,
  }, load));
  document.getElementById('bg-bind').addEventListener('click', e => runPost(e.target, '/bindings', {
    action: 'bind_group', appid: document.getElementById('bg-appid').value,
    group_openid: document.getElementById('bg-gid').value.trim(), group_no: document.getElementById('bg-no').value.trim(),
    force: document.getElementById('bg-force').checked,
  }, load));
  let searchTimer = null;
  document.getElementById('bd-search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(load, 300); });
  document.getElementById('tab-bindings').addEventListener('click', e => {
    const t = e.target;
    if (t.dataset.unbindUser && confirm('确定解除这个用户的绑定？')) {
      runPost(t, '/bindings', {action: 'unbind_user', appid: t.dataset.appid, openid: t.dataset.unbindUser}, load);
    } else if (t.dataset.unbindGroup && confirm('确定解除这个群的群号绑定？')) {
      runPost(t, '/bindings', {action: 'unbind_group', appid: t.dataset.appid, group_openid: t.dataset.unbindGroup}, load);
    } else if (t.dataset.fillUser) {
      document.getElementById('bd-appid').value = t.dataset.appid;
      document.getElementById('bd-openid').value = t.dataset.fillUser;
      document.getElementById('bd-qq').focus();
    } else if (t.dataset.editGroup !== undefined && t.dataset.editGroup) {
      document.getElementById('bg-appid').value = t.dataset.appid;
      document.getElementById('bg-gid').value = t.dataset.editGroup;
      document.getElementById('bg-no').value = t.dataset.no || '';
      document.getElementById('bg-no').focus();
    }
  });

  TABS.bindings = {load};
})();
