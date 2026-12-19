/* ──── 更新 ──── */
(function () {
  const REPO_TEXT = {
    not_repo: '插件目录不是 git 仓库：推荐用 git clone 部署；也可以点「初始化为 git 仓库」关联远程后再更新',
    no_git: '未找到 git 命令，请先在服务器上安装 git',
  };
  let data = null;
  let lastResult = null;

  function commitText(c) {
    if (!c || !c.short) return '';
    return `<span class="mono">${esc(c.short)}</span> ${esc(c.subject)} <span class="hint">${esc(c.time)}</span>`;
  }

  function render() {
    const d = data, c = d.check || {};
    const notice = [];
    if (d.repo !== 'ok') notice.push(`<div class="notice warn">${esc(REPO_TEXT[d.repo] || d.repo)}</div>`);
    if (lastResult && lastResult.message) notice.push(`<div class="notice ${lastResult.ok ? 'ok' : 'err'}">${esc(lastResult.message || '')}</div>`);
    document.getElementById('up-notice').innerHTML = notice.join('');

    let status = '';
    if (c.ok) {
      status = c.behind ? `<span class="badge err">落后 ${c.behind} 个提交</span>`
             : (c.ahead ? `<span class="badge accent">领先 ${c.ahead} 个提交</span>` : '<span class="badge ok">已是最新</span>');
    } else if (c.message) {
      status = `<span class="badge warn">${esc(c.message)}</span>`;
    }
    const rows = [
      ['当前版本', d.version ? 'v' + esc(d.version) : '-'],
      ['当前提交', commitText(d.head) || '-'],
      ['分支', esc(d.branch || '-')],
      ['远程仓库', esc(d.remote_url || (d.repo === 'ok' ? '（未配置 origin）' : d.github || '-'))],
    ];
    if (c.checked_at) {
      rows.push(['上次检查', esc(c.checked_at) + (status ? ' ' + status : '')]);
      if (c.remote_version) rows.push(['远端版本', 'v' + esc(c.remote_version)]);
      if (c.remote_head && c.remote_head.short) rows.push(['远端提交', commitText(c.remote_head)]);
    }
    document.getElementById('up-info').innerHTML = rows.map(r => `<dt>${esc(r[0])}</dt><dd>${r[1]}</dd>`).join('');

    const isRepo = d.repo === 'ok';
    document.getElementById('up-check').disabled = !isRepo || d.busy;
    document.getElementById('up-pull').disabled = !isRepo || d.busy || !(c.behind > 0);
    document.getElementById('up-force').style.display =
      isRepo && ((lastResult && lastResult.suggest_force) || d.dirty.length || c.ahead) ? '' : 'none';
    document.getElementById('up-init').style.display = d.repo === 'not_repo' ? '' : 'none';
    document.getElementById('up-state').textContent = d.busy ? '有更新操作正在进行…' : '';

    const incoming = c.incoming || [];
    document.getElementById('up-incoming-card').style.display = incoming.length ? '' : 'none';
    document.getElementById('up-incoming-sub').textContent = incoming.length >= 30 ? '只列出最近 30 个' : '';
    document.getElementById('up-incoming').innerHTML = incoming.length
      ? '<tr><th>提交</th><th>说明</th><th>时间</th></tr>' + incoming.map(x =>
          `<tr><td class="mono nowrap">${esc(x.short)}</td><td>${esc(x.subject)}</td><td class="muted nowrap">${esc(x.time)}</td></tr>`).join('')
      : '';

    document.getElementById('up-dirty-card').style.display = d.dirty.length ? '' : 'none';
    document.getElementById('up-dirty').innerHTML = d.dirty.map(p => `<li>${esc(p)}</li>`).join('');

    const stages = (lastResult && lastResult.stages) || [];
    document.getElementById('up-output-card').style.display = stages.length ? '' : 'none';
    document.getElementById('up-output').textContent = stages.map(s =>
      `$ ${s.cmd}\n${[s.stdout, s.stderr].filter(Boolean).join('\n') || '(无输出)'}\n[退出码 ${s.code}]`).join('\n\n');
    setUpdateBadge(c.ok && c.behind > 0);
  }

  async function load() {
    data = await getJSON('/update');
    render();
  }

  async function op(name, btn) {
    const all = ['up-check', 'up-pull', 'up-force', 'up-init'].map(id => document.getElementById(id));
    all.forEach(b => { b.disabled = true; });
    const label = btn.textContent;
    btn.textContent = label + '中…';
    try {
      lastResult = await postJSON('/update', {op: name});
      toast(lastResult.message || (lastResult.ok ? '完成' : '失败'), !lastResult.ok);
      if (lastResult.ok && lastResult.changed) document.getElementById('up-reload').style.display = '';
    } catch (e) {
      lastResult = {ok: false, message: '请求失败：' + e.message};
      toast(lastResult.message, true);
    } finally {
      btn.textContent = label;
      await load().catch(() => {});
    }
  }

  document.getElementById('up-check').addEventListener('click', e => op('check', e.currentTarget));
  document.getElementById('up-pull').addEventListener('click', e => op('pull', e.currentTarget));
  document.getElementById('up-force').addEventListener('click', e => {
    if (!confirm('强制更新会丢弃插件目录里已跟踪文件的全部本地修改（data/ 运行数据不受影响），确定继续？')) return;
    if (!confirm('再确认一次：本地修改丢弃后无法恢复。')) return;
    op('force', e.currentTarget);
  });
  document.getElementById('up-init').addEventListener('click', e => {
    if (!confirm('将插件目录初始化为 git 仓库并关联远程，现有文件全部保留。继续？')) return;
    op('init', e.currentTarget);
  });
  document.getElementById('up-reload').addEventListener('click', () => location.reload());

  TABS.update = {load};
})();
