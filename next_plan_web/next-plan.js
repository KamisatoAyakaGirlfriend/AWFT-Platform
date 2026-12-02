(() => {
  'use strict';
  const currentSection = document.getElementById('portfolio-section');
  if (!currentSection) return;
  const el = id => document.getElementById(id);
  const controls = {date: el('selectTime'), country: el('countrySelect'), model: el('model')};
  const switcher = document.createElement('div');
  switcher.id = 'np-switcher';
  switcher.innerHTML = `<div class="np-view-buttons" role="group" aria-label="投資組合查看方式">
    <button type="button" id="np-view-current" aria-pressed="true">已完成投資組合</button>
    <button type="button" id="np-view-plan" aria-pressed="false">下一交易日計畫 <span>2026</span></button></div>
    <p id="np-view-hint">查詢日期對應美國交易日期。</p>`;
  const section = document.createElement('section');
  section.id = 'next-plan-section'; section.className = 'dashboard-section'; section.hidden = true;
  section.setAttribute('aria-labelledby', 'np-title');
  section.innerHTML = `<div class="np-panel">
    <header class="np-header"><div><p class="np-eyebrow">AWFT · 收盤決策，下一交易日開盤模擬執行</p>
      <h2 id="np-title">下一交易日操作計畫</h2><p id="np-subtitle">選擇預計交易日，查看前一交易日收盤後產生的計畫。</p></div>
      <div class="np-header-tools"><button type="button" id="np-latest">最新已發布計畫</button><button type="button" id="np-reload">重新讀取</button></div></header>
    <div class="np-body"><p id="np-status" role="status" aria-live="polite"></p>
      <div id="np-content" hidden>
        <div id="np-meta" class="np-meta"></div><p id="np-record-note" class="np-record-note"></p>
        <div class="np-stats"><div><span>按參考價試算總資產</span><strong id="np-equity"></strong></div>
          <div><span>預估操作後現金</span><strong id="np-cash"></strong></div><div><span>預估交易費用</span><strong id="np-fees"></strong></div></div>
        <section class="np-candidates" aria-labelledby="np-candidate-title"><h3 id="np-candidate-title">買入候選前三名</h3>
          <p class="np-muted">依模型正向 action 排序；列出模型要求與參考價下可買股數。</p><div id="np-candidates"></div></section>
        <section class="np-allocation" aria-labelledby="np-allocation-title"><div class="np-heading"><div><h3 id="np-allocation-title">預估操作後資產配置</h3>
          <p class="np-muted">以決策日收盤價試算，前 8 大持股、其他持股與現金合計 100%。</p></div><span id="np-held"></span></div>
          <div class="np-chart-grid"><div id="np-donut"></div><div id="np-bars" aria-label="預估配置占總資產比例"></div></div>
          <p class="np-note">圓環圖是參考價下的試算配置。下一交易日開盤價尚未確定，實際模擬成交股數、現金與配置可能不同。已發布計畫保留原始版本；完成結果依更新後行情計算，兩者可能有差異。</p></section>
        <section class="np-details" aria-labelledby="np-details-title"><div class="np-heading"><h3 id="np-details-title">30 檔股票操作計畫</h3>
          <label>顯示 <select id="np-filter"><option value="all">全部股票</option><option value="buy">預計買入</option><option value="sell">預計賣出</option><option value="held">預估有持股</option></select></label></div>
          <div class="np-table-scroll" tabindex="0" aria-label="可橫向捲動的操作計畫明細"><table><thead><tr><th>股票</th><th>模型 action</th><th>操作計畫</th><th>要求股數</th><th>參考價下股數</th><th>參考收盤價</th><th>預估操作後持股</th><th>預估配置</th><th>試算說明</th></tr></thead><tbody id="np-rows"></tbody></table></div>
          <p class="np-note">賣出先於買入；買入按要求股數由高到低處理，同股數依模型固定股票順序。現金不足會縮減買入，無持股不賣出。股數沿用原模型的還原價格模擬單位。</p></section>
      </div></div></div>`;
  currentSection.before(switcher, section);
  let mode = 'current', plan = null, request = null, generation = 0;
  const money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const integer = new Intl.NumberFormat('en-US', {maximumFractionDigits: 0});
  const percent = value => value > 0 && value < .0001 ? '小於 0.01%' : `${(value * 100).toFixed(2)}%`;
  const stamp = value => new Intl.DateTimeFormat('zh-TW', {timeZone: 'Asia/Taipei', dateStyle: 'medium', timeStyle: 'short', hour12: false}).format(new Date(value));
  const reasons = {hold: '維持持股', estimated: '參考價下可執行', insufficient_cash: '現金不足，參考價下無法買入', partial_insufficient_cash: '現金不足，已縮減預估買入', no_position: '目前無持股可賣', partial_no_position: '預估僅賣出現有持股'};
  const text = (id, value) => { el(id).textContent = value; };
  const isAWFT = () => controls.country.value === 'us' && controls.model.value === 'reinforce';
  const preview = (stock, trigger) => window.PortfolioStockPreview?.open({stock, trigger, date: plan.source_date, country: 'us', model: 'reinforce'});
  const stockButton = stock => {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'np-stock'; b.textContent = stock;
    b.setAttribute('aria-label', `查看 ${stock} 決策日股價圖`);
    b.addEventListener('click', () => preview(stock, b)); return b;
  };
  function message(value, error = false) {
    plan = null; el('np-content').hidden = true; el('np-status').hidden = false;
    el('np-status').classList.toggle('np-error', error); text('np-status', value);
    text('np-title', '下一交易日操作計畫');
    text('np-subtitle', '選擇預計交易日，查看前一交易日收盤後產生的計畫。');
  }
  function syncView() {
    const available = isAWFT(); switcher.hidden = !available;
    document.body.classList.toggle('np-plan-mode', available && mode === 'plan');
    section.hidden = !available || mode !== 'plan';
    el('np-view-current').setAttribute('aria-pressed', String(mode === 'current'));
    el('np-view-plan').setAttribute('aria-pressed', String(mode === 'plan'));
    text('np-view-hint', mode === 'plan' ? '查詢日期＝預計執行的美國交易日；資料來自前一交易日收盤。' : '查詢日期對應美國交易日期。');
    generation++; request?.abort(); request = null;
    section.setAttribute('aria-busy', 'false');
    if (available && mode === 'plan') load(false);
  }
  function setMode(value) { mode = value; syncView(); }
  function renderTable() {
    if (!plan) return;
    const filter = el('np-filter').value;
    const rows = plan.rows.filter(r => filter === 'all' || (filter === 'buy' ? r.requested_units > 0 : filter === 'sell' ? r.requested_units < 0 : r.estimated_holdings > 0));
    const body = el('np-rows'); body.replaceChildren();
    for (const row of rows) {
      const tr = document.createElement('tr');
      const values = [row.stock, row.model_action.toFixed(4), row.requested_units > 0 ? '預計買入' : row.requested_units < 0 ? '預計賣出' : '維持',
        integer.format(Math.abs(row.requested_units)), integer.format(Math.abs(row.estimated_units)), money.format(row.reference_price),
        integer.format(row.estimated_holdings), percent(row.estimated_weight), reasons[row.estimate_reason] + (row.risk_override ? '；風控覆寫' : '')];
      values.forEach((value, i) => {
        const td = document.createElement(i === 0 ? 'th' : 'td');
        if (i === 0) { td.scope = 'row'; td.append(stockButton(row.stock)); }
        else td.textContent = value;
        if (i === 2) td.className = row.requested_units > 0 ? 'np-buy' : row.requested_units < 0 ? 'np-sell' : '';
        tr.append(td);
      }); body.append(tr);
    }
    if (!rows.length) { const tr = document.createElement('tr'), td = document.createElement('td'); td.colSpan = 9; td.textContent = '此篩選條件下沒有股票。'; tr.append(td); body.append(tr); }
  }
  function renderCandidates() {
    const box = el('np-candidates'); box.replaceChildren();
    const rows = [...plan.rows].filter(r => r.requested_units > 0).sort((a, b) => b.model_action - a.model_action || plan.rows.indexOf(a) - plan.rows.indexOf(b)).slice(0, 3);
    if (!rows.length) { const p = document.createElement('p'); p.className = 'np-muted'; p.textContent = plan.rows.some(r => r.risk_override) ? '本次風控已覆寫模型要求，沒有買入候選。' : '本次沒有達到整股要求的買入候選。'; box.append(p); return; }
    rows.forEach((row, i) => {
      const card = document.createElement('article'); card.className = 'np-candidate';
      const title = document.createElement('div'); title.className = 'np-candidate-title';
      const rank = document.createElement('span'); rank.textContent = `0${i + 1}`; title.append(rank, stockButton(row.stock));
      const action = document.createElement('p'); action.textContent = `模型 action ${row.model_action.toFixed(4)} · 要求買入 ${integer.format(row.requested_units)} 股`;
      const qty = document.createElement('strong'); qty.textContent = `參考價下預估可買 ${integer.format(row.estimated_units)} 股`;
      const reference = document.createElement('p'); reference.textContent = `參考收盤價 ${money.format(row.reference_price)} · 預估金額 ${money.format(row.estimated_units * row.reference_price)}（另計費用）`;
      const reason = document.createElement('p'); reason.className = 'np-candidate-reason'; reason.textContent = reasons[row.estimate_reason];
      card.append(title, action, qty, reference, reason); box.append(card);
    });
  }
  function renderDonut() {
    const held = plan.rows.filter(r => r.estimated_weight > 0).sort((a, b) => b.estimated_weight - a.estimated_weight || a.stock.localeCompare(b.stock));
    const colors = ['#2563eb', '#0fa3a0', '#8b5cf6', '#f59e0b', '#ec6b91', '#4d8bca', '#72a649', '#ad795c'];
    const slices = held.slice(0, 8).map((r, i) => ({label: r.stock, weight: r.estimated_weight, color: colors[i], stock: r.stock}));
    if (held.length > 8) slices.push({label: `其他持股（${held.length - 8} 檔）`, weight: held.slice(8).reduce((s, r) => s + r.estimated_weight, 0), color: '#a7b5c8'});
    if (plan.summary.estimated_cash_weight > 0) slices.push({label: '預估剩餘現金', weight: plan.summary.estimated_cash_weight, color: '#e0e6ed'});
    const ns = 'http://www.w3.org/2000/svg';
    const node = (name, attrs) => { const n = document.createElementNS(ns, name); Object.entries(attrs || {}).forEach(([k, v]) => n.setAttribute(k, String(v))); return n; };
    const svg = node('svg', {viewBox: '0 0 320 320', role: 'group', 'aria-label': '以決策日收盤價試算的預估配置圓環圖'});
    const label = node('text', {x: 160, y: 150, 'text-anchor': 'middle', class: 'np-svg-label'});
    const value = node('text', {x: 160, y: 185, 'text-anchor': 'middle', class: 'np-svg-value'});
    const reset = () => { label.textContent = '預估資產配置'; value.textContent = '100%'; };
    reset(); const bars = el('np-bars'); bars.replaceChildren();
    const axis = document.createElement('div'); axis.className = 'np-bars-axis'; axis.innerHTML = '<span>預估配置</span><span>0%<i>50%</i>100%</span><span>占比</span>'; bars.append(axis);
    let offset = 0;
    for (const slice of slices) {
      const circle = node('circle', {cx: 160, cy: 160, r: 112, fill: 'none', stroke: slice.color, 'stroke-width': 44,
        pathLength: 100, 'stroke-dasharray': `${slice.weight * 100} ${100 - slice.weight * 100}`, 'stroke-dashoffset': -offset * 100,
        transform: 'rotate(-90 160 160)', tabindex: 0, role: 'img', 'aria-label': `${slice.label} ${percent(slice.weight)}`});
      const focus = () => { label.textContent = slice.label; value.textContent = percent(slice.weight); };
      circle.addEventListener('mouseenter', focus); circle.addEventListener('focus', focus); circle.addEventListener('mouseleave', reset); circle.addEventListener('blur', reset);
      svg.append(circle); offset += slice.weight;
      const row = document.createElement('div'); row.className = 'np-bar-row';
      const name = document.createElement('span'); name.className = 'np-bar-name'; const swatch = document.createElement('b'); swatch.style.backgroundColor = slice.color;
      name.append(swatch, slice.stock ? stockButton(slice.stock) : document.createTextNode(slice.label));
      const track = document.createElement('span'); track.className = 'np-bar-track'; const fill = document.createElement('span'); fill.style.width = `${slice.weight * 100}%`; fill.style.backgroundColor = slice.color; track.append(fill);
      const number = document.createElement('span'); number.className = 'np-bar-value'; number.textContent = percent(slice.weight); row.append(name, track, number); bars.append(row);
    }
    const center = node('g', {'pointer-events': 'none'}); center.append(label, value); svg.append(center); el('np-donut').replaceChildren(svg);
  }
  function render(data) {
    if (!Array.isArray(data.rows) || data.rows.length !== 30 || data.rows.some(r => !Number.isFinite(r.estimated_weight) || r.estimated_weight < 0)) throw new Error('計畫資料不完整，請重新讀取。');
    plan = data; el('np-status').hidden = true; el('np-content').hidden = false;
    text('np-title', `AWFT 操作計畫 · ${plan.target_date}`);
    text('np-subtitle', `預計於美股 ${plan.target_date} 開盤模擬執行；參考資料截至 ${plan.source_date} 收盤。`);
    const meta = el('np-meta'); meta.replaceChildren();
    for (const [name, content] of [['資料依據', `${plan.source_date} 美股收盤`], ['預計執行', `${plan.target_date} 美股開盤`], ['紀錄建立', `${stamp(plan.generated_at_utc)} 台灣時間`]]) {
      const item = document.createElement('div'), small = document.createElement('span'), strong = document.createElement('strong'); small.textContent = name; strong.textContent = content; item.append(small, strong); meta.append(item);
    }
    text('np-record-note', plan.record_type === 'historical_reconstruction'
      ? '歷史重建：這份計畫使用當時收盤帳戶與決策重建，並非當年實際提前公布的紀錄；未使用目標日成交價試算。'
      : plan.execution_state === 'before_open' ? '收盤後發布紀錄 · 尚未到預計開盤時間。本頁顯示操作計畫，尚未成交。'
      : '收盤後發布紀錄 · 目標交易時段已開始。本頁保留原計畫；實際模擬結果請查看已完成投資組合。');
    text('np-equity', money.format(plan.summary.estimated_equity)); text('np-cash', money.format(plan.summary.estimated_cash)); text('np-fees', money.format(plan.summary.estimated_fees));
    text('np-held', `預估持有 ${plan.summary.held_count} 檔 · 買入要求 ${plan.summary.buy_requests} 檔／賣出要求 ${plan.summary.sell_requests} 檔`);
    renderCandidates(); renderDonut(); renderTable();
  }
  async function load(latest) {
    generation++; const serial = generation; request?.abort(); request = new AbortController();
    if (!latest && !controls.date.value) { message('請選擇預計交易日，或按「最新已發布計畫」。'); return; }
    section.setAttribute('aria-busy', 'true'); message('正在讀取操作計畫…');
    try {
      const query = new URLSearchParams(latest ? {action: 'latest'} : {date: controls.date.value});
      const response = await fetch(`get_next_plan.php?${query}`, {signal: request.signal, cache: 'no-store'});
      const data = await response.json();
      if (serial !== generation || mode !== 'plan' || !isAWFT()) return;
      if (!response.ok || data.error) throw new Error(data.error || '計畫暫時無法讀取。');
      if (data.status !== 'ok') { message(data.message || '目前沒有可用計畫。'); return; }
      if (latest && controls.date.value !== data.target_date) {
        // Commit the target session, never the source session, to the common date picker.
        controls.date.value = data.target_date;
        controls.date.dispatchEvent(new Event('input', {bubbles: true}));
        controls.date.dispatchEvent(new Event('change', {bubbles: true}));
        return;
      }
      render(data);
    } catch (error) { if (error.name !== 'AbortError' && serial === generation) message(error.message || '連線未完成，請重新讀取。', true); }
    finally { if (serial === generation) section.setAttribute('aria-busy', 'false'); }
  }
  el('np-view-current').addEventListener('click', () => setMode('current'));
  el('np-view-plan').addEventListener('click', () => setMode('plan'));
  el('np-reload').addEventListener('click', () => load(false));
  el('np-latest').addEventListener('click', () => load(true));
  el('np-filter').addEventListener('change', renderTable);
  for (const control of Object.values(controls)) control.addEventListener('change', syncView);
  syncView();
})();
