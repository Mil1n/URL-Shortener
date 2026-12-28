(function(){
  'use strict';
  const actions={created:'Создана',updated:'Изменена',disabled:'Отключена',restored:'Восстановлена'};
  const statuses={disabled:'Отключена',expired:'Срок истёк',invalid_expiry:'Некорректный срок',active:'Активна'};
  const fields={destination_url:'Адрес назначения',expires_at:'Срок действия',is_active:'Активность',safety_status:'Отметка безопасности',destinations:'Варианты A/B'};
  const reasons={only_disabled_unexpired:'Восстановить можно только отключённую ссылку с действующим сроком.',unsafe_primary:'Основной адрес не прошёл локальную проверку.',too_many_variants:'Слишком много вариантов для полной проверки.',missing_primary_variant:'Основной адрес отсутствует среди вариантов A/B.',unsafe_variant:'Один из вариантов A/B некорректен или подозрителен.'};
  function utc(value){if(!value)return '—';const date=new Date(value);return Number.isFinite(date.getTime())?date.toISOString().replace('T',' ').replace(/\.\d{3}Z$/,' UTC'):'Неизвестно';}
  function mount(panel,ctx){
    const e=ctx.el, root=e('section','lsa-root');
    let serial=0, reviewSerial=0, reviewData=null, busy=false;
    const header=e('div','lsa-heading');
    const refresh=e('button','button','Обновить');refresh.type='button';
    header.append(e('h2','','Link Audit · журнал ссылок'),refresh);
    root.append(header,e('p','lsa-note','Журнал фиксирует изменения с момента включения этой функции. До 5 000 последних записей рабочего пространства. Адреса назначения, ключи и данные посетителей в журнал не записываются.'));
    const status=e('p','lsa-note');status.setAttribute('role','status');root.append(status);
    const grid=e('div','lsa-grid'), logSection=e('section','lsa-card'), inventorySection=e('section','lsa-card');
    const log=e('div','lsa-list'), inventory=e('div','lsa-list'), review=e('section','lsa-card lsa-review');review.hidden=true;
    const moreLog=e('button','button','Ещё события'),moreInventory=e('button','button','Ещё ссылки');
    moreLog.type=moreInventory.type='button';moreLog.hidden=moreInventory.hidden=true;
    logSection.append(e('h3','','История изменений'),log,moreLog);
    inventorySection.append(e('h3','','Отключённые и просроченные'),e('small','','Статус вычисляется по времени сервера (UTC).'),inventory,moreInventory);
    grid.append(logSection,inventorySection);root.append(grid,review);panel.replaceChildren(root);
    let nextLog=null,nextInventory=null;
    const active=()=>root.isConnected;
    const message=x=>{if(active())status.textContent=x;};
    function clearReview(){reviewSerial++;reviewData=null;review.hidden=true;review.replaceChildren();}
    function eventRow(item){
      const row=e('article','lsa-row');row.append(e('strong','',item.slug+' · '+(actions[item.action]||'Изменение')),e('small','',utc(item.ts)),e('span','',(item.changed||[]).map(k=>fields[k]||'Поле').join(', ')||'—'),e('small','',(item.is_active?'Активна':'Отключена')+' · срок '+utc(item.expires_at)));return row;
    }
    function inventoryRow(item){
      const row=e('article','lsa-row');
      row.append(e('strong','',item.slug),e('span','lsa-badge',statuses[item.status]||'Неизвестно'),e('small','','Срок: '+utc(item.expires_at)));
      const b=e('button','button','Проверить адреса');b.type='button';b.onclick=()=>loadReview(item.slug);row.append(b);
      return row;
    }
    async function load(kind,append=false){
      const epoch=serial, list=kind==='events'?log:inventory, more=kind==='events'?moreLog:moreInventory;
      const cursor=kind==='events'?nextLog:nextInventory;
      more.disabled=true;
      try{
        const data=await ctx.api('studio/audit/'+kind+'?limit=30'+(append&&cursor?'&before='+encodeURIComponent(cursor):''));
        if(!active()||epoch!==serial)return;
        if(!append)list.replaceChildren();
        for(const item of data.items)list.append(kind==='events'?eventRow(item):inventoryRow(item));
        if(!list.children.length)list.append(e('p','lsa-note','Нет записей.'));
        if(kind==='events')nextLog=data.next_before;else nextInventory=data.next_before;
        more.hidden=!data.next_before;message('Последнее обновление: '+utc(data.server_time));
      }catch(err){
        if(!active()||epoch!==serial)return;
        message('Не удалось загрузить: '+err.message);
      }finally{if(active()&&epoch===serial)more.disabled=false;}
    }
    async function reload(){serial++;clearReview();nextLog=nextInventory=null;moreLog.hidden=moreInventory.hidden=true;log.replaceChildren();inventory.replaceChildren();message('Загрузка…');await Promise.all([load('events'),load('inventory')]);}
    async function loadReview(slug){
      clearReview();const epoch=reviewSerial;review.hidden=false;review.append(e('p','lsa-note','Загрузка текущих назначений…'));
      try{
        const data=await ctx.api('studio/audit/review/'+encodeURIComponent(slug));
        if(!active()||epoch!==reviewSerial)return;
        reviewData=data;review.replaceChildren();
        const top=e('div','lsa-heading'), close=e('button','button','Закрыть');close.type='button';close.onclick=clearReview;
        top.append(e('h3','','Проверка ссылки '+data.slug),close);
        review.append(top,e('p','lsa-note','Показаны текущие назначения, не старые версии. URL отображаются только здесь в авторизованном просмотре, не открываются автоматически.'));
        review.append(e('strong','','Основной адрес'),e('pre','lsa-url',data.destination_url));
        if(data.destinations.length){
          review.append(e('strong','','Варианты A/B'));
          for(const d of data.destinations){
            review.append(e('small','',d.label+' · вес '+d.weight),e('pre','lsa-url',d.destination_url));
          }
        }
        if(data.variants_truncated)review.append(e('p','lsa-warning','Список вариантов превышает допустимый предел. Восстановление запрещено.'));
        review.append(e('p','lsa-note',(statuses[data.status]||'Неизвестный статус')+' · срок: '+utc(data.expires_at)));
        if(!data.eligible){
          review.append(e('p','lsa-warning',(reasons[data.reason]||'Восстановление недоступно.')+' Для изменения срока или адресов используйте обычный редактор ссылки.'));
          return;
        }
        review.append(e('p','lsa-warning','Локальная проверка формата не подтверждает безопасность сайта или его доступность. Убедитесь, что все адреса принадлежат ожидаемым ресурсам. Возврат активности снова разрешит переход по короткой ссылке.'));
        const label=e('label','lsa-check'), check=e('input');check.type='checkbox';
        label.append(check,e('span','','Я проверил основной адрес и все варианты A/B, согласен снова включить эту ссылку.'));
        const restore=e('button','primary','Восстановить активность');restore.type='button';restore.disabled=true;
        check.onchange=()=>{restore.disabled=!check.checked||busy;};
        restore.onclick=async()=>{
          if(busy||!check.checked||reviewData!==data)return;
          busy=true;restore.disabled=true;check.disabled=true;
          try{
            await ctx.api('studio/audit/restore/'+encodeURIComponent(data.slug),'POST',{revision:data.revision,confirm:true});
            ctx.notify('Активность ссылки восстановлена.');
            if(active())await reload();
          }catch(err){
            if(active()&&epoch===reviewSerial){
              clearReview();message('Восстановление не выполнено. Проверьте текущий адрес ещё раз: '+err.message);
            }
          }finally{busy=false;}
        };
        review.append(label,restore);review.scrollIntoView({block:'nearest'});
      }catch(err){if(active()&&epoch===reviewSerial){review.replaceChildren(e('p','lsa-warning','Не удалось получить текущие адреса: '+err.message));}}
    }
    refresh.onclick=reload;moreLog.onclick=()=>load('events',true);moreInventory.onclick=()=>load('inventory',true);
    reload();
  }
  LinkStudio.register({id:'audit',title:'Link Audit',mount});
})();
