/* ──── 出站记录 ──── */
(function () {
  const KIND = {markdown: 'Markdown', forward: '转发长图', notice: '本插件提示'};
  const STATUS = {dry_run: ['预演', 'accent'], sent: ['已发送', 'ok'], blocked: ['已拦截', 'err'], failed: ['发送失败', 'warn']};

  function row(e) {
    const st = STATUS[e.status] || [e.status, ''];
    const imgs = (e.thumbs || []).filter(Boolean).map(u => `<img src="${esc(u)}" alt="">`).join('');
    const meta = [KIND[e.kind] || '文本',
                  e.audit ? '审核：' + e.audit : '', e.route ? '凭证：' + e.route : '',
                  e.quote ? '引用触发消息' : '', (e.buttons || []).length ? '按钮：' + e.buttons.join('、') : '', e.note || ''].filter(Boolean).join(' · ');
    return `<tr><td class="nowrap muted">${esc(fmtTime(e.time))}</td><td>${badge(st[0], st[1])}</td>`
         + `<td class="mono">${esc(e.target_label || e.target || '')}</td>`
         + `<td><div class="hint">${esc(meta)}</div><div class="msg-text">${esc(e.content || '')}</div>`
         + (imgs ? `<div class="thumbs">${imgs}</div>` : '') + '</td></tr>';
  }

  async function load() {
    const status = document.getElementById('ob-status').value;
    const d = await getJSON('/outbox', status ? 'status=' + status : '');
    const items = d.items || [];
    document.getElementById('ob-list').innerHTML = items.length
      ? '<tr><th>时间</th><th>状态</th><th>目标</th><th>内容</th></tr>' + items.map(row).join('')
      : '<tr><td class="empty">还没有出站消息</td></tr>';
  }

  document.getElementById('ob-status').addEventListener('change', load);
  TABS.outbox = {load};
})();
