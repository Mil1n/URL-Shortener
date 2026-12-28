"use strict";

const $ = selector => document.querySelector(selector);
const format = value => value.toLocaleString("ru-RU");
const dateFormat = new Intl.DateTimeFormat("ru", {day: "numeric", month: "short", timeZone: "UTC"});
const dateLabel = iso => dateFormat.format(new Date(iso)).replace(".", "");
const pageSize = 12;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svg(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

function icon(name) {
  const image = svg("svg", {"aria-hidden": true});
  image.append(svg("use", {href: "#" + name}));
  return image;
}

function action(name, label, handler) {
  const button = el("button", "icon");
  button.title = label;
  button.setAttribute("aria-label", label);
  button.append(icon(name));
  button.onclick = handler;
  return button;
}

const errors = {
  slug_reserved: "Этот адрес используется сервисом. Выберите другой.",
  slug_taken: "Короткий адрес уже занят.",
  "slug_must_match_[A-Za-z0-9_-]{3,64}": "Проверьте формат короткого адреса.",
  destination_url_must_be_http_or_https: "Адрес должен начинаться с http:// или https://.",
  destination_url_private_hosts_not_allowed: "Укажите публичный адрес.",
  destination_url_credentials_not_allowed: "Уберите логин и пароль из адреса.",
  rate_limited: "Слишком много запросов. Повторите через минуту.",
  not_found: "Ссылка не найдена.",
  folder_limit: "Достигнут лимит папок.",
  folder_conflict: "Папка с таким названием уже есть.",
  folder_not_empty: "Сначала перенесите ссылки из папки.",
  folder_not_found: "Папка недоступна.",
  duplicate_tags: "Теги должны быть уникальными.",
  conflict: "Данные изменились. Обновите раздел.",
  database_busy: "База занята. Повторите запрос позже.",
  invalid_payload: "Проверьте заполненные поля.",
  link_inactive_or_expired: "Ссылка отключена или истекла.",
  variant_link_not_supported: "Для QR Studio нужен один прямой адрес.",
  invalid_destination: "Адрес не прошёл локальную проверку.",
  destination_too_long: "Адрес слишком длинный для печатного QR.",
  audit_review_stale: "Ссылка изменилась. Проверьте адресы ещё раз.",
};

let apiKey = "";
let overview;
let page = "home";
let offset = 0;
let listRequest;
let searchTimer;
let toastTimer;

function notify(message) {
  clearTimeout(toastTimer);
  const target = $("#toast");
  target.textContent = message;
  toastTimer = setTimeout(() => { target.textContent = ""; }, 3000);
}

async function api(path, method = "GET", data, signal) {
  const headers = {"X-API-Key": apiKey};
  if (data) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch("/api/" + path, {
      method, signal, headers, body: JSON.stringify(data), redirect: "error",
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error("Сервер недоступен. Проверьте соединение и повторите попытку.");
  }
  if (response.status === 401) {
    if (!$("#app").hidden) logout();
    throw new Error("Ключ неверен или срок его действия истёк.");
  }
  if (response.status === 403) throw new Error("Недостаточно прав для этого действия.");
  const body = await response.json().catch(() => null);
  if (!response.ok || !body) throw new Error(errors[body?.error] || "Не удалось выполнить запрос.");
  return body;
}

function logout() {
  apiKey = "";
  location.reload();
}

$("#exit").onclick = logout;
$("#auth").onsubmit = async event => {
  event.preventDefault();
  $("#auth .error").textContent = "";
  $("#auth button").disabled = true;
  apiKey = $("#credential").value.trim();
  try {
    await loadOverview();
    $("#credential").value = "";
    $("#login").hidden = true;
    $("#app").hidden = false;
    await loadList();
  } catch (error) {
    apiKey = "";
    $("#auth .error").textContent = error.message;
    $("#credential").select();
  } finally {
    $("#auth button").disabled = false;
  }
};

function theme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  const label = dark ? "Светлая тема" : "Тёмная тема";
  $("#theme").setAttribute("aria-label", label);
  $("#theme span").textContent = label;
  $("#theme use").setAttribute("href", dark ? "#sun" : "#moon");
}

try { theme(localStorage.getItem("linkos-theme") === "dark"); } catch { theme(false); }
$("#theme").onclick = () => {
  const dark = !document.documentElement.classList.contains("dark");
  theme(dark);
  try { localStorage.setItem("linkos-theme", dark ? "dark" : "light"); } catch { /* Optional. */ }
};

function drawTrend(daily) {
  const chart = $("#chart");
  chart.replaceChildren();
  const max = Math.max(...daily.map(day => day.clicks), 1);
  const unit = 10 ** Math.max(0, Math.floor(Math.log10(max / 4)));
  const step = Math.ceil(max / 4 / unit) * unit;
  const plot = el("div", "plot");
  for (let i = 0; i <= 4; i++) {
    const line = el("div", "gridline", (step * i).toLocaleString("ru", {notation: "compact"}));
    line.style.bottom = (i * 25) + "%";
    plot.append(line);
  }
  const graph = svg("svg", {viewBox: "0 0 100 100", preserveAspectRatio: "none", "aria-hidden": true});
  const gradient = svg("linearGradient", {id: "area", x2: 0, y2: 1});
  gradient.append(svg("stop", {"stop-color": "currentColor", "stop-opacity": .24}),
                  svg("stop", {offset: 1, "stop-color": "currentColor", "stop-opacity": .01}));
  const points = daily.map(({clicks}, i) => [i * 100 / (daily.length - 1), 100 - 25 * clicks / step]);
  const path = "M" + points.join(" L");
  graph.append(gradient, svg("path", {d: path + " V100 H0 Z", fill: "url(#area)"}),
               svg("path", {d: path, fill: "none", stroke: "currentColor",
                            "stroke-width": 2.5, "vector-effect": "non-scaling-stroke"}));
  plot.append(graph);
  const ticks = new Set(Array.from({length: 7}, (_, i) => Math.round(i * (daily.length - 1) / 6)));
  daily.forEach(({date, clicks}, i) => {
    const [x, y] = points[i];
    const point = el("button", "point");
    point.style.left = x + "%";
    point.style.top = y + "%";
    const label = dateLabel(date);
    point.setAttribute("aria-label", label + ", переходов (UTC) — " + format(clicks));
    point.dataset.tip = label + " · " + format(clicks);
    point.onclick = () => point.focus();
    plot.append(point);
    if (ticks.has(i)) {
      const tick = el("span", "tick", label);
      tick.style.left = x + "%";
      plot.append(tick);
    }
  });
  chart.append(plot);
}

function drawDevices({devices, total_clicks}) {
  const chart = $("#donut");
  const legend = $("#legend");
  chart.replaceChildren();
  legend.replaceChildren();
  const labels = {desktop: "Компьютеры", mobile: "Телефоны", tablet: "Планшеты", unknown: "Другие"};
  const circle = {cx: 60, cy: 60, r: 49, pathLength: 100, fill: "none", "stroke-width": 15};
  chart.append(svg("circle", {...circle, stroke: "var(--line)"}));
  if (!total_clicks) {
    legend.textContent = "Нет переходов за этот период";
    return;
  }
  let offset = 0;
  Object.entries(devices).forEach(([device, count], i) => {
    const share = 100 * count / total_clicks;
    const color = "var(--slice-" + i + ")";
    chart.append(svg("circle", {...circle, stroke: color, "stroke-dasharray": share + " 100",
                                  "stroke-dashoffset": -offset, transform: "rotate(-90 60 60)"}));
    offset += share;
    const line = el("div", "row");
    const dot = el("span", "dot");
    dot.style.backgroundColor = color;
    line.append(dot, el("span", "", labels[device] || "Другие"), el("b", "", Math.round(share) + "%"));
    line.title = "Переходов — " + format(count);
    legend.append(line);
  });
}

async function loadOverview() {
  const result = await api("overview?days=" + $("#days").value);
  overview = result;
  $("#workspace").textContent = result.workspace_id;
  $("#avatar").textContent = result.workspace_id[0]?.toUpperCase();
  $("#create").hidden = !result.can_edit || page === "studio";
  $("#total").textContent = format(result.total_links);
  $("#active").textContent = format(result.active_links);
  document.querySelectorAll(".stat, #charts, #count-header").forEach(node => {
    node.hidden = !result.stats;
  });
  if (result.stats) {
    $("#clicks").textContent = format(result.stats.total_clicks);
    $("#unique").textContent = format(result.stats.unique_clicks);
    drawTrend(result.stats.clicks_by_day);
    drawDevices(result.stats);
  }
}

function shortName(link) {
  return link.short_url.replace(/^https?:\/\//i, "");
}

function linkStatus(link) {
  if (!link.is_active) return "Отключена";
  if (link.expires_at && new Date(link.expires_at) < Date.now()) return "Истекла";
  return "Активна";
}

function badge(link) {
  const status = linkStatus(link);
  const color = {Активна: "green", Истекла: "orange", Отключена: ""};
  return el("span", "badge " + color[status], status);
}

function qrPath(link) {
  return "/qr/" + encodeURIComponent(link.slug);
}

function linkRow(link) {
  const row = el("tr");
  const title = el("div", "row");
  const name = el("a", "name", shortName(link));
  name.title = link.short_url;
  if (/^https?:\/\//i.test(link.short_url)) {
    name.href = link.short_url;
    name.target = "_blank";
    name.rel = "noopener noreferrer";
  }
  title.append(name, action("copy", "Копировать ссылку", () => copy(link.short_url)));
  const destination = el("small", "", link.destination_url);
  destination.title = link.destination_url;
  const address = el("div", "address");
  address.append(title, destination);
  const mark = el("i", "purple");
  mark.append(icon("link"));
  const summary = el("div", "row");
  summary.append(mark, address);
  row.insertCell().append(summary);
  row.insertCell().append(badge(link));
  if (overview.stats) {
    const count = el("button", "text count", format(link.total_clicks));
    count.prepend(icon("bars"));
    count.title = "Статистика за всё время";
    count.onclick = () => showStats(link);
    row.insertCell().append(count);
  }
  const created = row.insertCell();
  created.className = "date";
  created.textContent = new Date(link.created_at).toLocaleDateString("ru-RU");
  const actions = row.insertCell();
  actions.append(action("qr", "Показать QR-код", () => showShare(link)));
  const preview = el("a", "icon studio-preview-link"); preview.append(icon("search")); preview.setAttribute("aria-label","Предпросмотр адреса"); preview.title="Предпросмотр адреса";
  preview.href = "/preview/" + encodeURIComponent(link.slug) + "/page"; preview.target = "_blank"; preview.rel = "noopener noreferrer";
  actions.append(preview);
  if (overview.can_edit) actions.append(action("edit", "Изменить ссылку", () => edit(link)));
  return row;
}

function codeCard(link) {
  const card = el("article");
  const image = el("img");
  image.src = qrPath(link);
  image.alt = "QR-код для " + link.slug;
  image.loading = "lazy";
  const name = el("button", "name", shortName(link));
  name.onclick = () => showShare(link);
  const download = el("a", "button", "Скачать SVG");
  download.prepend(icon("down"));
  download.href = image.src;
  download.download = link.slug + ".svg";
  card.append(image, name, badge(link), download);
  return card;
}

async function loadList() {
  if (page === "studio") return;
  listRequest?.abort();
  listRequest = new AbortController();
  const home = page === "home";
  const codes = page === "codes";
  const limit = home ? 5 : pageSize;
  const params = new URLSearchParams({limit, offset, include_clicks: !codes});
  const search = $("#search-links").value.trim();
  if (search) params.set("q", search);
  if ($("#status").value) params.set("is_active", $("#status").value);
  $("#notice").textContent = "";
  $("#collection").setAttribute("aria-busy", "true");
  try {
    const {links, pagination} = await api("links?" + params, "GET", undefined, listRequest.signal);
    if (!links.length && offset) {
      offset = 0;
      return loadList();
    }
    const {total} = pagination;
    $("#items").replaceChildren(...(codes ? [] : links.map(linkRow)));
    $("#codes").replaceChildren(...(codes ? links.map(codeCard) : []));
    $("table").hidden = !total || codes;
    $("#codes").hidden = !total || !codes;
    $("#empty").hidden = Boolean(total);
    if (!total) {
      const filtered = search || $("#status").value;
      $("#empty h3").textContent = filtered ? "Ссылок не найдено" : "Здесь появятся ваши ссылки";
      $("#empty p").textContent = filtered ? "Попробуйте другой запрос или фильтр."
        : overview.can_edit ? "Создайте первую короткую ссылку, чтобы получить QR-код." : "В рабочей области пока нет ссылок.";
    }
    $("#pagination").hidden = home || total <= limit;
    $("#pagination span").textContent = (offset + 1) + "–" + (offset + links.length) + " из " + format(total);
    $("#prev").disabled = offset === 0;
    $("#next").disabled = offset + links.length >= total;
  } catch (error) {
    if (error.name === "AbortError") return;
    $("#notice").textContent = error.message;
    $("table").hidden = $("#codes").hidden = $("#pagination").hidden = $("#empty").hidden = true;
  }
  $("#collection").removeAttribute("aria-busy");
}

function studioContext() {
  return {api,el,notify,overview,download(filename,text,mime="application/json") {
    const blob = new Blob([text],{type:mime});
    const url = URL.createObjectURL(blob), a = document.createElement("a");
    a.href=url; a.download=filename;
    document.body.append(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url),2000);
  }};
}

function navigate(target) {
  const wasStudio = page === "studio";
  page = target;
  if (target === "studio") {
    listRequest?.abort();
    clearTimeout(searchTimer);
    $("#overview").hidden = $("#collection").hidden = $("#create").hidden = true;
    $("#studio-shell").hidden = false;
    $("#notice").textContent = "";
    for(const button of document.querySelectorAll("nav button")) {
      if(button.dataset.page === "studio") button.setAttribute("aria-current","page");
      else button.removeAttribute("aria-current");
    }
    $("#page-title").textContent="Link Studio";
    LinkStudio.show($("#studio-shell"),studioContext());
    window.scrollTo(0,0);
    return;
  }
  if (wasStudio) {
    LinkStudio.close();
    $("#studio-shell").hidden=true;
    $("#collection").hidden=false;
    $("#create").hidden=!overview.can_edit;
    loadOverview().catch(error=>notify(error.message));
  }
  offset = 0;
  clearTimeout(searchTimer);
  $("#search-links").value = $("#status").value = "";
  const home = page === "home";
  $("#overview").hidden = !home;
  $("#filters").hidden = home;
  $("#show-all").hidden = !home;
  $("#list-title").textContent = home ? "Последние ссылки" : page === "codes" ? "Галерея" : "Все ссылки";
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.page === page) {
      button.setAttribute("aria-current", "page");
      $("#page-title").textContent = button.textContent;
    } else button.removeAttribute("aria-current");
  }
  loadList();
  window.scrollTo(0, 0);
}

async function refresh() {
  $("#reload").disabled = $("#days").disabled = true;
  try {
    await loadOverview();
    if(page === "studio") LinkStudio.show($("#studio-shell"),studioContext());
    else await loadList();
  } catch (error) {
    $("#days").value = String(overview.stats?.clicks_by_day.length || 7);
    $("#notice").textContent = error.message;
  } finally {
    $("#reload").disabled = $("#days").disabled = false;
  }
}

for (const button of document.querySelectorAll("nav button")) {
  button.onclick = () => navigate(button.dataset.page);
}
$("#show-all").onclick = () => navigate("links");
$("#reload").onclick = $("#days").onchange = refresh;
$("#search-links").oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { offset = 0; loadList(); }, 280);
};
$("#status").onchange = () => { offset = 0; loadList(); };
$("#prev").onclick = () => { offset = Math.max(0, offset - pageSize); loadList(); };
$("#next").onclick = () => { offset += pageSize; loadList(); };

for (const close of document.querySelectorAll(".close")) {
  close.onclick = () => close.closest("dialog").close();
}

function showShare(link, created = false) {
  $("#share-title").textContent = created ? "Ссылка создана" : "QR-код";
  const status = linkStatus(link);
  $("#share-status").textContent = status === "Активна" ? "" :
    "Статус ссылки — " + status.toLowerCase() + ". Переход по коду пока недоступен.";
  $("#share .error").textContent = "";
  $("#share img").src = qrPath(link);
  $("#share a").href = qrPath(link);
  $("#share a").download = link.slug + ".svg";
  $("#short").value = link.short_url;
  $("#share").showModal();
}

async function copy(url) {
  try {
    await navigator.clipboard.writeText(url);
  } catch {
    // Let the user copy by hand if the browser blocks clipboard access.
    if ($("#share").open) {
      $("#short").select();
      $("#share .error").textContent = "Скопируйте выделенный адрес вручную.";
    } else {
      window.prompt("Скопируйте адрес вручную", url);
    }
    return;
  }
  if ($("#share").open) $("#copy-url").textContent = "Скопировано";
  else notify("Ссылка скопирована");
}

$("#share").onclose = () => $("#copy-url").replaceChildren(icon("copy"), "Копировать");
$("#copy-url").onclick = () => copy($("#short").value);
$("#short").onclick = () => $("#short").select();
$("#share img").onerror = () => { $("#share .error").textContent = "Не удалось получить QR-код."; };

async function showStats(link) {
  try {
    const data = await api("links/" + encodeURIComponent(link.slug) + "/stats");
    $("#detail-title").textContent = shortName(link);
    const line = (name, count) => {
      const row = el("div", "row");
      row.append(el("span", "", name), el("strong", "", format(count)));
      return row;
    };
    $("#numbers").replaceChildren(line("Всего", data.total_clicks), line("Уникальные", data.unique_clicks),
                                  line("Переходы ботов", data.bot_clicks));
    const sources = data.top_referrers.map(({referrer, clicks}) =>
      line(referrer === "direct" ? "Прямые" : referrer, clicks));
    $("#sources").replaceChildren(...(sources.length ? sources : ["Переходов ещё нет"]));
    $("#detail").showModal();
  } catch (error) {
    notify(error.message);
  }
}

function localTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  return new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

let editing;
$("#create").onclick = () => edit(null);

function edit(link) {
  editing = link;
  $("#editor-title").textContent = link ? "Изменить ссылку" : "Новая ссылка";
  $("#editor .error").textContent = "";
  $("#destination").value = link?.destination_url || "";
  $("#destination").disabled = Boolean(link?.destinations);
  $("#variants").hidden = !link?.destinations;
  $("#slug").value = link?.slug || "";
  $("#slug").disabled = $("#slug-help").hidden = Boolean(link);
  $("#expiration").value = localTime(link?.expires_at);
  $("#enabled").checked = link?.is_active ?? true;
  $("#switch").hidden = !link;
  $("#editor .primary").textContent = link ? "Сохранить" : "Сократить ссылку";
  $("#editor").showModal();
}

$("#link-form").onsubmit = async event => {
  event.preventDefault();
  const link = editing;
  const payload = link ? {is_active: $("#enabled").checked} : {slug: $("#slug").value.trim()};
  const expiration = $("#expiration").value;
  if (expiration !== localTime(link?.expires_at)) {
    payload.expires_at = expiration ? new Date(expiration).toISOString() : null;
  }
  if (!link?.destinations) payload.destination_url = $("#destination").value.trim();
  $("#editor .primary").disabled = true;
  try {
    const saved = link
      ? await api("links/" + encodeURIComponent(link.slug), "PATCH", payload)
      : await api("links", "POST", payload);
    $("#editor").close();
    if (link) {
      notify("Изменения сохранены");
    } else {
      offset = 0;
      $("#search-links").value = $("#status").value = "";
      showShare(saved, true);
    }
    await refresh();
  } catch (error) {
    $("#editor .error").textContent = error.message;
  } finally {
    $("#editor .primary").disabled = false;
  }
};

function fillPage(page=null) {
  $('#page-slug').value=page?.slug||'';$('#page-card-title').value=page?.title||'';$('#page-desc').value=page?.description||'';
  $('#page-links').value=(page?.links||[]).map(l=>l.label+' | '+l.url).join('\n');$('#page-public').checked=!!page?.published;
}
async function loadPages(){
  const data=await api('pages');const list=$('#page-list');list.replaceChildren();
  for(const page of data.pages){
    const row=el('div','row');row.append(el('strong','',page.title+' · '+(page.published?'Публичная':'Черновик')));
    const edit=el('button','','Изменить');edit.type='button';edit.onclick=()=>fillPage(page);row.append(edit);
    if(page.published){for(const [name,path] of [['Открыть','/p/'],['QR SVG','/p/']]){const a=el('a','button',name);a.href=path+encodeURIComponent(page.slug)+(name==='QR SVG'?'/qr':'');a.target='_blank';a.rel='noopener noreferrer';row.append(a);}}
    list.append(row);
  }
}
$('#personal-pages').onclick=async()=>{try{fillPage();await loadPages();$('#page-editor').showModal();}catch(e){notify(e.message);}};
$('#page-new').onclick=()=>fillPage();
$('#page-form').onsubmit=async e=>{e.preventDefault();const links=$('#page-links').value.split(/\r?\n/).filter(s=>s.trim()).map(s=>{const i=s.indexOf('|');return {label:i<0?'':s.slice(0,i).trim(),url:i<0?'':s.slice(i+1).trim()};});
  const published=$('#page-public').checked;if(published&&!confirm('Опубликовать только введённые данные? Страница станет доступна любому по адресу.'))return;
  try{const saved=await api('pages','POST',{slug:$('#page-slug').value,title:$('#page-card-title').value,description:$('#page-desc').value,links,published});fillPage(saved);await loadPages();$('#page-error').textContent='Сохранено.';}
  catch(e){$('#page-error').textContent=e.message;}
};
