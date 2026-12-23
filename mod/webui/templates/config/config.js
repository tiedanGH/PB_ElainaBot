/* ──── 配置 ──── */
(function () {
  let data = null;

  const LAYOUT = [
    ['dry_run', 'pb_prefix'],
    ['group_whitelist'],
    ['self_bind', 'protected_qq'],
    ['onebot_port', 'onebot_token'],
    ['audit_provider_id', 'audit_model'],
    ['audit_timeout', 'audit_concurrency'],
    ['image_max_mb', 'image_total_mb'],
    ['local_image_dirs'],
    ['forward_single_height', 'forward_page_height', 'forward_max_images'],
  ];

  function fieldInput(f, value) {
    const id = 'cf-' + f.key;
    switch (f.kind) {
      case 'bool':
        return `<label class="switch"><input type="checkbox" id="${id}" ${value ? 'checked' : ''}><span class="slider"></span></label>`;
      case 'int':
        return `<input type="number" id="${id}" value="${esc(value)}" min="${f.min}" max="${f.max}">`;
      case 'lines': {
        const labels = data.group_labels || {};
        const text = (value || []).map(g => labels[g] ? `${g}  # ${labels[g]}` : g).join('\n');
        return `<textarea id="${id}" spellcheck="false" placeholder="每行一个 group_openid，# 之后可写备注">${esc(text)}</textarea>`;
      }
      case 'qqs':
        return `<textarea id="${id}" spellcheck="false" placeholder="每行一个 QQ 号">${esc((value || []).join('\n'))}</textarea>`;
      case 'paths':
        return `<textarea id="${id}" spellcheck="false" placeholder="每行一个绝对路径">${esc((value || []).join('\n'))}</textarea>`;
      case 'secret':
        return `<input type="text" id="${id}" value="${esc(value)}" autocomplete="off" spellcheck="false">`;
      default: {
        let list = '';
        if (f.key === 'audit_provider_id') {
          list = `<datalist id="${id}-list">${(data.providers || []).map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('')}</datalist>`;
        } else if (f.key === 'audit_model') {
          const models = new Set();
          (data.providers || []).forEach(p => (p.models || []).forEach(m => models.add(m)));
          list = `<datalist id="${id}-list">${[...models].map(m => `<option value="${esc(m)}">`).join('')}</datalist>`;
        }
        return `<input type="text" id="${id}" value="${esc(value)}" spellcheck="false" autocomplete="off"${list ? ` list="${id}-list"` : ''}>${list}`;
      }
    }
  }

  function fieldCell(f, value) {
    return `<div class="field"><label class="label" for="cf-${esc(f.key)}">${esc(f.label)}</label>${fieldInput(f, value)}`
         + (f.help ? `<div class="help">${esc(f.help)}</div>` : '')
         + `<div class="err-msg" id="cf-err-${esc(f.key)}"></div></div>`;
  }

  function renderForm() {
    const v = data.values;
    const byKey = Object.fromEntries(data.schema.map(f => [f.key, f]));
    const rows = LAYOUT.map(r => r.filter(k => byKey[k])).filter(r => r.length);
    const placed = new Set(rows.flat());
    data.schema.forEach(f => { if (!placed.has(f.key)) rows.push([f.key]); });
    document.getElementById('cf-form').innerHTML = rows.map(r =>
      `<div class="form-row cols-${r.length}">${r.map(k => fieldCell(byKey[k], v[k])).join('')}</div>`).join('');
    document.getElementById('cf-warnings').innerHTML = (data.warnings || []).map(w =>
      `<div class="notice warn">${esc(w)}</div>`).join('');
  }

  function renderHelpers() {
    const groups = data.groups || [];
    document.getElementById('cf-groups').innerHTML = groups.length
      ? '<tr><th>群名</th><th>group_openid</th><th>群号</th><th>状态</th><th></th></tr>'
        + groups.map(g => `<tr><td>${esc(g.group_name || '（未知群名）')}</td><td class="mono">${esc(g.group_openid)}</td>`
          + `<td class="mono">${esc(g.group_no || '')}${g.group_no ? '' : badge('未绑定', 'warn')}</td>`
          + `<td class="nowrap">${g.full === true ? badge('全量', 'ok') : (g.full === false ? badge('非全量', 'warn') : badge('全量未知'))}`
          + ` ${g.proactive === true ? badge('已授权主动', 'ok') : (g.proactive === false ? badge('未授权主动', 'warn') : badge('授权未知'))}</td>`
          + `<td class="nowrap">${g.whitelisted ? badge('白名单', 'ok')
              : `<button type="button" class="btn small" data-addgroup="${esc(g.group_openid)}" data-name="${esc(g.group_name || '')}">加入白名单</button>`}</td></tr>`).join('')
      : '<tr><td class="empty">还没有记录到群（PB 机器人在群里收到消息后出现）</td></tr>';
    document.getElementById('cf-overflow').textContent = JSON.stringify(data.overflow_connections || [], null, 2);
  }

  function collect() {
    const out = {};
    for (const f of data.schema) {
      const el = document.getElementById('cf-' + f.key);
      if (!el) continue;
      out[f.key] = f.kind === 'bool' ? el.checked : el.value;
    }
    return out;
  }

  async function load() {
    data = await getJSON('/config');
    renderForm();
    renderHelpers();
    document.getElementById('cf-state').textContent = '';
  }

  async function save() {
    const btn = document.getElementById('cf-save');
    const values = collect();
    if (data.values.dry_run && !values.dry_run && !confirm('关闭预演后，审核通过的消息会真实发送到 QQ。确定关闭？')) return;
    btn.disabled = true;
    document.querySelectorAll('#cf-form .err-msg').forEach(el => { el.textContent = ''; });
    try {
      const res = await postJSON('/config', {values});
      if (!res.ok) {
        const errs = res.errors || {};
        Object.entries(errs).forEach(([k, msg]) => {
          const el = document.getElementById('cf-err-' + k);
          if (el) el.textContent = msg;
        });
        toast('保存失败：' + (errs._ || '有字段不合法，请检查标红的项'), true);
        return;
      }
      toast('配置已保存并生效');
      await load();
    } catch (e) {
      toast('保存失败：' + e.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  document.getElementById('cf-save').addEventListener('click', save);
  document.getElementById('cf-reset').addEventListener('click', () => loadTab('config'));
  document.getElementById('tab-config').addEventListener('click', e => {
    const add = e.target.closest('[data-addgroup]');
    if (!add) return;
    const ta = document.getElementById('cf-group_whitelist');
    const lines = ta.value.split('\n').map(s => s.trim()).filter(Boolean);
    if (!lines.some(l => l.split('#')[0].trim() === add.dataset.addgroup)) {
      lines.push(add.dataset.addgroup + (add.dataset.name ? '  # ' + add.dataset.name : ''));
      ta.value = lines.join('\n');
    }
    document.getElementById('cf-state').textContent = '已加入群白名单，记得保存';
  });

  TABS.config = {load};
})();
