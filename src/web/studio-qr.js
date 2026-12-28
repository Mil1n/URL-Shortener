/* Link Studio: transparent single-link QR cards. No external URL fetching. */
(function(global){
  'use strict';
  const controllers=new WeakMap();
  const validSlug=value=>typeof value==='string'&&/^[A-Za-z0-9_-]{3,64}$/.test(value);
  function checked(value,slug){
    if(!value||value.slug!==slug||value.encoding!=='direct'||typeof value.destination_url!=='string'||
      new TextEncoder().encode(value.destination_url).length>512||!['classic','navy','forest'].includes(value.palette)||
      !['compact','standard','print'].includes(value.size)||value.quiet_zone!==4||
      !Number.isInteger(value.width)||!Number.isInteger(value.height)||value.width<100||value.width>1600||value.height<100||value.height>3000||
      typeof value.svg!=='string'||value.svg.length>300000||!value.svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg"')||
      /<(?:script|foreignObject|image|use|a)\b|<!DOCTYPE|<!ENTITY/i.test(value.svg))throw Error('Некорректный ответ QR Studio.');
    return value;
  }
  function mount(panel,ctx){
    const doc=panel.ownerDocument||document;
    const el=(tag,cls='',text)=>{
      const node=doc.createElement(tag);if(cls)node.className=cls;if(text!==undefined)node.textContent=text;return node;
    };
    const button=(caption,handler,cls='studio-qr-button')=>{
      const node=el('button',cls,caption);node.type='button';node.addEventListener('click',handler);return node;
    };
    const option=(value,text)=>{const o=el('option','',text);o.value=value;return o;};
    const field=(title,node)=>{const l=el('label','studio-qr-field');l.append(el('span','',title),node);return l;};
    const root=el('section','studio-qr-panel');
    root.append(el('h3','','Прозрачный QR Studio'),
      el('p','studio-qr-note','QR-код содержит исходный прямой адрес одной вашей активной ссылки, а не сокращённый адрес или скрытое перенаправление. A/B-ссылки, подозрительные и недействительные адреса не поддерживаются.'),
      el('p','studio-qr-warning','Проверяйте адрес перед печатью или передачей. QR Studio не проверяет содержимое сайта и возможные последующие перенаправления; не публикуйте ссылки с приватными параметрами.'));
    const form=el('form','studio-qr-form');
    const choices=el('select');choices.setAttribute('aria-label','Выбрать активную ссылку');
    choices.append(option('','Введите slug вручную'));
    const slug=el('input');slug.type='text';slug.required=true;slug.maxLength=64;slug.placeholder='например, project-2026';slug.setAttribute('aria-label','Slug существующей ссылки');
    const palette=el('select');palette.setAttribute('aria-label','Палитра QR');
    for(const [key,label] of [['classic','Чёрный / белый'],['navy','Тёмно-синий / белый'],['forest','Тёмно-зелёный / светлый']])palette.append(option(key,label));
    const size=el('select');size.setAttribute('aria-label','Размер QR');
    for(const [key,label] of [['compact','Компактный'],['standard','Стандартный'],['print','Для печати']])size.append(option(key,label));
    size.value='standard';
    const generate=el('button','studio-qr-button studio-qr-primary','Создать QR для прямого адреса');generate.type='submit';
    form.append(field('Выбрать из активных (до 100)',choices),field('Slug ссылки',slug),field('Контрастная палитра',palette),field('Размер',size),generate);
    const status=el('p','studio-qr-status');status.setAttribute('role','status');
    const printCard=el('section','studio-qr-print-card');printCard.hidden=true;
    const img=el('img','studio-qr-image');img.alt='QR-код прямого адреса';
    const direct=el('code','studio-qr-destination');
    const meta=el('p','studio-qr-note');
    printCard.append(el('h4','','Прямой адрес, закодированный в QR'),direct,img,meta);
    const actions=el('div','studio-qr-actions');actions.hidden=true;
    const png=button('Скачать PNG с адресом',()=>downloadPng());
    const svg=button('Скачать SVG с адресом',()=>downloadSvg());
    const print=button('Печать QR и адреса',()=>printCardOnly());
    actions.append(png,svg,print);
    root.append(form,status,printCard,actions);panel.replaceChildren(root);
    let disposed=false,generation=0,pending=null,listRequest=null,result=null,imageUrl=null,busy=false;
    const downloadUrls=new Set();
    function revoke(url){
      if(url){global.URL.revokeObjectURL(url);downloadUrls.delete(url);}
    }
    function clearResult(){
      result=null;
      if(imageUrl){revoke(imageUrl);imageUrl=null;}
      img.removeAttribute('src');direct.textContent='';meta.textContent='';
      printCard.hidden=true;actions.hidden=true;png.disabled=svg.disabled=print.disabled=true;
    }
    function invalidate(){
      generation++;pending?.abort();pending=null;busy=false;generate.disabled=false;clearResult();status.textContent='';
    }
    for(const control of [slug,palette,size])control.addEventListener('input',invalidate);
    choices.addEventListener('change',()=>{if(choices.value){slug.value=choices.value;invalidate();}});
    async function loadChoices(){
      if(disposed)return;
      listRequest=new AbortController();
      try{
        const data=await ctx.api('links?limit=100&is_active=true','GET',undefined,listRequest.signal);
        if(disposed||!panel.isConnected)return;
        if(!Array.isArray(data?.links))return;
        const seen=new Set(),now=Date.now();
        for(const row of data.links.slice(0,100)){
          if(!row||!validSlug(row.slug)||seen.has(row.slug)||row.is_active!==true)continue;
          if(row.expires_at&&(!Number.isFinite(Date.parse(row.expires_at))||Date.parse(row.expires_at)<=now))continue;
          seen.add(row.slug);choices.append(option(row.slug,row.slug));
        }
      }catch{/* Manual slug remains available if listing is denied or unavailable. */}
    }
    form.addEventListener('submit',async event=>{
      event.preventDefault();if(disposed||busy)return;
      const selected=slug.value.trim();
      if(!validSlug(selected)){status.textContent='Введите корректный slug существующей ссылки (3–64 символа).';return;}
      invalidate();busy=true;generate.disabled=true;const token=++generation;
      const controller=new AbortController();pending=controller;status.textContent='Готовлю QR-код…';
      try{
        const data=checked(await ctx.api('studio/qr','POST',{slug:selected,palette:palette.value,size:size.value},controller.signal),selected);
        if(disposed||token!==generation||!panel.isConnected)return;
        result=data;
        imageUrl=global.URL.createObjectURL(new Blob([data.svg],{type:'image/svg+xml;charset=utf-8'}));
        img.src=imageUrl;
        direct.textContent=data.destination_url;
        meta.textContent='Прямой адрес · защитное поле 4 модуля · '+data.qr_px+' × '+data.qr_px+' px (сам QR).';
        printCard.hidden=false;actions.hidden=false;png.disabled=svg.disabled=print.disabled=false;
        status.textContent='Готово. Адрес виден на карточке и на обоих скачиваемых форматах.';
      }catch(error){
        if(!disposed&&token===generation&&error.name!=='AbortError'){
          status.textContent=(error.message||'Не удалось создать QR.')+' Проверьте, что ссылка ваша, активна, не просрочена и имеет один допустимый прямой адрес (до 512 байт).';
        }
      }finally{
        if(!disposed&&token===generation){busy=false;pending=null;generate.disabled=false;}
      }
    });
    function downloadBlob(blob,filename){
      if(disposed||!panel.isConnected)return;
      const url=global.URL.createObjectURL(blob);downloadUrls.add(url);
      const a=el('a');a.href=url;a.download=filename;a.click();
      global.setTimeout(()=>revoke(url),2000);
    }
    function downloadSvg(){
      if(!result||disposed)return;
      downloadBlob(new Blob([result.svg],{type:'image/svg+xml;charset=utf-8'}),result.slug+'-direct-qr.svg');
    }
    async function downloadPng(){
      if(!result||disposed||png.disabled)return;
      const token=generation,data=result;png.disabled=true;
      try{
        await img.decode();
        if(disposed||token!==generation||result!==data||!panel.isConnected)return;
        // Render the complete labeled SVG, not the unlabeled raw QR PNG.
        const canvas=el('canvas');canvas.width=data.width;canvas.height=data.height;
        const drawing=canvas.getContext('2d',{alpha:false});
        if(!drawing)throw Error('canvas');
        drawing.imageSmoothingEnabled=false;drawing.drawImage(img,0,0,data.width,data.height);
        const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
        if(!blob)throw Error('png');
        if(disposed||token!==generation||result!==data||!panel.isConnected)return;
        downloadBlob(blob,data.slug+'-direct-qr.png');
      }catch{
        if(!disposed&&token===generation)status.textContent='Не удалось подготовить PNG. Скачайте SVG с видимым адресом.';
      }finally{if(!disposed&&token===generation&&result===data)png.disabled=false;}
    }
    function printCardOnly(){
      if(!result||disposed||!panel.isConnected)return;
      doc.body.classList.add('studio-qr-print-mode');
      try{global.print();}finally{doc.body.classList.remove('studio-qr-print-mode');}
    }
    controllers.set(panel,{destroy(){
      disposed=true;generation++;pending?.abort();listRequest?.abort();clearResult();
      for(const url of downloadUrls)revoke(url);
      doc.body.classList.remove('studio-qr-print-mode');
    }});
    loadChoices();
  }
  const registry=typeof LinkStudio!=='undefined'?LinkStudio:global.LinkStudio;
  registry?.register({id:'qr',title:'QR Studio',mount,unmount(panel){controllers.get(panel)?.destroy();controllers.delete(panel);}});
})(typeof window==='object'?window:globalThis);
