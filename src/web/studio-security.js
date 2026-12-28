/* Link Studio Security Center: safe text-only rendering and explicit mutation confirmation. */
(function () {
  "use strict";
  const BASE = "studio/security";
  const SLUG = /^[A-Za-z0-9_-]{3,64}$/;

  function mount(panel, ctx) {
    const d = panel.ownerDocument || document;
    const make = (tag, cls, value) => {
      const node = d.createElement(tag);
      if (cls) node.className = cls;
      if (value !== undefined) node.textContent = String(value);
      return node;
    };
    const btn = (label, action, cls = "") => {
      const button = make("button", "ls-sec-button " + cls, label);
      button.type = "button";
      button.addEventListener("click", action);
      return button;
    };
    const info = (message) => make("p", "ls-sec-note", message);
    const status = (message = "") => {
      const node = info(message);
      node.setAttribute("role", "status");
      node.setAttribute("aria-live", "polite");
      return node;
    };
    const root = make("section", "ls-security");
    const top = make("div", "ls-sec-top");
    const heading = make("div");
    heading.append(make("h2", "", "Security Center"), info("Проверка локальной конфигурации, доступов и приватности. Без сетевых сканирований."));
    const reload = btn("Обновить", () => load());
    top.append(heading, reload);
    const topStatus = status("Загрузка…");
    const content = make("div", "ls-sec-content");
    root.append(top, topStatus, content);
    panel.replaceChildren(root);
    let loadVersion = 0;
    function report(node, message, error = false) {
      node.textContent = message;
      node.dataset.error = String(error);
    }
    function api(path, method = "GET", data) {
      return ctx.api(BASE + path, method, data);
    }
    function section(title, note) {
      const card = make("section", "ls-sec-card");
      card.append(make("h3", "", title));
      if (note) card.append(info(note));
      return card;
    }
    function check(card, title, result, note, state = "neutral") {
      const row = make("div", "ls-sec-check");
      row.dataset.state = state;
      const titleLine = make("div", "ls-sec-check-head");
      titleLine.append(make("strong", "", title), make("span", "ls-sec-badge", result));
      row.append(titleLine, info(note));
      card.append(row);
    }
    function settingsView(data) {
      const card = section("Конфигурация", "Показываются только флаги сервера. Это не внешняя проверка TLS или инфраструктуры.");
      if (!data.settings) {
        card.append(info("Для просмотра настроек требуется право keys:read."));
        return card;
      }
      const s = data.settings;
      const flag = (title, value, yes, no, note, reverse = false) => {
        const known = typeof value === "boolean";
        const state = !known ? "neutral" : (reverse ? !value : value) ? "good" : "warning";
        check(card, title, !known ? "Неизвестно" : value ? yes : no, note, state);
      };
      flag("Ключ запуска", s.default_key, "Внимание", "Настроен",
        "Не используйте общий или известный тестовый ключ в рабочей среде.", true);
      flag("Базовый адрес", s.base_url_configured, "Настроен", "Не задан",
        "Явно заданный адрес помогает формировать однозначные короткие ссылки.");
      flag("HTTPS", s.https_configured, "Заявлен", "Не заявлен",
        "Флаг конфигурации не подтверждает состояние сертификата или шифрования соединения.");
      flag("Доверенный прокси", s.trusted_proxy_configured, "Настроен", "Не задан",
        "Передавайте сведения о клиенте только через действительно доверенную инфраструктуру.");
      check(card, "Ограничение частоты", "В памяти",
        "Ограничитель локален для процесса и сбрасывается при перезапуске; для нескольких процессов нужна общая политика.", "neutral");
      check(card, "Публичный предпросмотр", "Открыт по адресу",
        "Предпросмотр показывает точную цель ссылки, но сам по себе не подтверждает её безопасность. Не храните секреты в публичных ссылках.", "neutral");
      return card;
    }

    function keyView(data) {
      const card = section("Ключи API", "Только метаданные текущей рабочей области; секреты и хеши здесь не отображаются. Отзыв необратим, ключ перестанет работать.");
      if (!data.permissions?.keys_read) {
        card.append(info("Требуется право keys:read."));
        return card;
      }
      const rows = make("div", "ls-sec-keys");
      for (const key of Array.isArray(data.keys) ? data.keys : []) {
        const row = make("article", "ls-sec-key");
        const top = make("div", "ls-sec-key-head");
        const text = make("div");
        text.append(make("strong", "", "#" + key.id + " · " + (key.name || "API key")));
        const badges = [
          key.revoked_at ? "Отозван" : key.protected ? "Защищён" : "Не отозван",
          ...(key.current ? ["Текущий ключ"] : []),
        ];
        text.append(info(badges.join(" · ")));
        top.append(text);
        row.append(top, info("Права: " + (Array.isArray(key.scopes) ? key.scopes.join(", ") : "—")));
        const dates = make("dl", "ls-sec-dates");
        for (const [label, value] of [
          ["Создан", key.created_at], ["Срок", key.expires_at], ["Последнее использование", key.last_used_at], ["Отозван", key.revoked_at],
        ]) {
          dates.append(make("dt", "", label), make("dd", "", value || "—"));
        }
        row.append(dates);
        if (key.can_revoke) {
          const actions = make("div", "ls-sec-actions");
          const confirmation = make("div", "ls-sec-confirm");
          confirmation.hidden = true;
          const prompt = make("p", "", "Точно отозвать ключ #" + key.id + "? Это может прервать работу подключённых приложений. Отменить отзыв нельзя.");
          const feedback = status();
          const doRevoke = btn("Подтверждаю отзыв #" + key.id, async () => {
            doRevoke.disabled = cancel.disabled = true;
            report(feedback, "Отзыв…");
            try {
              await api("/keys/" + encodeURIComponent(key.id) + "/revoke", "POST", { confirm: true, confirm_key_id: key.id });
              if (ctx.notify) ctx.notify("Ключ #" + key.id + " отозван");
              await load();
            } catch (error) {
              report(feedback, error?.message || "Не удалось отозвать ключ. Обновите список.", true);
              doRevoke.disabled = cancel.disabled = false;
            }
          }, "ls-sec-danger");
          const cancel = btn("Отмена", () => { confirmation.hidden = true; ask.hidden = false; ask.focus(); });
          const confirmActions = make("div", "ls-sec-actions");
          confirmActions.append(doRevoke, cancel);
          confirmation.append(prompt, confirmActions, feedback);
          const ask = btn("Отозвать", () => { ask.hidden = true; confirmation.hidden = false; cancel.focus(); }, "ls-sec-danger-outline");
          actions.append(ask); row.append(actions, confirmation);
        } else if (key.current) row.append(info("Текущий ключ нельзя отозвать из этой сессии."));
        else if (key.protected) row.append(info("Защищённые ключи нельзя отозвать здесь."));
        rows.append(row);
      }
      if (!rows.children.length) rows.append(info("В рабочей области нет сохранённых ключей."));
      card.append(rows);
      if (data.keys_more) card.append(info("Показаны 100 последних ключей."));
      return card;
    }

    function retentionView(data) {
      const card = section("Приватность статистики", "Удаление старых переходов выполняется вручную только после предварительной оценки. Ссылки, ключи и данные других областей не затрагиваются.");
      card.append(info("Автоматического удаления нет. " + (data.retention?.configured_days ? "Настроенный ориентир: " + data.retention.configured_days + " дней." : "Ориентир не задан.")));
      if (!data.permissions?.retention) {
        card.append(info("Для предварительной оценки и удаления нужны stats:read и keys:write."));
        return card;
      }
      const daysLabel = make("label", "ls-sec-field");
      daysLabel.append(make("span", "", "Удалить переходы старше"));
      const days = make("select");
      for (const value of data.retention?.allowed_days || [30, 90, 180, 365]) {
        const option = make("option", "", value + " дней");
        option.value = String(value); days.append(option);
      }
      days.value = String(data.retention?.configured_days || 90);
      daysLabel.append(days);
      const feedback = status("Сначала выполните предварительную оценку. Она ничего не удаляет.");
      const box = make("div", "ls-sec-confirm");
      box.hidden = true;
      const previewText = make("p");
      const confirmLabel = make("label", "ls-sec-check-label");
      const confirm = make("input");
      confirm.type = "checkbox";
      const confirmText = make("span", "", "Понимаю: удаление записей необратимо.");
      confirmLabel.append(confirm, confirmText);
      let plan = null, version = 0;
      const prune = btn("Удалить подтверждённый объём", async () => {
        if (!plan || !confirm.checked || prune.disabled) return;
        const chosen = plan;
        prune.disabled = preview.disabled = days.disabled = confirm.disabled = true;
        report(feedback, "Проверка и удаление…");
        try {
          const result = await api("/retention/prune", "POST", {
            days: chosen.days, cutoff: chosen.cutoff, count: chosen.count,
            digest: chosen.digest, confirm: true,
          });
          invalidate();
          report(feedback, "Удалено записей: " + result.deleted + ". Для следующей порции запустите новую оценку.");
          if (ctx.notify) ctx.notify("Удалено записей: " + result.deleted);
        } catch (error) {
          invalidate();
          report(feedback, (error?.message || "Не удалось выполнить удаление.") + " Повторите предварительную оценку.", true);
        } finally {
          preview.disabled = days.disabled = confirm.disabled = false;
        }
      }, "ls-sec-danger");
      prune.disabled = true;
      confirm.addEventListener("change", () => { prune.disabled = !plan || !plan.count || !confirm.checked; });
      function invalidate() {
        version++; plan = null; confirm.checked = false; prune.disabled = true; box.hidden = true;
      }
      days.addEventListener("change", () => { invalidate(); report(feedback, "Период изменился. Выполните новую предварительную оценку."); });
      const preview = btn("Предварительная оценка", async () => {
        invalidate();
        const started = version;
        preview.disabled = true;
        report(feedback, "Подсчёт записей…");
        try {
          const result = await api("/retention/preview", "POST", { days: Number(days.value) });
          if (version !== started) return;
          if (!Number.isInteger(result.count) || result.count < 0 || !result.cutoff || !result.digest) {
            throw new Error("Сервер не вернул подтверждаемую оценку.");
          }
          plan = result;
          previewText.textContent = "Граница UTC: " + result.cutoff + ". Записей в этой порции: " + result.count +
            (result.has_more ? ". Есть ещё записи; следующая порция требует новой оценки." : ".") +
            " Оценка действует " + Math.floor((result.expires_in_seconds || 600) / 60) + " мин.";
          box.hidden = false;
          confirm.disabled = !result.count;
          report(feedback, result.count ? "Ничего не удалено. Проверьте границу и количество." : "Подходящих записей нет.");
        } catch (error) {
          if (version === started) report(feedback, error?.message || "Не удалось рассчитать объём.", true);
        } finally { preview.disabled = false; }
      });
      box.append(previewText, confirmLabel, prune);
      card.append(daysLabel, preview, feedback, box);
      return card;
    }

    function destinationView(data) {
      const card = section("Куда ведёт ссылка", "Просмотр уже сохранённых точных адресов своей области. Адреса показываются как текст: внешние страницы не открываются автоматически.");
      if (!data.permissions?.destinations) {
        card.append(info("Требуется право links:read."));
        return card;
      }
      const label = make("label", "ls-sec-field");
      label.append(make("span", "", "Короткий идентификатор"));
      const input = make("input");
      input.type = "text";
      input.placeholder = "example";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.maxLength = 64;
      label.append(input);
      const output = make("div", "ls-sec-destination-output");
      const feedback = status();
      let version = 0;
      input.addEventListener("input", () => { version++; output.replaceChildren(); report(feedback, ""); });
      const look = btn("Показать цели", async () => {
        const slug = input.value.trim(), started = ++version;
        output.replaceChildren();
        if (!SLUG.test(slug)) {
          report(feedback, "Укажите 3–64 латинских буквы, цифры, дефис или подчёркивание.", true);
          return;
        }
        look.disabled = true;
        report(feedback, "Загрузка…");
        try {
          const result = await api("/destinations?slug=" + encodeURIComponent(slug));
          if (version !== started) return;
          output.append(info(result.is_active ? "Ссылка включена" : "Ссылка выключена"), info("Срок: " + (result.expires_at || "—")));
          function showTarget(title, url) {
            const item = make("div", "ls-sec-destination");
            item.append(make("strong", "", title), make("code", "", url || "—"));
            output.append(item);
          }
          showTarget("Основная цель", result.destination_url);
          for (const variant of Array.isArray(result.destinations) ? result.destinations : []) {
            showTarget(variant.label || "Вариант", variant.destination_url);
          }
          if (result.destinations_more) output.append(info("Показано до 100 вариантов. Полный список можно проверить в публичном предпросмотре."));
          const link = make("a", "ls-sec-preview-link", "Открыть публичный предпросмотр без перехода");
          // Only a same-origin URL with a locally validated identifier. Destination URLs remain text.
          link.href = "/preview/" + encodeURIComponent(slug) + "/page";
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          output.append(link);
          report(feedback, "Это сохранённые цели, не проверка содержимого внешних страниц.");
        } catch (error) {
          if (version === started) report(feedback, error?.message || "Не удалось получить ссылку.", true);
        } finally { look.disabled = false; }
      });
      input.addEventListener("keydown", e => {
        if (e.key === "Enter" && !look.disabled) { e.preventDefault(); look.click(); }
      });
      card.append(label, look, feedback, output);
      return card;
    }
    async function load() {
      const started = ++loadVersion;
      reload.disabled = true;
      content.replaceChildren();
      report(topStatus, "Загрузка…");
      try {
        const data = await api("");
        if (started !== loadVersion) return;
        content.append(settingsView(data), keyView(data), retentionView(data), destinationView(data));
        report(topStatus, "Данные рабочей области обновлены.");
      } catch (error) {
        if (started === loadVersion) report(topStatus, error?.message || "Не удалось открыть Security Center.", true);
      } finally { if (started === loadVersion) reload.disabled = false; }
    }
    load();
  }
  LinkStudio.register({ id: "security", title: "Security Center", mount });
})();
