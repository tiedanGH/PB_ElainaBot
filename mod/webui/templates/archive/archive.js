/* ──── 拦截留档 ──── */
(function () {
  const PAGE = 50;
  let offset = 0, total = 0, categories = {};

  function dateTs(id, endOfDay) {
    const v = document.getElementById(id).value;
    if (!v) return '';
    const d = new Date(v + 'T00:00:00');
    return String(Math.floor(d.getTime() / 1000) + (endOfDay ? 86400 : 0));
  }

  async function load() {
    const qs = new URLSearchParams({
      keyword: document.getElementById('ar-keyword').value.trim(), category: document.getElementById('ar-category').value,
      group: document.getElementById('ar-group').value.trim(), user: document.getElementById('ar-user').value.trim(),
      since: dateTs('ar-since', false), until: dateTs('ar-until', true), offset: String(offset),
    });
    const d = await getJSON('/archive', qs.toString());
    total = d.total || 0;
    categories = d.categories || {};
    const sel = document.getElementById('ar-category');
    if (sel.options.length <= 1) {
      sel.innerHTML = '<option value="">全部分类</option>' + Object.entries(categories)
        .map(([k, v]) => `<option value="${esc(k)}">${esc(v.internal || k)}（对外：${esc(v.display)}）</option>`).join('');
    }
    const items = d.items || [];
    document.getElementById('ar-list').innerHTML = items.length
      ? '<tr><th>时间</th><th>分类</th><th>群</th><th>用户</th><th>内容</th><th></th></tr>' + items.map(r =>
        `<tr><td class="nowrap muted">${esc(fmtTime(r.ts))}</td><td>${badge((categories[r.category] || {}).internal || r.category, 'err')}</td>`
        + `<td class="mono">${esc(r.group_no || r.group_openid || '私聊')}</td><td class="mono">${esc(r.user_qq || r.user_openid || '-')}</td>`
        + `<td><div class="msg-text">${esc((r.text || '').slice(0, 300))}</div>${r.images && r.images.length ? `<div class="hint">图片 ${r.images.length} 张</div>` : ''}</td>`
        + `<td><button class="btn small" data-archive="${r.id}">详情</button></td></tr>`).join('')
      : '<tr><td class="empty">没有符合条件的留档</td></tr>';
    document.getElementById('ar-page').textContent = total ? `第 ${offset + 1}–${Math.min(offset + PAGE, total)} 条，共 ${total} 条` : '';
    document.getElementById('ar-prev').disabled = offset <= 0;
    document.getElementById('ar-next').disabled = offset + PAGE >= total;
  }

  async function detail(id) {
    const r = await getJSON('/archive/detail', 'id=' + id);
    const imgs = (r.image_urls || []).map(u => `<img src="${esc(u)}" alt="" style="max-width:100%">`).join('');
    openModal(`<h3>留档 #${r.id}</h3><dl class="kv">`
      + [['时间', fmtTime(r.ts)], ['分类', (categories[r.category] || {}).internal || r.category], ['审核来源', r.reason],
         ['模型', r.model || '-'], ['群', (r.group_no || '') + ' ' + (r.group_openid || '私聊')],
         ['用户', (r.user_qq || '') + ' ' + (r.user_openid || '')], ['触发指令', r.command || '-']]
        .map(x => `<dt>${esc(x[0])}</dt><dd>${esc(x[1])}</dd>`).join('')
      + `</dl><div class="msg-text" style="max-height:none">${esc(r.text || '')}</div><div class="thumbs">${imgs}</div>`);
  }

  document.getElementById('ar-search').addEventListener('click', () => { offset = 0; load(); });
  document.getElementById('ar-prev').addEventListener('click', () => { offset = Math.max(0, offset - PAGE); load(); });
  document.getElementById('ar-next').addEventListener('click', () => { offset += PAGE; load(); });
  document.getElementById('tab-archive').addEventListener('click', e => {
    const id = e.target.dataset.archive;
    if (id) detail(id).catch(err => toast('加载失败：' + err.message, true));
  });
  TABS.archive = {load};
})();
