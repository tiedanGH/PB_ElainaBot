/* ──── 统计 ──── */
(function () {
  const KINDS = [['passed', '通过'], ['blocked', '拦截'], ['unavailable', '审核不可用'], ['cached', '缓存命中'], ['whitelist', '免审']];

  async function load() {
    const d = await getJSON('/stats');
    const days = {};
    (d.audit || []).forEach(r => { (days[r.day] = days[r.day] || {})[r.kind] = r.n; });
    const keys = Object.keys(days).sort().reverse();
    document.getElementById('st-audit').innerHTML = keys.length
      ? '<tr><th>日期</th>' + KINDS.map(k => `<th class="num">${k[1]}</th>`).join('') + '</tr>'
        + keys.map(day => `<tr><td>${esc(day)}</td>` + KINDS.map(k => `<td class="num">${fmtNum(days[day][k[0]] || 0)}</td>`).join('') + '</tr>').join('')
      : '<tr><td class="empty">还没有审核记录</td></tr>';
    const active = d.active || [];
    document.getElementById('st-active').innerHTML = active.length
      ? '<tr><th>日期</th><th>目标</th><th class="num">成功</th><th class="num">失败</th></tr>'
        + active.map(r => `<tr><td>${esc(r.day)}</td><td class="mono">${esc(r.label || r.target)}</td><td class="num">${fmtNum(r.ok)}</td>`
          + `<td class="num">${fmtNum(r.fail)}</td></tr>`).join('')
      : '<tr><td class="empty">还没有主动消息</td></tr>';
  }

  TABS.stats = {load};
})();
