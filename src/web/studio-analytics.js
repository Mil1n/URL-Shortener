/* Link Studio Pro Analytics — aggregate data only. */
(function(root,factory){
  const api=factory();if(typeof module==='object'&&module.exports){module.exports=api;return;}
  const registry=typeof LinkStudio!=='undefined'?LinkStudio:root.LinkStudio;
  registry?.register({id:'analytics',title:'Pro Analytics',mount:api.mount,unmount:api.unmount});
})(typeof window==='object'?window:globalThis,function(){
  'use strict';
  const DAYS=[7,14,30,90],DEVICES=['desktop','mobile','tablet','unknown'],DEVICE_NAMES={desktop:'Компьютер',mobile:'Телефон',tablet:'Планшет',unknown:'Неизвестно'};
  const slugValid=s=>typeof s==='string'&&/^[A-Za-z0-9_-]{3,64}$/.test(s);
  const count=n=>Number.isSafeInteger(n)&&n>=0;
  const dateValid=s=>typeof s==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(s)&&Number.isFinite(Date.parse(s+'T00:00:00Z'))&&new Date(s+'T00:00:00Z').toISOString().slice(0,10)===s;
  const shift=(s,n)=>new Date(Date.parse(s+'T00:00:00Z')+n*86400000).toISOString().slice(0,10);
  function safeAggregate(raw,days,slug){
    if(!raw||raw.days!==days||!DAYS.includes(days)||raw.timezone!=='UTC'||raw.completed_days_only!==true||raw.slug!==(slug||null))throw Error('Некорректный агрегированный отчёт.');
    function period(p){
      if(!p||!dateValid(p.from)||!dateValid(p.to)||!dateValid(p.to_exclusive)||p.to!==shift(p.from,days-1)||p.to_exclusive!==shift(p.from,days)||!count(p.clicks)||!count(p.bot_clicks)||p.bot_clicks>p.clicks||!Array.isArray(p.daily)||p.daily.length!==days||!p.devices)throw Error('Некорректный период.');
      const daily=p.daily.map((row,i)=>{if(!row||row.date!==shift(p.from,i)||!count(row.clicks)||!count(row.bot_clicks)||row.bot_clicks>row.clicks)throw Error('Некорректные данные дня.');return {date:row.date,clicks:row.clicks,bot_clicks:row.bot_clicks};});
      const devices={};for(const device of DEVICES){if(!count(p.devices[device]))throw Error('Некорректная разбивка устройств.');devices[device]=p.devices[device];}
      if(daily.reduce((sum,row)=>sum+row.clicks,0)!==p.clicks||daily.reduce((sum,row)=>sum+row.bot_clicks,0)!==p.bot_clicks||Object.values(devices).reduce((a,b)=>a+b,0)!==p.clicks)throw Error('Несогласованный отчёт.');
      return {from:p.from,to:p.to,to_exclusive:p.to_exclusive,clicks:p.clicks,bot_clicks:p.bot_clicks,devices,daily};
    }
    const current=period(raw.current),previous=period(raw.previous);if(previous.to_exclusive!==current.from)throw Error('Периоды должны быть соседними.');
    // Recompute comparisons from the safe aggregates; no arbitrary response fields are retained.
    const comparison={};for(const metric of ['clicks','bot_clicks'])comparison[metric]={difference:current[metric]-previous[metric],percent:previous[metric]?Math.round(10000*(current[metric]-previous[metric])/previous[metric])/100:null};
    return {days,timezone:'UTC',completed_days_only:true,slug:slug||null,current,previous,comparison};
  }
  function csvAggregate(report){
    const rows=[['period','date','metric','device','value']];
    for(const key of ['current','previous']){const p=report[key];rows.push([key,'','total_clicks','',p.clicks],[key,'','total_bot_clicks','',p.bot_clicks]);for(const day of p.daily){rows.push([key,day.date,'clicks','',day.clicks],[key,day.date,'bot_clicks','',day.bot_clicks]);}for(const device of DEVICES)rows.push([key,'','device_clicks',device,p.devices[device]]);}
    return rows.map(row=>row.map(value=>'"'+String(value).replaceAll('"','""')+'"').join(',')).join('\r\n')+'\r\n';
  }
  const mounted=new WeakMap();
  function mount(panel,ctx){
    mounted.get(panel)?.abort?.();const d=panel.ownerDocument,w=d.defaultView;
    const view=d.createElement('section');view.className='link-pro-analytics';panel.replaceChildren(view);
    let days=30,slug='',loaded=null,loading=false,error='',controller=null,revision=0;
    mounted.set(panel,{abort(){revision++;controller?.abort();}});
    const el=(tag,text='',cls='')=>{const n=d.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n;};
    const button=(label,fn)=>{const n=el('button',label,'link-pro-button');n.type='button';n.onclick=fn;return n;};
    const fmt=n=>n===null?'—':new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}).format(n);
    const signed=n=>n===null?'—':(n>0?'+':'')+fmt(n);
    const dayLabel=date=>new Date(date+'T12:00:00Z').toLocaleDateString('ru-RU',{day:'numeric',month:'short',timeZone:'UTC'});
    const range=p=>`${p.from} — ${p.to}`;
    function table(title,headers,rows){const wrap=el('div','','link-pro-table-wrap'),tb=el('table');tb.append(el('caption',title));const head=el('thead'),tr=el('tr');for(const h of headers){const th=el('th',h);th.scope='col';tr.append(th);}head.append(tr);tb.append(head);const tbody=el('tbody');for(const row of rows){const line=el('tr');row.forEach((v,i)=>{const cell=el(i===0?'th':'td',String(v));if(i===0)cell.scope='row';line.append(cell);});tbody.append(line);}tb.append(tbody);wrap.append(tb);return wrap;}
    function card(title,value,sub){const node=el('div','','link-pro-card');node.append(el('small',title),el('strong',value));if(sub)node.append(el('small',sub));return node;}
    function invalidate(){revision++;controller?.abort();controller=null;loading=false;loaded=null;error='';}
    async function load(){
      const filter=slug.trim();if(filter&&!slugValid(filter)){invalidate();error='Короткий адрес: 3–64 символа A–Z, a–z, 0–9, «_» или «-».';render();return;}
      invalidate();const gen=revision,wanted=days;slug=filter;const abort=new AbortController();controller=abort;loading=true;render();
      try{const params=new URLSearchParams({days:String(wanted)});if(filter)params.set('slug',filter);const raw=await ctx.api('studio/analytics?'+params,'GET',undefined,abort.signal);if(gen!==revision||abort.signal.aborted||!view.isConnected)return;loaded=safeAggregate(raw,wanted,filter);}
      catch(err){if(gen!==revision||abort.signal.aborted||!view.isConnected)return;error='Не удалось загрузить отчёт. Проверьте права на ссылки и статистику, выбранный адрес и соединение.';}
      finally{if(gen===revision&&view.isConnected){loading=false;controller=null;render();}}
    }
    function chart(data){
      const section=el('section','','link-pro-card');section.append(el('h3','Переходы по дням'),el('p',`Текущий: ${range(data.current)} · предыдущий: ${range(data.previous)} (UTC). Сравнение по номеру дня периода.`, 'link-pro-note'));
      const svg=d.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 720 240');svg.setAttribute('role','img');svg.setAttribute('aria-label','Столбцы переходов текущего и предыдущего периода');svg.classList.add('link-pro-chart');
      const add=(tag,attrs,text)=>{const node=d.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v] of Object.entries(attrs))node.setAttribute(k,String(v));if(text!==undefined)node.textContent=text;svg.append(node);return node;};
      const max=Math.max(1,...data.current.daily.map(r=>r.clicks),...data.previous.daily.map(r=>r.clicks)),left=54,right=704,top=12,bottom=200,step=(right-left)/days,width=Math.max(.6,(step-1)/2);
      for(const f of [0,.5,1]){const value=max*f,y=bottom-f*(bottom-top);add('line',{x1:left,x2:right,y1:y,y2:y,class:'link-pro-guide'});add('text',{x:left-5,y:y+4,'text-anchor':'end',class:'link-pro-axis'},fmt(value));}
      for(let i=0;i<days;i++){const c=data.current.daily[i],p=data.previous.daily[i],x=left+i*step;for(const [row,offset,cls] of [[p,0,'link-pro-previous'],[c,width,'link-pro-current']]){if(!row.clicks)continue;const h=(bottom-top)*row.clicks/max,node=add('rect',{x:x+offset,y:bottom-h,width,height:h,class:cls});const title=d.createElementNS('http://www.w3.org/2000/svg','title');title.textContent=`${row.date}: ${row.clicks} · боты ${row.bot_clicks}`;node.append(title);}}
      for(const i of [0,Math.floor((days-1)/2),days-1])add('text',{x:left+(i+.5)*step,y:222,'text-anchor':i===0?'start':i===days-1?'end':'middle',class:'link-pro-axis'},String(i+1));
      section.append(svg,el('p','Яркие столбцы — текущий период, приглушённые — предыдущий. Нулевые дни показаны без столбца.','link-pro-note'));
      section.append(table('Фактические дни UTC',['Текущий день','Переходы','Боты','Предыдущий день','Переходы','Боты'],data.current.daily.map((row,i)=>[row.date,fmt(row.clicks),fmt(row.bot_clicks),data.previous.daily[i].date,fmt(data.previous.daily[i].clicks),fmt(data.previous.daily[i].bot_clicks)])));return section;
    }
    function render(){if(!view.isConnected)return;view.replaceChildren();view.append(el('h2','Pro Analytics'),el('p','Сравнение агрегированных переходов по ссылкам вашего рабочего пространства. Последние завершённые календарные дни UTC сравниваются с равным предыдущим периодом; сегодняшний неполный день исключён.'));
      const controls=el('div','','link-pro-actions'),periodLabel=el('label','Период (дни) '),select=el('select');select.setAttribute('aria-label','Период (дни)');for(const value of DAYS){const option=el('option',String(value));option.value=String(value);select.append(option);}select.value=String(days);select.onchange=()=>{days=Number(select.value);invalidate();render();};periodLabel.append(select);
      const slugLabel=el('label','Короткий адрес (необязательно) '),input=el('input');input.type='text';input.value=slug;input.maxLength=64;input.autocomplete='off';input.placeholder='Например, project';input.setAttribute('aria-label','Короткий адрес (необязательно)');input.oninput=()=>{slug=input.value;if(loaded||loading){invalidate();render();const next=view.querySelector('input');next?.focus();next?.setSelectionRange(next.value.length,next.value.length);}};slugLabel.append(input);const run=button(loading?'Загрузка…':'Построить отчёт',()=>void load());run.disabled=loading;controls.append(periodLabel,slugLabel,run);view.append(controls);const status=el('p',error||(loading?'Загрузка агрегатов…':loaded?'Отчёт готов.':'Выберите период и нажмите «Построить отчёт».'));status.setAttribute('role','status');view.append(status);if(!loaded)return;
      const report=loaded;view.append(el('p',`Фильтр: ${report.slug||'все ссылки рабочего пространства'}. Период UTC: ${range(report.current)}.`,'link-pro-note'));
      const metrics=el('div','','link-pro-grid');for(const [metric,name] of [['clicks','Переходы'],['bot_clicks','Отмеченные как боты']]){const pct=report.comparison[metric].percent;metrics.append(card(name,fmt(report.current[metric]),`Ранее: ${fmt(report.previous[metric])} · разница ${signed(report.comparison[metric].difference)} · ${pct===null?'нет процентной базы':signed(pct)+'%'}`));}view.append(metrics,el('p','Боты определяются существующей эвристикой сервиса. Переходы не равны уникальным посетителям; данные не показывают людей или их поведение.','link-pro-note'),chart(report));
      view.append(table('Тип устройства · агрегированные переходы',['Устройство','Текущий','Предыдущий'],DEVICES.map(device=>[DEVICE_NAMES[device],fmt(report.current.devices[device]),fmt(report.previous.devices[device])])));
      const exportActions=el('div','','link-pro-actions');exportActions.append(button('Экспорт агрегатов JSON',()=>ctx.download('link-studio-analytics.json',JSON.stringify(report,null,2)+'\n','application/json')),button('Экспорт агрегатов CSV',()=>ctx.download('link-studio-analytics.csv',csvAggregate(report),'text/csv;charset=utf-8')));view.append(exportActions,el('small','Экспортируются только даты периодов, числа переходов/ботов и крупные категории устройств. IP, идентификаторы посетителей, user-agent, referrer, страна, браузер, отдельные события и адреса назначения не включаются.'));
    }
    render();void load();return ()=>{revision++;controller?.abort();view.remove();};
  }
  return {mount,unmount(panel){mounted.get(panel)?.abort?.();mounted.delete(panel);},safeAggregate,csvAggregate};
});
