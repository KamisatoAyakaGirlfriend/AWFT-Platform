(() => {
  'use strict';

  // AWFT_OVERVIEW_2026_V1
  let awft2026OriginalLabels;
  function awft2026UpdateLabels(account) {
    const subtitle = document.getElementById('pf-subtitle');
    const definition = document.querySelector('.pf-allocation .pf-definition');
    const method = document.querySelectorAll('.pf-buy-method p');
    const note = document.querySelector('.pf-buy-note');
    if (!awft2026OriginalLabels) awft2026OriginalLabels = {
      subtitle: subtitle?.textContent, definition: definition?.textContent,
      method: method[1]?.textContent, note: note?.textContent
    };
    const current = account.account_mode === 'annual_reset_next_open';
    if (subtitle) subtitle.textContent = current
      ? '年度獨立模擬 · 收盤決策、次日開盤成交 · 收盤估值 · 美元 USD'
      : awft2026OriginalLabels.subtitle;
    if (definition) definition.textContent = current
      ? '持股權重以當日收盤市值計算。明細表的交易現金流占比以昨日收盤價估算、不含費用；買入為負、賣出為正。帳戶現金則依實際模擬成交價格與費用計算。'
      : awft2026OriginalLabels.definition;
    if (method[1]) method[1].textContent = current
      ? '買入前三名依次日開盤的實際模擬成交金額排序；「占昨日總資產」採成交金額除以昨日收盤總資產。明細表的現金流占比則採昨日收盤價估算。'
      : awft2026OriginalLabels.method;
    if (note) note.textContent = current
      ? '此排名為所選日期的模擬成交結果，股數採模型的還原價格模擬單位。'
      : awft2026OriginalLabels.note;
  }

  const host = document.getElementById('portfolio-host');
  if (!host) return;
  const panel = document.createElement('div');
  panel.id = 'portfolio-panel';
  panel.setAttribute('aria-labelledby', 'pf-title');
  panel.innerHTML = `
    <header class="pf-header">
      <div><h2 id="pf-title">當日投資組合</h2>
        <p id="pf-subtitle">年度獨立回測 · 當日交易後狀態 · 美元 USD</p></div>
      <a class="pf-chart-link" href="#price-section">查看股價圖</a>
    </header>
    <div class="pf-body">
      <div id="pf-status" role="status" aria-live="polite"></div>
      <div id="pf-content" hidden>
        <section class="pf-stats" aria-label="帳戶摘要">
          <div><span>交易後總資產</span><strong id="pf-total">—</strong></div>
          <div><span>剩餘現金</span><strong id="pf-cash">—</strong></div>
          <div><span>剩餘現金占比</span><strong id="pf-cash-weight">—</strong></div>
        </section>
        <section class="pf-allocation" aria-label="持股與現金配置">
          <div class="pf-chart-heading"><div><h3>資產配置</h3>
            <p>前 8 大持股、其他持股與現金；合計 100%</p></div><span id="pf-held-count"></span></div>
          <div class="pf-chart-grid"><div id="pf-donut"></div>
            <div><div id="pf-legend" role="group" aria-label="資產配置橫條圖，共同刻度為占總資產的 0% 至 100%"></div>
              <p id="pf-selection-note" class="pf-muted"></p></div></div>
          <p class="pf-definition">持股權重是累積持股市值占總資產的比例。當日交易現金流占比不含手續費，以昨日總資產為基準，買入為負、賣出為正；兩者皆非報酬率。</p>
        </section>
        <section aria-label="全部股票明細">
          <div class="pf-table-heading"><h3>股票明細 <span id="pf-row-count"></span></h3>
            <div class="pf-tools"><label>顯示 <select id="pf-filter"><option value="all">全部股票</option>
              <option value="held">有持股</option><option value="traded">當日有交易</option></select></label>
              <label>排序 <select id="pf-sort"><option value="weight">持股權重由高到低</option>
              <option value="stock">股票代號 A–Z</option></select></label></div></div>
          <div class="pf-table-scroll" tabindex="0" aria-label="可捲動的股票明細">
            <table class="pf-table"><thead><tr><th scope="col">股票</th><th scope="col">當日動作</th>
              <th scope="col">當日交易股數</th><th scope="col">交易後持股數</th>
              <th scope="col">當日交易現金流占比</th><th scope="col">持股權重</th></tr></thead>
              <tbody id="pf-rows"></tbody></table></div>
          <p id="pf-table-empty" class="pf-muted" hidden>此篩選條件下沒有股票。</p>
          <p class="pf-definition">交易股數以股為單位；Hold 表示當日未交易，仍可能持有股票。股票權重加上現金占比為 100%，顯示四捨五入可能有微小差異。</p>
        </section>
      </div>
    </div>
    <footer class="pf-footer">
      <button type="button" id="pf-reload" class="pf-secondary">重新讀取</button></footer>`;
  host.append(panel);

  const el = id => document.getElementById(id);
  const controls = {date: el('selectTime'), model: el('model'), country: el('countrySelect'), stock: el('stockSelect')};
  let data = null;
  let request = null;
  let generation = 0;
  const money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', minimumFractionDigits: 2});
  const integer = new Intl.NumberFormat('en-US', {maximumFractionDigits: 0});
  const percent = (n, signed = false, digits = 2) => {
    if (!Number.isFinite(n)) return '資料不足';
    const v = Number((n * 100).toFixed(digits));
    return `${signed && v > 0 ? '+' : ''}${v.toFixed(digits)}%`;
  };
  const allocationPercent = n => Number.isFinite(n) && n > 0 && n < 0.0001
    ? '小於 0.01%' : percent(n);
  const currentStock = () => (controls.stock?.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  const isAWFT = () => controls.model?.value === 'reinforce' && controls.country?.value === 'us';
  const text = (id, value) => { el(id).textContent = value; };

  const selectionKey = () => [controls.country.value, controls.model.value, controls.date.value].join('|');

  function showSelectionState(message) {
    generation++;
    request?.abort();
    request = null;
    data = null;
    panel.setAttribute('aria-busy', 'false');
    el('pf-content').hidden = true;
    el('pf-status').hidden = false;
    el('pf-status').className = 'pf-empty';
    text('pf-title', '當日投資組合');
    text('pf-subtitle', isAWFT() ? '年度獨立回測 · 當日交易後狀態 · 美元 USD' : '');
    el('pf-subtitle').hidden = !isAWFT();
    text('pf-status', message);
    el('pf-reload').disabled = true;
  }

  function syncPortfolio() {
    if (!controls.country.value || !controls.model.value) {
      showSelectionState('請在上方選擇市場、模型與查詢日期。');
      return;
    }
    if (!isAWFT()) {
      showSelectionState('投資組合目前提供美國股票 AWFT 回測。請在上方選擇「美國」與「AWFT」；其他模型的個股資料可在下方股價圖查看。');
      return;
    }
    if (!controls.date.value) {
      showSelectionState('請在上方選擇查詢日期，這裡會自動顯示當日總資產、資產配置與全部股票明細。');
      return;
    }
    load();
  }

  function renderTable() {
    if (!data) return;
    const filter = el('pf-filter').value;
    let rows = data.rows.filter(r => filter === 'all' || (filter === 'held' ? r.holdings > 0 : r.executed_shares !== 0));
    rows = [...rows].sort(el('pf-sort').value === 'stock'
      ? (a, b) => a.stock.localeCompare(b.stock)
      : (a, b) => b.portfolio_weight - a.portfolio_weight || a.stock.localeCompare(b.stock));
    const body = el('pf-rows');
    body.replaceChildren();
    for (const r of rows) {
      const tr = document.createElement('tr');
      const selected = r.stock === currentStock();
      tr.classList.toggle('pf-selected-row', selected);
      const values = [r.stock, r.signal, `${integer.format(Math.abs(r.executed_shares))} 股`,
        `${integer.format(r.holdings)} 股`, percent(r.cash_flow_ratio, true), allocationPercent(r.portfolio_weight)];
      for (let i = 0; i < values.length; i++) {
        const td = document.createElement(i === 0 ? 'th' : 'td');
        if (i === 0) {
          td.scope = 'row';
          td.textContent = values[i];
          if (selected) {
            const badge = document.createElement('span'); badge.className = 'pf-current';
            badge.textContent = '目前'; td.append(badge);
          }
        } else if (i === 1) {
          const badge = document.createElement('span'); badge.className = `pf-action pf-${r.signal.toLowerCase()}`;
          badge.textContent = r.signal; td.append(badge);
        } else {
          td.textContent = values[i];
          if (i === 4) td.className = r.cash_flow_ratio < 0 ? 'pf-outflow' : r.cash_flow_ratio > 0 ? 'pf-inflow' : 'pf-zero';
        }
        tr.append(td);
      }
      body.append(tr);
    }
    text('pf-row-count', `${rows.length} / ${data.rows.length}`);
    el('pf-table-empty').hidden = rows.length !== 0;
  }

  function renderDonut() {
    const ns = 'http://www.w3.org/2000/svg';
    const svgNode = (tag, attrs = {}) => {
      const n = document.createElementNS(ns, tag);
      Object.entries(attrs).forEach(([key, value]) => n.setAttribute(key, String(value)));
      return n;
    };
    const colors = ['#2563eb', '#10a3a0', '#8b5cf6', '#f59e0b', '#ec6b91', '#4d8bca', '#72a649', '#ad795c'];
    const held = [...data.rows].filter(r => r.portfolio_weight > 0)
      .sort((a, b) => b.portfolio_weight - a.portfolio_weight || a.stock.localeCompare(b.stock));
    const slices = held.slice(0, 8).map((r, i) => ({label: r.stock, weight: r.portfolio_weight, color: colors[i], members: [r.stock]}));
    const others = held.slice(8);
    if (others.length) slices.push({label: `其他持股（${others.length} 檔）`, weight: others.reduce((sum, r) => sum + r.portfolio_weight, 0), color: '#a7b5c8', members: others.map(r => r.stock)});
    if (data.summary.cash_weight > 0) slices.push({label: '剩餘現金', weight: data.summary.cash_weight, color: '#e0e6ed', members: []});

    const svg = svgNode('svg', {viewBox: '0 0 320 320', role: 'group', 'aria-label': '股票與現金配置環圈圖，區塊可用鍵盤聚焦查看比例'});
    const centerLabel = svgNode('text', {x: 160, y: 148, 'text-anchor': 'middle', class: 'pf-svg-label'});
    const centerValue = svgNode('text', {x: 160, y: 185, 'text-anchor': 'middle', class: 'pf-svg-value'});
    const center = svgNode('g', {'pointer-events': 'none'}); center.append(centerLabel, centerValue);
    const defaultCenter = () => { centerLabel.textContent = '總資產配置'; centerValue.textContent = '100%'; };
    defaultCenter();
    const legend = el('pf-legend'); legend.replaceChildren();
    const axis = document.createElement('div'); axis.className = 'pf-bars-axis'; axis.setAttribute('aria-hidden', 'true');
    const axisLabel = document.createElement('span'); axisLabel.textContent = '配置項目';
    const ticks = document.createElement('span'); ticks.className = 'pf-bar-ticks';
    for (const tick of ['0%', '50%', '100%']) {
      const label = document.createElement('span'); label.textContent = tick; ticks.append(label);
    }
    const axisValue = document.createElement('span'); axisValue.className = 'pf-bar-axis-value'; axisValue.textContent = '占比';
    axis.append(axisLabel, ticks, axisValue); legend.append(axis);
    let offset = 0;
    for (const slice of slices) {
      const selected = slice.members.includes(currentStock());
      const circle = svgNode('circle', {
        cx: 160, cy: 160, r: 111, fill: 'none', stroke: slice.color, 'stroke-width': 42,
        pathLength: 100, 'stroke-dasharray': `${slice.weight * 100} ${100 - slice.weight * 100}`,
        'stroke-dashoffset': -offset * 100, transform: 'rotate(-90 160 160)',
        tabindex: 0, class: 'pf-slice',
        'aria-label': `${slice.label}：${allocationPercent(slice.weight)}${selected ? '，包含目前選取股票' : ''}`,
      });
      const title = svgNode('title');
      title.textContent = `${slice.label} ${allocationPercent(slice.weight)}${slice.members.length > 1 ? '\n' + slice.members.join('、') : ''}`;
      circle.append(title);
      const item = document.createElement('button'); item.type = 'button';
      item.className = `pf-legend-item${selected ? ' pf-legend-selected' : ''}`;
      item.setAttribute('aria-label', `${slice.label}，占總資產 ${allocationPercent(slice.weight)}${selected ? '，包含目前選取股票' : ''}`);
      const label = document.createElement('span'); label.className = 'pf-bar-label'; label.textContent = slice.label;
      const track = document.createElement('span'); track.className = 'pf-bar-track'; track.setAttribute('aria-hidden', 'true');
      const fill = document.createElement('span'); fill.className = 'pf-bar-fill';
      // Use actual weights on a common 0–100% scale, without inflating tiny holdings.
      fill.style.width = `${Math.max(0, Math.min(100, slice.weight * 100))}%`;
      fill.style.backgroundColor = slice.color;
      if (slice.members.length === 0) fill.classList.add('pf-bar-cash');
      track.append(fill);
      const value = document.createElement('strong'); value.className = 'pf-bar-value'; value.textContent = allocationPercent(slice.weight);
      item.append(label, track, value);
      item.title = title.textContent;
      const show = () => { centerLabel.textContent = slice.label; centerValue.textContent = allocationPercent(slice.weight); circle.classList.add('pf-slice-active'); item.classList.add('pf-bar-active'); };
      const hide = () => { defaultCenter(); circle.classList.remove('pf-slice-active'); item.classList.remove('pf-bar-active'); };
      for (const node of [circle, item]) {
        node.addEventListener('mouseenter', show); node.addEventListener('mouseleave', hide);
        node.addEventListener('focus', show); node.addEventListener('blur', hide);
      }
      item.addEventListener('click', show);
      svg.append(circle); legend.append(item); offset += slice.weight;
    }
    svg.append(center);
    el('pf-donut').replaceChildren(svg);
    const selectedRow = data.rows.find(r => r.stock === currentStock());
    let note = '';
    if (selectedRow) {
      note = `目前選取 ${selectedRow.stock}：持股權重 ${allocationPercent(selectedRow.portfolio_weight)}。`;
      if (others.some(r => r.stock === selectedRow.stock)) note += '圖中歸在「其他持股」，完整資料見下方明細。';
      else if (selectedRow.portfolio_weight === 0) note += '目前無持股，環圈圖不繪製 0% 區塊。';
    } else if (currentStock()) note = '目前選取的股票不在這個 30 檔回測投資組合中。';
    text('pf-selection-note', note);
  }

  function render() {
    awft2026UpdateLabels(data);
    text('pf-total', money.format(data.summary.total_asset));
    text('pf-cash', money.format(data.summary.cash));
    text('pf-cash-weight', allocationPercent(data.summary.cash_weight));
    const c = data.summary.action_counts;
    text('pf-held-count', `持有 ${data.summary.held_count} 檔 · Buy ${c.Buy} / Sell ${c.Sell} / Hold ${c.Hold}`);
    renderDonut(); renderTable();
  }

  async function load() {
    if (!isAWFT() || !controls.date.value) return;
    request?.abort();
    const controller = new AbortController(); request = controller;
    const id = ++generation;
    const date = controls.date.value;
    const key = selectionKey();
    data = null;
    text('pf-title', `AWFT 投資組合 · ${date}`);
    text('pf-subtitle', '年度獨立回測 · 當日交易後狀態 · 美元 USD');
    el('pf-subtitle').hidden = false;
    el('pf-content').hidden = true;
    el('pf-status').hidden = false;
    el('pf-status').className = 'pf-loading';
    text('pf-status', '正在讀取當日 30 檔股票與帳戶配置…');
    panel.setAttribute('aria-busy', 'true');
    el('pf-reload').disabled = true;
    try {
      const query = new URLSearchParams({date, model: controls.model.value, country: controls.country.value});
      const response = await fetch(`get_portfolio.php?${query}`, {cache: 'no-store', signal: controller.signal});
      let result;
      try { result = await response.json(); } catch { throw new Error('伺服器未回傳有效資料，請確認 Apache 已啟動，且 get_portfolio.php 已放好。'); }
      if (id !== generation || key !== selectionKey() || !isAWFT()) return;
      if (!response.ok || result.error) throw new Error(result.error || `資料讀取失敗（HTTP ${response.status}）。`);
      if (result.status === 'empty') {
        el('pf-status').className = 'pf-empty'; text('pf-status', result.message); return;
      }
      if (result.status !== 'ok' || result.date !== date || result.rows?.length !== 30 || !result.summary) {
        throw new Error('投資組合資料不完整，請確認更新包與回測資料一致。');
      }
      data = result;
      render();
      el('pf-status').hidden = true;
      el('pf-content').hidden = false;
    } catch (error) {
      if (error.name === 'AbortError' || id !== generation) return;
      el('pf-status').className = 'pf-error'; text('pf-status', error.message);
    } finally {
      if (id === generation) { panel.setAttribute('aria-busy', 'false'); el('pf-reload').disabled = false; }
    }
  }

  el('pf-reload').addEventListener('click', syncPortfolio);
  el('pf-filter').addEventListener('change', renderTable);
  el('pf-sort').addEventListener('change', renderTable);
  for (const control of [controls.date, controls.model, controls.country]) {
    control.addEventListener('change', syncPortfolio);
  }
  const updateSelectedStock = () => { if (data) { renderDonut(); renderTable(); } };
  controls.stock.addEventListener('change', updateSelectedStock);
  new MutationObserver(updateSelectedStock).observe(controls.stock, {childList: true});
  syncPortfolio();
})();
