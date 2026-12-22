/* ──── 概览 ──── */
(function () {
  function stat(label, value, hint, cls) {
    return `<div class="stat ${cls || ''}"><div class="label">${esc(label)}</div><div class="value">${value}</div>`
         + (hint ? `<div class="hint">${esc(hint)}</div>` : '') + '</div>';
  }

  async function load() {
    const d = await getJSON('/overview');
    document.getElementById('ov-warnings').innerHTML = (d.warnings || []).map(w => `<div class="notice warn">${esc(w)}</div>`).join('');
    const t = d.today || {}, a = t.audit || {};
    document.getElementById('ov-cards').innerHTML = [
      stat('发送模式', d.dry_run ? '预演' : '真实发送', d.dry_run ? '照常审核，不向官方发送' : '审核通过后发送'),
      stat('版本', 'v' + esc(d.version || '-'), 'PB 端前缀 ' + (d.pb_prefix || '')),
      stat('今日审核通过', fmtNum(a.passed || 0), '缓存命中 ' + fmtNum(a.cached || 0)),
      stat('今日拦截', fmtNum(a.blocked || 0), '审核不可用 ' + fmtNum(a.unavailable || 0)),
      stat('今日免审', fmtNum(a.whitelist || 0), '本插件固定提示与模板白名单'),
      stat('今日主动消息', fmtNum((t.active || {}).ok || 0), '失败 ' + fmtNum((t.active || {}).fail || 0)),
    ].join('');
    const bots = d.bots || [];
    document.getElementById('ov-bots').innerHTML = bots.length
      ? '<tr><th>机器人</th><th>appid</th><th>robot_qq</th><th>Overflow</th><th>连接地址</th></tr>'
        + bots.map(b => `<tr><td>${esc(b.name || '-')}</td><td class="mono">${esc(b.appid)}</td>`
          + `<td class="mono">${esc(b.robot_qq || '')}${b.robot_qq ? '' : badge('未配置', 'err')}</td>`
          + `<td>${b.connected ? badge('已连接', 'ok') + ` <span class="hint">${esc(fmtTime(b.connected_at))}</span>` : badge('未连接', 'warn')}</td>`
          + `<td class="mono">${esc(b.url)}</td></tr>`).join('')
      : '<tr><td class="empty">本插件还没有绑定机器人：在框架「插件管理 → 机器人绑定」里把本插件绑定到 PB 专用的机器人</td></tr>';
    const au = d.audit || {}, ep = d.endpoint || {}, fo = d.fonts || {};
    document.getElementById('ov-audit').innerHTML = [
      ['审核口径', au.prompt_ok ? badge(au.prompt_override ? '使用本地覆盖' : '使用仓库版本', 'ok')
                                  + ` <span class="mono">${esc(au.prompt_file)}</span>` : badge('缺失，全部拦截', 'err')],
      ['中央 LLM', au.llm_available ? badge('可用', 'ok') : (au.llm_loaded ? badge('不可用', 'err') : badge('未加载', 'err'))],
      ['模板白名单', fmtNum(au.templates || 0) + ' 条' + (au.templates ? '' : '（清单缺失或读取失败，PB 回复整条送审）')],
      ['判定缓存', fmtNum(au.cache_size || 0) + ' 条'],
      ['转发长图字体', fo.name ? badge(fo.name, 'ok') + (fo.emoji ? '' : ' <span class="hint">没有彩色表情字体，表情可能显示不出来</span>')
                              : badge('未找到中文字体，转发消息无法发送', 'err')],
      ['OneBot 端点', ep.running ? badge('运行中', 'ok') + ` <span class="mono">${esc(ep.host)}:${esc(ep.port)}</span>`
                                 : badge(ep.error ? '启动失败：' + ep.error : '未运行', 'err')],
    ].map(r => `<dt>${esc(r[0])}</dt><dd>${r[1]}</dd>`).join('');
    const pool = d.pool || [];
    document.getElementById('ov-pool').innerHTML = pool.length
      ? '<tr><th>目标</th><th class="num">凭证</th><th class="num">剩余次数</th><th>最早过期</th></tr>'
        + pool.map(p => `<tr><td class="mono">${esc(p.label || p.key)}</td><td class="num">${p.refs}</td>`
          + `<td class="num">${p.remaining}</td><td class="muted">${esc(fmtTime(p.next_expire))}</td></tr>`).join('')
      : '<tr><td class="empty">池里没有可用的被动凭证（收到消息后自动登记）</td></tr>';
  }

  TABS.overview = {load};
})();
