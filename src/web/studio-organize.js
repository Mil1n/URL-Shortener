"use strict";
(() => {
  const base="studio/organize";
  LinkStudio.register({id:"organize",title:"Организация",mount(panel,ctx){
    const {el,api}=ctx;
    const root=el("section","ls-organize"),heading=el("h2","","Организация ссылок");
    const intro=el("p","","Личные папки, теги и заметки доступны только в текущем рабочем пространстве. Они не меняют адреса, перенаправления или публичные страницы.");
    const status=el("p","ls-org-status");status.setAttribute("role","status");
    let request=null,folders=[],before=null,next=null,stack=[],busy=false,applied={q:"",tag:"",folder:""};
    const canEdit=ctx.overview?.can_edit!==false;
    const alive=()=>root.isConnected;
    const label=(title,input)=>{const l=el("label","ls-org-field");l.append(el("span","",title),input);return l;};
    const button=(title,fn,cls="button")=>{const b=el("button",cls,title);b.type="button";b.onclick=fn;return b;};
    const input=(placeholder,max)=>{const n=el("input");n.placeholder=placeholder;n.maxLength=max;return n;};
    const search=el("form","ls-org-filters"),q=input("Адрес, тег, заметка…",160),tag=input("Точное название тега",32),filter=el("select");
    const find=el("button","primary","Найти");find.type="submit";
    search.append(label("Поиск",q),label("Папка",filter),label("Тег",tag),find);
    const folderForm=el("form","ls-org-folderform"),newName=input("Например, Работа",80),create=el("button","primary","Создать папку");
    newName.required=true;create.type="submit";folderForm.append(label("Новая папка",newName),create);
    const folderList=el("div","ls-org-folders"),list=el("div","ls-org-links"),pagination=el("div","ls-org-actions");
    const prev=button("Назад",()=>{before=stack.pop()??null;load();});
    const forward=button("Далее",()=>{stack.push(before);before=next;load();});
    pagination.append(prev,forward);
    root.append(heading,intro,folderForm,folderList,search,status,list,pagination);panel.append(root);
    folderForm.hidden=!canEdit;
    function options(select,selected,all=false){
      select.replaceChildren();
      if(all){const a=el("option","","Все папки");a.value="";select.append(a);}
      const none=el("option","","Без папки");none.value=all?"none":"";select.append(none);
      for(const folder of folders){const o=el("option","",folder.name);o.value=String(folder.id);select.append(o);}
      select.value=selected??"";if(select.selectedIndex<0)select.selectedIndex=0;
    }
    function controls(){
      prev.disabled=busy||!stack.length;forward.disabled=busy||next==null;find.disabled=busy;create.disabled=busy;
      for(const b of root.querySelectorAll("button[data-mutation]"))b.disabled=busy;
    }
    async function mutate(path,method,data,onSuccess){
      if(busy||!alive()||!canEdit)return;
      busy=true;controls();status.textContent="Сохранение…";
      const controller=new AbortController();request?.abort();request=controller;
      try{
        await api(base+path,method,data,controller.signal);
        if(!alive()||request!==controller)return;
        onSuccess?.();ctx.notify("Изменения сохранены");
        busy=false;await load();
      }catch(e){if(alive()&&request===controller&&e.name!=="AbortError")status.textContent=e.message||"Не удалось сохранить";}
      finally{if(request===controller&&alive()){busy=false;controls();}}
    }
    function mutationButton(title,fn){const b=button(title,fn);b.dataset.mutation="1";return b;}
    function renderFolders(){
      folderList.replaceChildren();
      if(!folders.length)folderList.append(el("small","","Папок пока нет."));
      for(const f of folders){
        const row=el("div","ls-org-folder"),name=el("strong","",f.name),actions=el("div","ls-org-actions");
        actions.append(mutationButton("Переименовать",()=>{
          const value=prompt("Новое название папки",f.name);
          if(value!==null&&value.trim()&&value.length<=80)mutate("/folders/"+f.id,"PATCH",{name:value});
        }),mutationButton("Удалить",()=>{
          if(confirm("Удалить пустую папку? Ссылки не удаляются."))mutate("/folders/"+f.id,"DELETE",{},()=>{
            if(filter.value===String(f.id))filter.value="";if(applied.folder===String(f.id))applied.folder="";before=null;stack=[];
          });
        }));
        row.append(name);if(canEdit)row.append(actions);folderList.append(row);
      }
    }
    function renderLink(link){
      const card=el("article","ls-org-card"),top=el("div","ls-org-top");
      top.append(el("h3","","/"+link.slug),el("small","",link.is_active?"Активна":"Отключена"));
      const target=el("p","ls-org-url",link.destination_preview+(link.destination_truncated?" … (сокращено)":""));
      const folder=folders.find(f=>f.id===link.folder_id);
      const meta=el("div","ls-org-tags");
      meta.append(el("span","ls-org-folderlabel",folder?.name||"Без папки"));
      for(const t of link.tags)meta.append(el("span","",t));
      card.append(top,target,meta);
      if(link.note)card.append(el("p","ls-org-note",link.note));
      const form=el("form","ls-org-edit");form.hidden=true;
      const picker=el("select");options(picker,link.folder_id===null?"":String(link.folder_id));
      // One tag per line permits punctuation such as commas without ambiguity.
      const tags=el("textarea");tags.rows=3;tags.maxLength=395;tags.value=link.tags.join("\n");
      const note=el("textarea");note.rows=4;note.maxLength=2000;note.value=link.note;
      const save=el("button","primary","Сохранить");save.type="submit";save.dataset.mutation="1";
      const edit=button("Изменить метаданные",()=>{form.hidden=false;edit.hidden=true;picker.focus();});
      const cancel=button("Отмена",()=>{form.hidden=true;edit.hidden=false;options(picker,link.folder_id===null?"":String(link.folder_id));tags.value=link.tags.join("\n");note.value=link.note;edit.focus();});
      const actions=el("div","ls-org-actions");actions.append(save,cancel);
      form.append(label("Папка",picker),label("Теги: по одному на строку, до 12",tags),label("Личная заметка (до 2000 символов)",note),actions);
      form.onsubmit=e=>{
        e.preventDefault();
        const values=tags.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
        if(values.length>12||values.some(t=>t.length>32)||new Set(values.map(t=>t.normalize("NFKC").toLowerCase())).size!==values.length){status.textContent="До 12 уникальных тегов, каждый до 32 символов.";return;}
        mutate("/links/"+encodeURIComponent(link.slug),"PATCH",{folder_id:picker.value?Number(picker.value):null,tags:values,note:note.value});
      };
      if(canEdit)card.append(edit,form);return card;
    }
    async function load(){
      if(!alive())return;
      request?.abort();const controller=new AbortController();request=controller;busy=true;controls();
      status.textContent="Загрузка…";
      const params=new URLSearchParams({limit:"20"});
      if(before!=null)params.set("before",String(before));
      if(applied.q)params.set("q",applied.q);
      if(applied.tag)params.set("tag",applied.tag);
      if(applied.folder)params.set("folder",applied.folder);
      try{
        const data=await api(base+"?"+params,"GET",undefined,controller.signal);
        if(!alive()||request!==controller)return;
        folders=data.folders;next=data.next_before;
        options(filter,filter.value,true);renderFolders();list.replaceChildren();
        for(const link of data.links)list.append(renderLink(link));
        status.textContent=data.links.length?("На этой странице: "+data.links.length):"Подходящих ссылок нет.";
      }catch(e){if(alive()&&request===controller&&e.name!=="AbortError")status.textContent=e.message||"Не удалось загрузить";}
      finally{if(alive()&&request===controller){busy=false;controls();}}
    }
    folderForm.onsubmit=e=>{e.preventDefault();if(newName.value.trim())mutate("/folders","POST",{name:newName.value},()=>{newName.value="";});};
    search.onsubmit=e=>{e.preventDefault();applied={q:q.value.trim(),tag:tag.value.trim(),folder:filter.value};before=null;stack=[];load();};
    // The shell replaces this subtree on tab navigation. Abort in-flight reads;
    // a completed mutation is intentionally not retried automatically.
    const observer=new MutationObserver(()=>{if(!alive()){request?.abort();observer.disconnect();}});
    observer.observe(document.body,{childList:true,subtree:true});
    options(filter,"",true);load();
  }});
})();
