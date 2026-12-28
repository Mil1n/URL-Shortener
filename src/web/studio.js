"use strict";
// One authenticated dashboard, five independently mounted, scoped views.
const LinkStudio = (() => {
  const modules = new Map(), order = ["organize","qr","analytics","audit","security"];
  const subtitles = {
    organize:"Папки и заметки", qr:"Прозрачные QR-коды", analytics:"Сравнение периодов",
    audit:"История и состояние", security:"Ключи и приватность",
  };
  let root, panel, selected = "organize", active;
  function register(module) {
    if (!module || !order.includes(module.id) || modules.has(module.id) || typeof module.mount !== "function")
      throw new Error("Invalid Studio module");
    modules.set(module.id,module);
  }
  function show(shell, parentContext, id = selected) {
    close();
    root = shell;
    const hero = document.createElement("div");
    hero.className = "studio-hero";
    const text = document.createElement("div");
    text.append(parentContext.el("small","studio-kicker","MIL1N / LINKOS 3.0"),parentContext.el("h2","","Link Studio"),
      parentContext.el("p","","Организация, печать, аналитика и безопасность ссылок в одной рабочей области."));
    hero.append(text,parentContext.el("span","studio-chip","Локальный сервер"));
    const nav = document.createElement("div");
    nav.className = "studio-navigation";
    nav.setAttribute("role","group");
    nav.setAttribute("aria-label","Разделы Link Studio");
    const content = document.createElement("div");
    content.className = "studio-content";
    root.replaceChildren(hero,nav,content);
    for (const key of order) {
      const module = modules.get(key);
      if (!module) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "studio-navigation-button";
      button.dataset.studioTab = key;
      button.append(parentContext.el("strong","",module.title),parentContext.el("small","",subtitles[key]));
      button.onclick = () => select(key);
      nav.append(button);
    }
    function select(key) {
      const module = modules.get(key);
      if (!module) return;
      selected = key;
      active?.unmount?.(panel,parentContext);
      // A detached element can't be updated by an obsolete request or handler.
      panel?.remove();
      panel = document.createElement("section");
      panel.className = "studio-panel";
      panel.dataset.studioPanel = key;
      content.replaceChildren(panel);
      active=module;
      for (const b of nav.children) b.setAttribute("aria-pressed",String(b.dataset.studioTab===key));
      const mountedPanel = panel;
      try {
        Promise.resolve(module.mount(mountedPanel,parentContext)).catch(error => {
          if (mountedPanel.isConnected && panel===mountedPanel)
            parentContext.notify(error.message || "Не удалось открыть раздел.");
        });
      } catch (error) {
        console.error("Link Studio",key,error);
        panel.replaceChildren(parentContext.el("p","error","Не удалось открыть раздел. Основная панель доступна."));
      }
    }
    select(modules.has(id)?id:order[0]);
  }
  function close(){
    active?.unmount?.(panel);
    panel?.remove();
    root?.replaceChildren();
    root=panel=active=null;
  }
  return {register,show,close};
})();
