(() => {
  'use strict';
  const el = id => document.getElementById(id);
  if (!el('simulation-form')) return;
  const form = el('simulation-form'), start = el('sim-start'), end = el('sim-end');
  const status = el('sim-status'), run = el('sim-run');
  const money = value => new Intl.NumberFormat('en-US', {style:'currency',currency:'USD',minimumFractionDigits:2,maximumFractionDigits:2}).format(value);
  const pct = value => `${(value * 100).toFixed(2)}%`;
  const esc = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const signed = value => `${value > 0 ? '+' : ''}${money(value)}`;
  const color = value => value > 0 ? 'sim-positive' : value < 0 ? 'sim-negative' : '';
  const cell = (value, cls='') => `<td class="${cls}">${esc(value)}</td>`;
  const stockLink = stock => `<button type="button" class="sim-stock-link" data-stock="${esc(stock)}">${esc(stock)}</button>`;
  let metadata = null, result = null, period = '3', page = 0, dayIndex = 0;
  let runRequest = null, stockRequest = null, generation = 0, stockGeneration = 0;
  let stockCache = new Map(), lastBars = null, chartCleanups = [];
  const chartNamespace = 'http://www.w3.org/2000/svg';
  function node(name, attrs={}, content) {
    const n = document.createElementNS(chartNamespace,name);
    for(const [k,v] of Object.entries(attrs)) n.setAttribute(k,String(v));
    if(content !== undefined) n.textContent = content;
    return n;
  }
  function announce(message='', error=false) { status.textContent=message; status.classList.toggle('sim-error',error); }
  function busy(active) { run.disabled=active; run.textContent=active?'模型正在計算…':'開始模擬'; form.setAttribute('aria-busy',String(active)); }
  function selectPeriod(value) {
    period=String(value);
    document.querySelectorAll('[data-months]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.months===period)));
  }
  function addMonths(value, months) {
    const [y,m,d]=value.split('-').map(Number);
    const first=new Date(Date.UTC(y,m-1+months,1,12));
    const last=new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth()+1,0,12)).getUTCDate();
    return `${first.getUTCFullYear()}-${String(first.getUTCMonth()+1).padStart(2,'0')}-${String(Math.min(d,last)).padStart(2,'0')}`;
  }
  function syncEnd() {
    if(start.value && period!=='custom') { end.value=addMonths(start.value,Number(period)); end.dispatchEvent(new Event('change')); }
  }
  function invalidate() {
    generation++; runRequest?.abort(); runRequest=null;
    stockGeneration++; stockRequest?.abort(); stockRequest=null;
    chartCleanups.forEach(fn=>fn()); chartCleanups=[];
    result=null; stockCache.clear(); lastBars=null;
    el('sim-results').hidden=true; el('sim-empty').hidden=false;
    el('sim-stock-details').open=false; el('sim-stock-chart').replaceChildren();
    busy(false); announce();
  }
  function updateNote() {
    const outside=metadata && end.value && end.value>metadata.max_date;
    el('sim-period-note').textContent=outside?`這個期間超過可用行情資料（${metadata.max_date}）。請改用較短期間或自行選擇結束日期。`:'選擇開始日期後，依投入期間自動帶出結束日期，也可以自行修改。';
    el('sim-period-note').classList.toggle('sim-error',Boolean(outside));
  }
  window.AWFTDatePicker(start,el('sim-start-trigger'),el('sim-start-value'),'開始日期','sim-start-calendar');
  window.AWFTDatePicker(end,el('sim-end-trigger'),el('sim-end-value'),'結束日期','sim-end-calendar');
  start.addEventListener('change',()=>{invalidate();syncEnd();updateNote();});
  end.addEventListener('change',()=>{invalidate();updateNote();});
  // A calendar choice makes the end date custom; programmatic preset changes do not.
  end.addEventListener('change',event=>{ if(event.bubbles) selectPeriod('custom'); });
  el('sim-cash').addEventListener('input',invalidate);
  document.querySelectorAll('[data-months]').forEach(button=>button.addEventListener('click',()=>{
    invalidate();selectPeriod(button.dataset.months);syncEnd();updateNote();
    if(period==='custom') el('sim-end-trigger').click();
  }));
  el('sim-reset').addEventListener('click',()=>{
    invalidate();form.reset(); start.value='';end.value='';selectPeriod('3');
    start.dispatchEvent(new Event('change'));end.dispatchEvent(new Event('change'));updateNote();
    el('sim-cash').focus({preventScroll:true});
  });
  async function api(params,signal) {
    const isRun=params.action==='run', query=new URLSearchParams(isRun?{action:'run'}:params);
    const options={signal,cache:'no-store'};
    if(isRun){options.method='POST';options.headers={'Content-Type':'application/json'};const {action,...settings}=params;options.body=JSON.stringify(settings);}
    const response=await fetch(`get_model_simulation.php?${query}`,options);
    let data;
    try { data=await response.json(); } catch(_) { throw new Error('網站未回傳可用資料，請確認從 XAMPP 網址開啟此頁。'); }
    if(!response.ok || data.error) throw new Error(data.error || `讀取失敗（${response.status}）`);
    return data;
  }
  async function loadMetadata() {
    el('sim-fields').disabled=true;el('sim-retry').hidden=true;announce('正在確認可模擬的資料期間…');
    try {
      const data=await api({action:'metadata'});
      if(data.status!=='ok' || data.mode!=='daily_model_inference' || !data.min_date || !data.max_date || !Array.isArray(data.tickers)) throw new Error('模擬資料格式不完整。');
      metadata=data;
      for(const input of [start,end]) { input.min=data.min_date;input.max=data.max_date; }
      el('sim-coverage').textContent=`可模擬日期：${data.min_date} 至 ${data.max_date} · 自動對應期間內交易日`;
      el('sim-fee').textContent=`買賣交易成本各 ${pct(data.cost_rate)} · 還原價格／模擬股數 · 收盤決策，下一交易日開盤成交`;
      for(const id of ['sim-trade-filter','sim-stock']) {
        const select=el(id);select.replaceChildren();if(id==='sim-trade-filter')select.add(new Option('全部股票',''));
        for(const stock of data.tickers) select.add(new Option(stock,stock));
      }
      el('sim-fields').disabled=false;announce();
    } catch(error) { announce(error.message,true);el('sim-retry').hidden=false; }
  }
  el('sim-retry').addEventListener('click',loadMetadata);
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    if(!metadata || run.disabled) return;
    const cash=el('sim-cash').value;
    if(!/^\d{1,10}(?:\.\d{1,2})?$/.test(cash) || +cash<1 || +cash>1e9) { announce('請輸入 1 至 1,000,000,000 美元的本金，最多兩位小數。',true);el('sim-cash').focus({preventScroll:true});return; }
    if(!start.value || !end.value) { announce('請選擇開始日期與結束日期。',true);return; }
    if(start.value>end.value) { announce('結束日期不得早於開始日期。',true);return; }
    if(start.value<metadata.min_date || end.value>metadata.max_date) { announce(`可模擬日期為 ${metadata.min_date} 至 ${metadata.max_date}，請調整期間。`,true);return; }
    invalidate();const id=++generation, controller=new AbortController();runRequest=controller;
    busy(true);announce('正在模擬每日交易與資產，請稍候…');
    try {
      const data=await api({action:'run',country:'us',model:'reinforce',cash,start:start.value,end:end.value},controller.signal);
      if(id!==generation) return;
      if(data.status!=='ok' || data.mode!=='daily_model_inference' || !data.summary || !Array.isArray(data.series) || !data.series.length || !Array.isArray(data.decisions)) throw new Error('模擬結果不完整。');
      result=data;page=0;dayIndex=data.series.length-1;el('sim-trade-filter').value='';renderResults();
      let message=data.summary.trade_count===0?'模擬完成，這段期間沒有成交。請展開當日模型決策，查看動作與未成交原因。':'模擬完成。結果已顯示在下方。';
      announce(message);
    } catch(error) { if(id===generation && error.name!=='AbortError') announce(error.message,true); }
    finally { if(id===generation) { runRequest=null;busy(false); } }
  });
  function renderResults() {
    const s=result.summary;
    el('sim-results').hidden=false;el('sim-empty').hidden=true;
    el('sim-result-context').textContent=`AWFT · 本金 ${money(result.initial_cash)} · 實際 ${result.actual_start} 至 ${result.actual_end}（${s.trading_days} 個交易日）`;
    for(const [id,value,cls] of [['asset',money(s.total_asset),''],['pnl',signed(s.pnl),color(s.pnl)],['return',`${s.return_rate>0?'+':''}${pct(s.return_rate)}`,color(s.return_rate)],['drawdown',pct(s.max_drawdown),'']]) {
      const target=el(`sim-stat-${id}`);target.textContent=value;target.className=cls;
    }
    el('sim-chart-caption').textContent=`指定期間 ${result.requested_start} 至 ${result.requested_end}；期末持股按最後交易日收盤價估值。`;
    const firstStock=result.holdings[0]?.stock || result.trades[0]?.stock || metadata.tickers[0];
    el('sim-stock').value=firstStock;
    const skipped=result.skipped||[];
    el('sim-skipped-panel').hidden=!skipped.length;
    el('sim-skipped-title').textContent=`未成交與縮減說明（${skipped.length} 筆）`;
    el('sim-skipped-list').innerHTML=skipped.slice(0,75).map(row=>`<p>${esc(row.date)} · ${esc(row.stock)} · ${esc(row.reason)}</p>`).join('')+(skipped.length>75?'<p>此處顯示前 75 筆；請使用日期滑桿查看各日完整模型決策。</p>':'');
    renderTrades();renderDay();
  }
  const decisionLabels={hold:'不交易',filled:'已成交',insufficient_cash:'現金不足，未成交',partial_insufficient_cash:'現金不足，部分成交',no_position:'沒有可賣持股',partial_no_position:'持股不足，部分成交',end_of_period:'期間結束，未執行'};
  function renderDay() {
    if(!result)return;
    const point=result.series[dayIndex], final=dayIndex===result.series.length-1;
    el('sim-day-slider').max=result.series.length-1;el('sim-day-slider').value=dayIndex;
    el('sim-view-date').min=result.actual_start;el('sim-view-date').max=result.actual_end;el('sim-view-date').value=point.date;
    el('sim-day-prev').disabled=dayIndex===0;el('sim-day-next').disabled=final;
    el('sim-day-count').textContent=`第 ${dayIndex+1} / ${result.series.length} 個交易日`;
    const count=result.trades.filter(trade=>trade.date===point.date).length;
    el('sim-day-values').innerHTML=[['當日總資產',money(point.asset)],['剩餘現金',money(point.cash)],['持股市值',money(point.stock_value)],['當日成交',`${count} 筆`]].map(([label,value])=>`<div>${esc(label)}<strong>${esc(value)}</strong></div>`).join('');
    const limited=result.decisions.filter(row=>row.execution_date===point.date&&['insufficient_cash','partial_insufficient_cash'].includes(row.status)).length;
    el('sim-day-note').textContent=limited?`今日有 ${limited} 筆買入受限於剩餘現金；可在前一交易日的模型決策查看原因。`:'這裡檢視已完成的逐日模擬。每天的決策都使用當時的帳戶狀態。';
    el('sim-holdings-title').textContent=final?'期末帳戶':'當日帳戶';el('sim-account-date').textContent=point.date;
    el('sim-account').innerHTML=[['剩餘現金',money(point.cash)],['持股市值',money(point.stock_value)],['已實現損益',signed(point.realized_pnl)],['未實現損益',signed(point.unrealized_pnl)],['交易成本合計',money(point.fees)]].map(([title,value])=>`<div>${esc(title)}<strong>${esc(value)}</strong></div>`).join('');
    const positions=result.tickers.map((stock,i)=>({stock,shares:point.shares[i],price:point.prices[i],basis:point.basis[i],value:point.shares[i]*point.prices[i]})).filter(p=>p.shares>0).sort((a,b)=>b.value-a.value);
    el('sim-holdings').innerHTML=positions.length?positions.map(p=>`<tr><td>${stockLink(p.stock)}</td>${cell(p.shares)}${cell(money(p.basis/p.shares))}${cell(money(p.price))}${cell(money(p.value))}${cell(pct(p.value/point.asset))}${cell(signed(p.value-p.basis),color(p.value-p.basis))}</tr>`).join(''):'<tr><td colspan="7">當日沒有持股，資產全部保留為現金。</td></tr>';
    const orders=result.decisions.filter(row=>row.decision_date===point.date);
    el('sim-decisions-title').textContent=`${point.date} 收盤模型決策`;
    el('sim-decisions-note').textContent=final?'期間結束，這批決策不會在期間外成交。':`於下一交易日 ${result.series[dayIndex+1].date} 開盤執行；增減數量以模擬股數表示。`;
    const units=value=>`${value>0?'+':''}${value}`;
    el('sim-decisions').innerHTML=orders.map(row=>`<tr><td>${stockLink(row.ticker)}</td>${cell(units(row.requested_units))}${cell(units(row.executed_units))}${cell(row.execution_date||'—')}${cell(decisionLabels[row.status]||row.status)}</tr>`).join('');
    renderEquity();
  }
  el('sim-day-slider').addEventListener('input',event=>{dayIndex=Number(event.target.value);renderDay();});
  el('sim-day-prev').addEventListener('click',()=>{if(result&&dayIndex>0){dayIndex--;renderDay();}});
  el('sim-day-next').addEventListener('click',()=>{if(result&&dayIndex<result.series.length-1){dayIndex++;renderDay();}});
  el('sim-view-date').addEventListener('change',event=>{if(!result||!event.target.value)return;const i=result.series.findIndex(point=>point.date>=event.target.value);dayIndex=i<0?result.series.length-1:i;renderDay();});
  function renderTrades() {
    if(!result) return;
    const stock=el('sim-trade-filter').value, rows=result.trades.filter(t=>!stock||t.stock===stock);
    const pages=Math.max(1,Math.ceil(rows.length/20));page=Math.min(page,pages-1);
    el('sim-trades-count').textContent=`${rows.length} 筆成交${stock?` · ${stock}`:''} · 買入成本計入持股，賣出時以平均成本認列損益`;
    el('sim-trades').innerHTML=rows.length?rows.slice(page*20,(page+1)*20).map(t=>`<tr>${cell(t.date)}${cell(t.signal_date)}<td>${stockLink(t.stock)}</td><td><span class="sim-side-${t.side==='Buy'?'buy':'sell'}">${t.side==='Buy'?'買入':'賣出'}</span></td>${cell(t.shares)}${cell(money(t.price))}${cell(money(t.fee))}${cell(signed(t.cash_change))}${cell(t.realized_pnl===null?'—':signed(t.realized_pnl),color(t.realized_pnl||0))}</tr>`).join(''):'<tr><td colspan="9">這段期間沒有符合可執行條件的交易。</td></tr>';
    el('sim-page').textContent=`${page+1} / ${pages}`;el('sim-prev').disabled=page===0;el('sim-next').disabled=page>=pages-1;
  }
  el('sim-trade-filter').addEventListener('change',()=>{page=0;renderTrades();});
  el('sim-prev').addEventListener('click',()=>{if(page>0){page--;renderTrades();}});
  el('sim-next').addEventListener('click',()=>{page++;renderTrades();});
  el('sim-results').addEventListener('click',event=>{
    const button=event.target.closest('[data-stock]');if(!button || !result)return;
    el('sim-stock').value=button.dataset.stock;
    el('sim-stock-details').open=true;loadStock();
    el('sim-stock-details').scrollIntoView({behavior:'smooth',block:'start'});
  });
  el('sim-stock').addEventListener('change',loadStock);
  el('sim-stock-details').addEventListener('toggle',()=>{if(el('sim-stock-details').open && result)loadStock();});
  async function loadStock() {
    if(!result || !el('sim-stock-details').open)return;
    const stock=el('sim-stock').value,id=++stockGeneration;
    stockRequest?.abort();const controller=new AbortController();stockRequest=controller;
    lastBars=null;el('sim-stock-chart').replaceChildren();el('sim-stock-readout').textContent='';el('sim-stock-status').textContent=`正在讀取 ${stock} 股價…`;
    try {
      let data=stockCache.get(stock);
      if(!data) data=await api({action:'stock',stock,start:result.actual_start,end:result.actual_end},controller.signal);
      if(id!==stockGeneration || !result)return;
      if(!Array.isArray(data.rows) || !data.rows.length)throw new Error('這段期間沒有個股股價。');
      stockCache.set(stock,data);lastBars=data.rows;
      el('sim-stock-status').textContent=`${stock} · ${result.actual_start} 至 ${result.actual_end} · 僅標示本次模擬實際成交`;
      renderStock();
    } catch(error) {if(id===stockGeneration && error.name!=='AbortError')el('sim-stock-status').textContent=error.message;}
    finally {if(id===stockGeneration)stockRequest=null;}
  }
  function chartBase(host,values,dates,label) {
    const width=Math.max(320,Math.round(host.getBoundingClientRect().width||900)),height=320;
    const pad={l:width<500?54:76,r:18,t:16,b:35};
    const min=Math.min(...values),max=Math.max(...values),range=Math.max(max-min,Math.abs(max)*.015,1);
    const low=min-range*.12,high=max+range*.12;
    const x=i=>pad.l+(width-pad.l-pad.r)*(dates.length===1?.5:i/(dates.length-1));
    const y=v=>pad.t+(height-pad.t-pad.b)*(high-v)/(high-low);
    const svg=node('svg',{viewBox:`0 0 ${width} ${height}`,role:'img','aria-label':label,tabindex:0});
    host.replaceChildren(svg);
    for(let i=0;i<5;i++) {
      const v=low+(high-low)*i/4,py=y(v);
      svg.append(node('line',{x1:pad.l,y1:py,x2:width-pad.r,y2:py,stroke:'#e9eff5','stroke-width':1}));
      const number=new Intl.NumberFormat('en-US',{notation:Math.abs(v)>=1e6?'compact':'standard',maximumFractionDigits:Math.abs(v)<100?2:0}).format(v);
      svg.append(node('text',{x:pad.l-10,y:py+4,'text-anchor':'end',fill:'#8496ac','font-size':12},number));
    }
    const ticks=Math.min(width<500?3:5,dates.length);
    for(let i=0;i<ticks;i++) {
      const index=Math.round((dates.length-1)*i/Math.max(1,ticks-1));
      svg.append(node('text',{x:x(index),y:height-9,'text-anchor':i===0?'start':i===ticks-1?'end':'middle',fill:'#8496ac','font-size':12},dates[index]));
    }
    return {svg,x,y,width,height,pad};
  }
  function chartPointer(chart,host,count,readout,onIndex) {
    const line=node('line',{x1:0,y1:chart.pad.t,x2:0,y2:chart.height-chart.pad.b,stroke:'#a8bbcf','stroke-dasharray':'3 4',visibility:'hidden'});
    chart.svg.append(line);let selected=count-1;
    function show(i) {selected=Math.max(0,Math.min(count-1,i));line.setAttribute('x1',chart.x(selected));line.setAttribute('x2',chart.x(selected));line.setAttribute('visibility','visible');readout.textContent=onIndex(selected);}
    chart.svg.addEventListener('pointermove',event=>{
      const rect=chart.svg.getBoundingClientRect(),px=(event.clientX-rect.left)/rect.width*chart.width;
      show(Math.round((px-chart.pad.l)/(chart.width-chart.pad.l-chart.pad.r)*Math.max(1,count-1)));
    });
    chart.svg.addEventListener('pointerleave',()=>line.setAttribute('visibility','hidden'));
    chart.svg.addEventListener('keydown',event=>{if(['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){event.preventDefault();show(event.key==='Home'?0:event.key==='End'?count-1:selected+(event.key==='ArrowLeft'?-1:1));}});
    readout.textContent=onIndex(count-1);
  }
  function renderEquity() {
    if(!result)return;
    const host=el('sim-equity-chart');
    const points=result.series;
    const c=chartBase(host,[result.initial_cash,...points.map(p=>p.asset)],points.map(p=>p.date),'帳戶每日總資產與初始本金參考線。可用左右方向鍵查看各日資產。');
    const defs=node('defs'),gradient=node('linearGradient',{id:'sim-equity-fill',x1:0,y1:0,x2:0,y2:1});
    gradient.append(node('stop',{offset:'0%','stop-color':'#6b9fb6','stop-opacity':'.22'}),node('stop',{offset:'100%','stop-color':'#6b9fb6','stop-opacity':'0'}));defs.append(gradient);c.svg.append(defs);
    const coords=points.map((p,i)=>`${c.x(i)},${c.y(p.asset)}`);
    c.svg.append(node('path',{d:`M${c.x(0)},${c.height-c.pad.b} L${coords.join(' L')} L${c.x(points.length-1)},${c.height-c.pad.b} Z`,fill:'url(#sim-equity-fill)'}));
    c.svg.append(node('line',{x1:c.pad.l,y1:c.y(result.initial_cash),x2:c.width-c.pad.r,y2:c.y(result.initial_cash),stroke:'#a8b7c8','stroke-dasharray':'5 5','stroke-width':1.3}));
    c.svg.append(node('polyline',{points:coords.join(' '),fill:'none',stroke:'#427a98','stroke-width':2.3,'stroke-linejoin':'round','stroke-linecap':'round'}));
    c.svg.append(node('line',{x1:c.x(dayIndex),x2:c.x(dayIndex),y1:c.pad.t,y2:c.height-c.pad.b,stroke:'#8aa7bf','stroke-dasharray':'3 4'}));
    chartPointer(c,host,points.length,el('sim-chart-readout'),i=>`${points[i].date}　總資產 ${money(points[i].asset)}　現金 ${money(points[i].cash)}`);
  }
  function renderStock() {
    if(!result || !lastBars || !el('sim-stock-details').open)return;
    const bars=lastBars,stock=el('sim-stock').value;
    const c=chartBase(el('sim-stock-chart'),bars.flatMap(b=>[b.low,b.high]),bars.map(b=>b.date),`${stock} K 線與本次模擬買賣標記。可用左右方向鍵查看各日價格。`);
    const candleWidth=Math.max(.5,Math.min(10,(c.width-c.pad.l-c.pad.r)/bars.length*.65));
    const byDate=new Map();for(const trade of result.trades.filter(t=>t.stock===stock)){if(!byDate.has(trade.date))byDate.set(trade.date,[]);byDate.get(trade.date).push(trade);}
    bars.forEach((b,i)=>{
      const px=c.x(i),fill=b.close>=b.open?'#cf5a60':'#32957b';
      c.svg.append(node('line',{x1:px,y1:c.y(b.high),x2:px,y2:c.y(b.low),stroke:fill,'stroke-width':1}));
      c.svg.append(node('rect',{x:px-candleWidth/2,y:Math.min(c.y(b.open),c.y(b.close)),width:candleWidth,height:Math.max(1,Math.abs(c.y(b.open)-c.y(b.close))),fill}));
      for(const t of byDate.get(b.date)||[]){const buy=t.side==='Buy',py=c.y(buy?b.low:b.high)+(buy?13:-8);c.svg.append(node('text',{x:px,y:py,'text-anchor':'middle',fill:buy?'#b4424c':'#23745d','font-size':10,'font-weight':700},buy?'B':'S'));}
    });
    chartPointer(c,el('sim-stock-chart'),bars.length,el('sim-stock-readout'),i=>{
      const b=bars[i],trades=byDate.get(b.date)||[];
      return `${b.date}　開 ${money(b.open)}　高 ${money(b.high)}　低 ${money(b.low)}　收 ${money(b.close)}${trades.map(t=>`　${t.side==='Buy'?'買入':'賣出'} ${t.shares} 股 @ ${money(t.price)}`).join('')}`;
    });
  }
  let resizeFrame=0;
  new ResizeObserver(()=>{if(!resizeFrame)resizeFrame=requestAnimationFrame(()=>{resizeFrame=0;renderEquity();renderStock();});}).observe(el('simulation-main'));
  loadMetadata();
})();
