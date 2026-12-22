/* ==========================================================================
   CodexSwapper WebView2 UI Logic
   ========================================================================== */

(() => {
  "use strict";

  const AVATAR_TONES = [
    "linear-gradient(145deg, #27272a, #18181b)",
    "linear-gradient(145deg, #2c303a, #181b22)",
    "linear-gradient(145deg, #2e2938, #191621)",
    "linear-gradient(145deg, #273236, #151c1f)",
    "linear-gradient(145deg, #332c28, #1b1715)",
  ];

  const state = {
    view: "accounts", // accounts | limits | backups
    data: null,
    selectedKey: null,
    search: "",
    statusMsg: "Готово",
    statusTone: "", // "" | "ok" | "err"
    limitsLoading: false,
    vpnData: null,
    vpnLoading: false,
    showExitIp: false,
    openMenuKey: null,
    authPollTimer: null,
    toastTimer: null,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function toneFor(seed) {
    let h = 0;
    const s = String(seed || "");
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return AVATAR_TONES[h % AVATAR_TONES.length];
  }

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function setStatus(msg, tone = "", autoClear = false) {
    clearTimeout(state.toastTimer);
    state.statusMsg = msg;
    state.statusTone = tone;
    const el = $("statusText");
    el.textContent = msg;
    el.className = "status-text" + (tone ? " " + tone : "");
    if (autoClear) {
      state.toastTimer = setTimeout(() => {
        updateFooterSelectionText();
      }, 5000);
    }
  }

  function resolveTheme(settings, systemIsDark) {
    const t = (settings && settings.theme) || "dark";
    if (t === "system") return systemIsDark ? "dark" : "light";
    return t;
  }

  function applyTheme(settings, systemIsDark) {
    const eff = resolveTheme(settings, systemIsDark);
    document.documentElement.setAttribute("data-theme", eff);
    const isDark = eff !== "light";
    $("themeIcon").innerHTML = isDark
      ? '<path d="M13.5 9.2A5.75 5.75 0 1 1 6.8 2.5a4.5 4.5 0 0 0 6.7 6.7Z"/>'
      : '<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1"/>';
    if (api()) api().sync_titlebar(isDark);
  }

  function getAccounts() {
    return (state.data && state.data.accounts) || [];
  }

  function getAccount(key) {
    return getAccounts().find((a) => a.key === key) || null;
  }

  function getFilteredAccounts() {
    const q = state.search.trim().toLowerCase();
    const list = getAccounts();
    if (!q) return list;
    return list.filter(
      (a) =>
        (a.name || "").toLowerCase().includes(q) ||
        (a.display_name || "").toLowerCase().includes(q) ||
        (a.email || "").toLowerCase().includes(q) ||
        (a.plan || "").toLowerCase().includes(q)
    );
  }

  function syncState(newState, autoSelectActive = false) {
    state.data = newState;
    applyTheme(newState.settings, newState.system_is_dark);

    // Compact shell class
    $("app").classList.toggle("compact", !!newState.compact);

    // Brand logo stays crisp pure inline SVG (avoid downscaled blurry raster)

    const accounts = newState.accounts || [];
    const valid = new Set(accounts.map((a) => a.key));
    if (autoSelectActive || !valid.has(state.selectedKey)) {
      state.selectedKey = newState.active_key || (accounts[0] ? accounts[0].key : null);
    }

    // Auth banner
    const banner = $("authBanner");
    if (newState.auth_watching) {
      banner.hidden = false;
      $("authBannerText").textContent =
        newState.auth_mode === "cli"
          ? "Ожидаем завершение входа через Codex CLI…"
          : "Открыта страница авторизации ChatGPT. Завершите вход в браузере…";
      startAuthPolling();
    } else {
      banner.hidden = true;
      stopAuthPolling();
    }

    renderSidebar(newState);
    renderCurrentView();
    updateFooterSelectionText();
  }

  function getRemainingPct(win) {
    if (!win) return 0;
    if (typeof win.remaining_percent === "number") {
      return Math.max(0, Math.min(100, Math.round(win.remaining_percent)));
    }
    const used = Number(win.used_percent) || 0;
    return Math.max(0, Math.min(100, Math.round(100 - used)));
  }

  function formatResetMeta(win) {
    if (!win) return "";
    if (win.untouched) return "полное окно";
    if (win.reset_text && win.reset_clock) return `${win.reset_text} · ${win.reset_clock}`;
    return win.reset_text || win.reset_clock || "";
  }

  function renderSidebar(d) {
    $("backupsBadge").textContent = String(d.backups_count || 0);
    const active = d.accounts.find((a) => a.is_active);
    const dot = $("sbDot");
    if (active) {
      dot.className = "status-dot " + (active.status || "ok");
      $("sbName").textContent = active.name;
      const parts = [];
      if (active.usage && active.usage.window_5h) parts.push(`5ч: ${getRemainingPct(active.usage.window_5h)}%`);
      if (active.usage && active.usage.window_7d) parts.push(`7д: ${getRemainingPct(active.usage.window_7d)}%`);
      if (parts.length) {
        $("sbMeta").textContent = `${parts.join(" · ")} ост.`;
      } else if (active.plan) {
        $("sbMeta").textContent = active.plan;
      } else {
        $("sbMeta").textContent = active.saved ? "Сохранён" : "Не сохранён";
      }
    } else {
      dot.className = "status-dot";
      $("sbName").textContent = "Нет активного";
      $("sbMeta").textContent = "Войдите в ChatGPT";
    }

    const n = d.accounts.length;
    const noun = n === 1 ? "профиль" : n >= 2 && n <= 4 ? "профиля" : "профилей";
    $("sbFooter").textContent = `~/.codex · ${n} ${noun}`;
  }

  function updateFooterSelectionText() {
    const sel = getAccount(state.selectedKey);
    const btnSwap = $("btnSwap");
    const btnReset = $("btnResetSel");

    if (!sel) {
      btnSwap.disabled = true;
      btnReset.hidden = true;
      setStatus("Нажмите «Добавить аккаунт» для входа");
      return;
    }

    if (sel.is_active) {
      btnSwap.disabled = true;
      btnReset.hidden = true;
      if (!sel.saved) {
        setStatus("Текущая сессия не сохранена в список", "ok");
      } else if (sel.status === "expired") {
        setStatus(`Токен «${sel.name}» истёк — войдите заново`, "err");
      } else {
        const extra = sel.last_refresh ? ` · синхронизация ${sel.last_refresh.slice(11, 16)}` : "";
        setStatus(`Активен «${sel.name}»${extra}`);
      }
    } else {
      btnSwap.disabled = !sel.saved;
      btnReset.hidden = false;
      setStatus(`Выбран «${sel.name}» — готов к переключению`);
    }
  }

  function avatarHtml(acc) {
    if (acc.avatar_url) {
      return `<div class="avatar"><img src="${acc.avatar_url}" alt=""/></div>`;
    }
    const bg = toneFor(acc.account_id || acc.email || acc.name);
    return `<div class="avatar" style="background:${bg}">${escapeHtml(acc.initials)}</div>`;
  }

  function limitBarHtml(win) {
    if (!win) return "";
    const rem = getRemainingPct(win);
    const used = Math.max(0, Math.min(100, 100 - rem));
    const tone = rem <= 5 ? "exhausted" : rem <= 25 ? "warning" : "ok";
    const meta = formatResetMeta(win);
    const tip = `Осталось ${rem}% · Использовано ${used}%${win.reset_clock ? ` · Сброс: ${win.reset_clock}` : ""}`;
    return `
      <div class="limit-row" title="${escapeHtml(tip)}">
        <span class="limit-label">${escapeHtml(win.label)}</span>
        <div class="limit-track"><div class="limit-fill ${tone}" style="width:${rem}%"></div></div>
        <span class="limit-pct">${rem}%</span>
        <span class="limit-reset">${escapeHtml(meta)}</span>
      </div>`;
  }

  function statusBadgeHtml(acc) {
    if (acc.status === "expired") {
      return `<span class="status-badge expired"><span class="status-dot expired"></span>Токен истёк</span>`;
    }
    if (acc.status === "exhausted") {
      return `<span class="status-badge exhausted"><span class="status-dot exhausted"></span>Лимит 100%</span>`;
    }
    if (acc.is_active) {
      return `<span class="status-badge ok"><span class="status-dot ok"></span>Активен</span>`;
    }
    if (acc.status === "warning") {
      return `<span class="status-badge warning"><span class="status-dot warning"></span>Почти лимит</span>`;
    }
    return "";
  }

  function renderAccountCard(acc) {
    const isSel = acc.key === state.selectedKey;
    const cls = ["account-card"];
    if (acc.is_active) cls.push("is-active");
    if (isSel) cls.push("is-selected");

    const plan = acc.plan ? `<span class="plan-badge">${escapeHtml(acc.plan)}</span>` : "";
    let limitsBlock = "";
    if (acc.usage && (acc.usage.window_5h || acc.usage.window_7d)) {
      limitsBlock = `<div class="limits-stack">${limitBarHtml(acc.usage.window_5h)}${limitBarHtml(acc.usage.window_7d)}</div>`;
    } else if (acc.usage && acc.usage.expired) {
      limitsBlock = `<div class="limit-empty" style="color:var(--err)">Сессия истекла — нажмите «Войти заново»</div>`;
    } else if (acc.usage && acc.usage.ok === false && acc.usage.error) {
      limitsBlock = `<div class="limit-empty">${escapeHtml(acc.usage.error)}</div>`;
    } else if (acc.is_api_key) {
      limitsBlock = `<div class="limit-empty">API-ключ (оплата по токенам)</div>`;
    } else if (state.limitsLoading) {
      limitsBlock = `<div class="limit-empty">Загрузка лимитов…</div>`;
    }

    const subtitle =
      acc.saved && acc.display_name && acc.display_name.toLowerCase() !== acc.name.toLowerCase() && acc.email !== "—"
        ? `${acc.display_name} · ${acc.email}`
        : acc.email;

    const rightItems = [];
    if (acc.status === "expired") {
      rightItems.push(statusBadgeHtml(acc));
      rightItems.push(
        `<button class="btn-secondary btn-sm" data-action="relogin" data-name="${escapeHtml(acc.name)}">Войти заново</button>`
      );
    } else if (acc.is_active) {
      rightItems.push(statusBadgeHtml(acc));
    } else {
      const warnBadge = acc.status === "warning" || acc.status === "exhausted" ? statusBadgeHtml(acc) : "";
      if (warnBadge) rightItems.push(warnBadge);
      if (isSel) {
        rightItems.push(
          `<span class="select-check"><svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.2L5 8.7L9.5 3.5"/></svg></span>`
        );
      }
    }

    if (acc.saved) {
      rightItems.push(
        `<button class="more-btn ${state.openMenuKey === acc.key ? "open" : ""}" data-action="menu" data-key="${escapeHtml(acc.key)}" title="Действия">
          <svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="currentColor"><circle cx="3.5" cy="8" r="1.25"/><circle cx="8" cy="8" r="1.25"/><circle cx="12.5" cy="8" r="1.25"/></svg>
        </button>`
      );
    }

    return `
      <div class="${cls.join(" ")}" data-key="${escapeHtml(acc.key)}">
        ${avatarHtml(acc)}
        <div class="account-body">
          <div class="account-top">
            <span class="account-name">${escapeHtml(acc.name)}</span>
            ${plan}
          </div>
          <div class="account-email">${escapeHtml(subtitle)}</div>
          ${limitsBlock}
        </div>
        <div class="account-right">${rightItems.join("")}</div>
      </div>`;
  }

  function renderCurrentView() {
    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === state.view);
    });

    $("viewAccounts").hidden = state.view !== "accounts";
    $("viewLimits").hidden = state.view !== "limits";
    $("viewBackups").hidden = state.view !== "backups";
    $("viewVpn").hidden = state.view !== "vpn";
    $("searchBox").style.visibility = state.view === "backups" || state.view === "vpn" ? "hidden" : "visible";

    if (state.view === "accounts") {
      $("pageTitle").textContent = "Аккаунты";
      $("pageSubtitle").textContent = "Выберите аккаунт левой кнопкой мыши и нажмите Swap.";
      renderAccountsView();
    } else if (state.view === "limits") {
      $("pageTitle").textContent = "Лимиты";
      $("pageSubtitle").textContent = "Мониторинг 5-часовых и недельных квот Codex CLI.";
      renderLimitsView();
    } else if (state.view === "backups") {
      $("pageTitle").textContent = "Бэкапы";
      $("pageSubtitle").textContent = "Автоматические снимки auth.json перед каждым переключением.";
      renderBackupsView();
    } else {
      $("pageTitle").textContent = "VPN и обход";
      $("pageSubtitle").textContent = "Доступность Codex, статус маршрутизации и конфликтующие процессы.";
      renderVpnView();
      if (!state.vpnData && !state.vpnLoading) runVpnCheck();
    }
  }

  function renderAccountsView() {
    const el = $("viewAccounts");
    const all = getAccounts();
    const filtered = getFilteredAccounts();

    if (all.length === 0) {
      el.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">
            <svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="10" cy="6.5" r="3.25"/>
              <path d="M3.5 16.5c.8-3 3.4-4.75 6.5-4.75s5.7 1.75 6.5 4.75"/>
            </svg>
          </div>
          <div class="empty-title">Пока нет сохранённых аккаунтов</div>
          <div class="empty-desc">Войдите через ChatGPT, чтобы хранить профили, видеть лимиты и переключаться в один клик.</div>
          <button class="btn-primary" id="btnEmptyAdd">Войти в ChatGPT</button>
        </div>`;
      const btn = $("btnEmptyAdd");
      if (btn) btn.addEventListener("click", onAddAccount);
      return;
    }

    const active = filtered.filter((a) => a.is_active);
    const others = filtered.filter((a) => !a.is_active);
    const hasUnsaved = all.some((a) => !a.saved && a.is_active);

    let html = "";
    if (active.length) {
      html += `<div class="account-list">${active.map(renderAccountCard).join("")}</div>`;
    }

    if (others.length) {
      html += `
        <div class="section-head">
          <span class="section-title">Все профили</span>
          <span class="section-count">${others.length}</span>
        </div>
        <div class="account-list">${others.map(renderAccountCard).join("")}</div>`;
    }

    if (filtered.length === 0 && state.search.trim()) {
      html += `<div class="limit-empty" style="padding:28px 6px;text-align:center">Ничего не найдено по запросу «${escapeHtml(state.search)}»</div>`;
    }

    const addTitle = hasUnsaved ? "Сохранить текущий аккаунт" : "Добавить аккаунт";
    const addSub = hasUnsaved
      ? "Сохранить активную сессию в список профилей"
      : "Открыть авторизацию ChatGPT в браузере";

    html += `
      <div class="list-divider"></div>
      <button class="add-row" id="btnAddRow">
        <div class="add-circle">
          <svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M8 3.5v9M3.5 8h9"/></svg>
        </div>
        <div>
          <div class="add-title">${addTitle}</div>
          <div class="add-sub">${addSub}</div>
        </div>
      </button>`;

    el.innerHTML = html;

    el.querySelectorAll(".account-card").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest("[data-action]")) return;
        const key = card.dataset.key;
        state.selectedKey = key;
        renderAccountsView();
        updateFooterSelectionText();
      });
      card.addEventListener("dblclick", (e) => {
        if (e.target.closest("[data-action]")) return;
        const acc = getAccount(card.dataset.key);
        if (acc && !acc.is_active && acc.saved) {
          state.selectedKey = acc.key;
          onSwap();
        }
      });
    });

    el.querySelectorAll('[data-action="menu"]').forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openContextMenu(btn, btn.dataset.key);
      });
    });

    el.querySelectorAll('[data-action="relogin"]').forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        onRelogin(btn.dataset.name);
      });
    });

    const addBtn = $("btnAddRow");
    if (addBtn) addBtn.addEventListener("click", onAddAccount);
  }

  function renderLimitsView() {
    const el = $("viewLimits");
    const list = getFilteredAccounts();
    const rows = list
      .map((a) => {
        const u = a.usage;
        const cell = (w) => {
          if (!w) return `<span class="limit-reset">—</span>`;
          const rem = getRemainingPct(w);
          const used = Math.max(0, Math.min(100, 100 - rem));
          const tone = rem <= 5 ? "exhausted" : rem <= 25 ? "warning" : "ok";
          const meta = formatResetMeta(w);
          return `
            <div class="mini-limit" title="Осталось ${rem}% · Использовано ${used}%">
              <div class="mini-limit-top"><span>${rem}% ост.</span><span style="color:var(--text-muted)">${used}% исп.</span></div>
              <div class="limit-track"><div class="limit-fill ${tone}" style="width:${rem}%"></div></div>
              <div class="limit-reset" style="font-size:10.5px;min-width:0">${escapeHtml(meta)}</div>
            </div>`;
        };
        const actionBtn = a.is_active
          ? statusBadgeHtml(a)
          : a.status === "expired"
          ? `<button class="btn-secondary btn-sm" data-relogin="${escapeHtml(a.name)}">Войти</button>`
          : `<button class="btn-secondary btn-sm" data-swap="${escapeHtml(a.key)}">Swap</button>`;

        return `
          <tr>
            <td>
              <div class="table-acc">
                ${avatarHtml(a)}
                <div>
                  <div class="account-name" style="font-size:13px">${escapeHtml(a.name)}</div>
                  <div class="account-email" style="font-size:11.5px">${escapeHtml(a.plan || a.email)}</div>
                </div>
              </div>
            </td>
            <td>${u && u.window_5h ? cell(u.window_5h) : `<span class="limit-reset">—</span>`}</td>
            <td>${u && u.window_7d ? cell(u.window_7d) : `<span class="limit-reset">—</span>`}</td>
            <td style="text-align:right">${actionBtn}</td>
          </tr>`;
      })
      .join("");

    el.innerHTML = `
      <div class="table-toolbar">
        <span class="table-hint">Данные запрашиваются напрямую из OpenAI только при обновлении (токены остаются локально).</span>
        <button class="btn-secondary btn-sm" id="btnFetchAll">${state.limitsLoading ? "Обновление…" : "Обновить квоты"}</button>
      </div>
      <table class="data-table">
        <thead>
          <tr><th>Аккаунт</th><th>Окно 5ч · осталось</th><th>Окно 7д · осталось</th><th style="text-align:right">Статус</th></tr>
        </thead>
        <tbody>${rows || `<tr><td colspan="4" class="limit-empty" style="padding:20px 10px">Нет данных</td></tr>`}</tbody>
      </table>`;

    const fetchBtn = $("btnFetchAll");
    if (fetchBtn) fetchBtn.addEventListener("click", () => fetchLimits(null));
    el.querySelectorAll("[data-swap]").forEach((b) => {
      b.addEventListener("click", () => {
        state.selectedKey = b.dataset.swap;
        onSwap();
      });
    });
    el.querySelectorAll("[data-relogin]").forEach((b) => {
      b.addEventListener("click", () => onRelogin(b.dataset.relogin));
    });
  }

  async function renderBackupsView() {
    const el = $("viewBackups");
    if (!api()) return;
    const res = await api().get_backups();
    if (state.view !== "backups") return;
    const items = (res && res.backups) || [];
    if (!items.length) {
      el.innerHTML = `<div class="empty-state"><div class="empty-title">Снимков пока нет</div><div class="empty-desc">Бэкап auth.json создаётся автоматически перед каждым переключением аккаунта.</div></div>`;
      return;
    }
    el.innerHTML = items
      .map(
        (b) => `
        <div class="backup-row">
          <div class="backup-main">
            <div class="backup-title">${escapeHtml(b.display_name || b.email)} ${b.plan ? `<span class="plan-badge">${escapeHtml(b.plan)}</span>` : ""}</div>
            <div class="backup-meta">${escapeHtml(b.time)} · ${escapeHtml(b.email)} · ${b.size_kb} КБ</div>
          </div>
          <button class="btn-secondary btn-sm" data-restore="${escapeHtml(b.filename)}">Восстановить</button>
        </div>`
      )
      .join("");

    el.querySelectorAll("[data-restore]").forEach((btn) => {
      btn.addEventListener("click", () => confirmRestore(btn.dataset.restore));
    });
  }

  // -----------------------------------------------------------------------
  // VPN & Bypass View
  // -----------------------------------------------------------------------
  function maskIp(ip) {
    if (!ip) return "Не определён";
    if (ip.includes(":")) return ip.split(":").slice(0, 2).join(":") + ":••••";
    const parts = ip.split(".");
    if (parts.length === 4) return `${parts[0]}.${parts[1]}.•.•`;
    return "•••";
  }

  async function runVpnCheck() {
    if (!api() || state.vpnLoading) return;
    state.vpnLoading = true;
    $("btnRefresh").classList.add("spinning");
    if (state.view === "vpn") renderVpnView();
    try {
      const res = await api().check_vpn();
      if (res && res.ok) {
        state.vpnData = res;
        const dot = $("vpnNavDot");
        if (dot) dot.className = "nav-dot " + (res.status || "");
      }
    } catch {
      setStatus("Ошибка диагностики сети", "err", true);
    } finally {
      state.vpnLoading = false;
      $("btnRefresh").classList.remove("spinning");
      if (state.view === "vpn") renderVpnView();
    }
  }

  function renderVpnView() {
    const el = $("viewVpn");
    const v = state.vpnData;

    if (!v) {
      el.innerHTML = `
        <div class="vpn-verdict">
          <div class="vpn-verdict-main">
            <span class="spinner" style="margin-top:4px"></span>
            <div>
              <div class="vpn-verdict-title">Проверяем доступ к Codex и состояние сети…</div>
              <div class="vpn-verdict-desc">Опрашиваем chatgpt.com, auth.openai.com, api.openai.com, адаптеры и запущенные процессы.</div>
            </div>
          </div>
        </div>`;
      return;
    }

    const adapterText = v.adapters && v.adapters.length ? v.adapters.join(", ") : "Не обнаружен";
    const adapterSub = v.vpn_active && v.vpn_active.length
      ? v.vpn_active.map((p) => p.title).slice(0, 2).join(", ")
      : (v.warp === "on" ? "Cloudflare WARP активен" : "Нет активного TUN/VPN-интерфейса");

    const proxyText = v.proxy && v.proxy.enabled ? v.proxy.server : "Выключен";
    const proxySub = v.proxy && v.proxy.enabled ? `Источник: ${v.proxy.source}` : "Системный прокси не задан";

    const bypassText = v.bypass_active && v.bypass_active.length
      ? v.bypass_active.map((b) => b.title).join(", ")
      : "Не запущен";
    const bypassSub = v.bypass_active && v.bypass_active.length
      ? v.bypass_active.map((b) => b.name).join(", ")
      : "DPI-обходчики (zapret / ByeDPI) не найдены";

    const locText = v.country ? `${v.country} · ${state.showExitIp ? (v.exit_ip || "—") : maskIp(v.exit_ip)}` : "Не определена";
    const locSub = v.avg_latency_ms != null ? `Средняя задержка: ${v.avg_latency_ms} мс` : "Нет ответа от trace";

    const endpointRows = (v.endpoints || []).map((ep) => {
      const dotCls = ep.blocked || !ep.reachable ? "expired" : (ep.latency_ms > 1500 ? "warning" : "ok");
      const rightTxt = ep.reachable
        ? `${ep.latency_ms ?? "—"} мс${ep.status_code ? " · HTTP " + ep.status_code : ""}`
        : (ep.error || "Недоступен");
      return `
        <div class="endpoint-row">
          <div class="endpoint-left">
            <span class="status-dot ${dotCls}"></span>
            <div>
              <div class="endpoint-host">${escapeHtml(ep.label)}</div>
              <div class="endpoint-purpose">${escapeHtml(ep.purpose)}</div>
            </div>
          </div>
          <div class="endpoint-right" style="${!ep.reachable ? "color:var(--err)" : ""}">${escapeHtml(rightTxt)}</div>
        </div>`;
    }).join("");

    // Append active Codex API check row
    const apiDot = v.codex_api.ok === true ? "ok" : (v.codex_api.ok === false ? "expired" : "");
    const apiRow = `
      <div class="endpoint-row">
        <div class="endpoint-left">
          <span class="status-dot ${apiDot}"></span>
          <div>
            <div class="endpoint-host">Codex Usage API</div>
            <div class="endpoint-purpose">Проверка доступа с текущим токеном auth.json</div>
          </div>
        </div>
        <div class="endpoint-right" style="${v.codex_api.ok === false ? "color:var(--err)" : ""}">${escapeHtml(v.codex_api.note)}</div>
      </div>`;

    let conflictsHtml = "";
    if (v.conflicts && v.conflicts.length) {
      conflictsHtml = `<div class="conflict-list">` + v.conflicts.map((c) => `
        <div class="conflict-row">
          <div style="min-width:0">
            <div class="conflict-name">${escapeHtml(c.title)}<span class="conflict-code">${escapeHtml(c.name)}</span></div>
            <div class="conflict-reason">${escapeHtml(c.reason)}</div>
          </div>
          <button class="btn-secondary btn-sm" data-kill="${escapeHtml(c.name)}">Завершить</button>
        </div>`).join("") + `</div>`;
    } else {
      conflictsHtml = `
        <div class="vpn-ok-note">
          <span class="status-dot ok"></span>
          <span>Конфликтующих процессов не обнаружено.</span>
        </div>`;
    }

    const tipsHtml = (v.tips || []).map((t) => `<div class="vpn-tip">• ${escapeHtml(t)}</div>`).join("");

    el.innerHTML = `
      <div class="vpn-verdict ${escapeHtml(v.status)}">
        <div class="vpn-verdict-main">
          <span class="vpn-verdict-dot"></span>
          <div>
            <div class="vpn-verdict-title">${escapeHtml(v.title)}</div>
            <div class="vpn-verdict-desc">${escapeHtml(v.detail)}</div>
            <div class="vpn-verdict-meta">Последняя проверка: ${escapeHtml(v.checked_at)}</div>
          </div>
        </div>
        <button class="btn-secondary btn-sm" id="btnRecheckVpn">${state.vpnLoading ? "Проверка…" : "Проверить"}</button>
      </div>

      <div class="section-head"><span class="section-title">Состояние сети и обхода</span></div>
      <div class="vpn-grid">
        <div class="vpn-stat">
          <div class="vpn-stat-label">VPN-адаптер</div>
          <div class="vpn-stat-val">${escapeHtml(adapterText)}</div>
          <div class="vpn-stat-sub">${escapeHtml(adapterSub)}</div>
        </div>
        <div class="vpn-stat">
          <div class="vpn-stat-label">Локация / IP ${v.exit_ip ? `<span class="ip-toggle" id="btnToggleIp">${state.showExitIp ? "скрыть" : "показать"}</span>` : ""}</div>
          <div class="vpn-stat-val">${escapeHtml(locText)}</div>
          <div class="vpn-stat-sub">${escapeHtml(locSub)}</div>
        </div>
        <div class="vpn-stat">
          <div class="vpn-stat-label">Системный прокси</div>
          <div class="vpn-stat-val">${escapeHtml(proxyText)}</div>
          <div class="vpn-stat-sub">${escapeHtml(proxySub)}</div>
        </div>
        <div class="vpn-stat">
          <div class="vpn-stat-label">Обход блокировок</div>
          <div class="vpn-stat-val">${escapeHtml(bypassText)}</div>
          <div class="vpn-stat-sub">${escapeHtml(bypassSub)}</div>
        </div>
      </div>

      <div class="section-head"><span class="section-title">Доступность узлов OpenAI</span></div>
      <div class="endpoint-list">${endpointRows}${apiRow}</div>

      <div class="section-head">
        <span class="section-title">Процессы, которые могут мешать VPN</span>
        ${v.conflicts && v.conflicts.length ? `<span class="section-count">${v.conflicts.length}</span>` : ""}
      </div>
      ${conflictsHtml}

      <div class="section-head"><span class="section-title">Быстрые действия и советы</span></div>
      <div class="vpn-actions-row" style="margin-bottom:10px">
        <button class="btn-secondary btn-sm" id="btnFlushDns">Сбросить DNS</button>
        <button class="btn-secondary btn-sm" id="btnOpenProxy">Настройки прокси</button>
        <button class="btn-secondary btn-sm" id="btnOpenAdapters">Сетевые адаптеры</button>
      </div>
      <div class="vpn-tips">${tipsHtml}</div>`;

    const recheck = $("btnRecheckVpn");
    if (recheck) recheck.onclick = runVpnCheck;
    const toggleIp = $("btnToggleIp");
    if (toggleIp) toggleIp.onclick = () => { state.showExitIp = !state.showExitIp; renderVpnView(); };
    const flushBtn = $("btnFlushDns");
    if (flushBtn) flushBtn.onclick = async () => {
      const r = await api().flush_dns();
      setStatus(r.ok ? r.message : r.error, r.ok ? "ok" : "err", true);
    };
    const proxyBtn = $("btnOpenProxy");
    if (proxyBtn) proxyBtn.onclick = () => api().open_system_network("proxy");
    const adapBtn = $("btnOpenAdapters");
    if (adapBtn) adapBtn.onclick = () => api().open_system_network("adapters");
    el.querySelectorAll("[data-kill]").forEach((btn) => {
      btn.onclick = () => confirmKillProcess(btn.dataset.kill);
    });
  }

  function confirmKillProcess(procName) {
    showModal(
      `
      <div class="modal-head">
        <span class="modal-title">Завершить ${escapeHtml(procName)}?</span>
        <button class="icon-btn" id="mClose" aria-label="Закрыть"><svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button>
      </div>
      <div class="modal-body">
        <p class="modal-desc">Процесс будет принудительно закрыт (<code>taskkill /F</code>), после чего мы заново проверим доступ к Codex.</p>
      </div>
      <div class="modal-foot">
        <button class="btn-secondary" id="mCancel">Отмена</button>
        <button class="btn-danger" id="mOk">Завершить</button>
      </div>`,
      () => {
        $("mClose").onclick = closeModal;
        $("mCancel").onclick = closeModal;
        $("mOk").onclick = async () => {
          closeModal();
          const res = await api().kill_process(procName);
          setStatus(res.ok ? res.message : res.error, res.ok ? "ok" : "err", true);
          setTimeout(runVpnCheck, 600);
        };
      }
    );
  }

  // -----------------------------------------------------------------------
  // Context Menu
  // -----------------------------------------------------------------------
  function closeMenu() {
    state.openMenuKey = null;
    $("contextMenu").hidden = true;
    document.querySelectorAll(".more-btn.open").forEach((b) => b.classList.remove("open"));
  }

  function openContextMenu(anchorBtn, key) {
    const acc = getAccount(key);
    if (!acc) return;
    if (state.openMenuKey === key) {
      closeMenu();
      return;
    }
    state.openMenuKey = key;
    const menu = $("contextMenu");
    menu.innerHTML = `
      <button class="dd-item" data-cmd="limits">Обновить лимиты</button>
      <button class="dd-item" data-cmd="rename">Переименовать…</button>
      <button class="dd-item" data-cmd="relogin">Войти заново…</button>
      <div class="dd-sep"></div>
      <button class="dd-item danger" data-cmd="delete" ${acc.is_active ? 'disabled title="Сначала переключитесь на другой аккаунт"' : ""}>Удалить профиль</button>`;

    const rect = anchorBtn.getBoundingClientRect();
    menu.hidden = false;
    const mw = 180;
    const left = Math.min(window.innerWidth - mw - 12, Math.max(12, rect.right - mw));
    const top = Math.min(window.innerHeight - 170, rect.bottom + 4);
    menu.style.left = left + "px";
    menu.style.top = top + "px";
    anchorBtn.classList.add("open");

    menu.querySelectorAll(".dd-item").forEach((item) => {
      item.addEventListener("click", (e) => {
        e.stopPropagation();
        const cmd = item.dataset.cmd;
        closeMenu();
        if (cmd === "limits") fetchLimits(acc.key);
        else if (cmd === "rename") openRenameModal(acc);
        else if (cmd === "relogin") onRelogin(acc.name);
        else if (cmd === "delete") openDeleteModal(acc);
      });
    });
  }

  // -----------------------------------------------------------------------
  // Modals
  // -----------------------------------------------------------------------
  function closeModal() {
    $("modalBackdrop").hidden = true;
    $("modalBox").innerHTML = "";
  }

  function showModal(html, onReady) {
    $("modalBox").innerHTML = html;
    $("modalBackdrop").hidden = false;
    if (onReady) onReady();
  }

  function openSaveModal(suggested = "account") {
    showModal(
      `
      <div class="modal-head">
        <span class="modal-title">Сохранить текущий аккаунт</span>
        <button class="icon-btn" id="mClose" aria-label="Закрыть"><svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button>
      </div>
      <div class="modal-body">
        <label class="field-label" for="mNameInput">Имя профиля</label>
        <input class="text-input" id="mNameInput" type="text" value="${escapeHtml(suggested)}" autocomplete="off" />
        <div class="field-error" id="mError"></div>
      </div>
      <div class="modal-foot">
        <button class="btn-secondary" id="mCancel">Отмена</button>
        <button class="btn-primary" id="mOk">Сохранить</button>
      </div>`,
      () => {
        const input = $("mNameInput");
        input.focus();
        input.select();
        const submit = async () => {
          const res = await api().save_current_profile(input.value);
          if (!res.ok) {
            $("mError").textContent = res.error || "Ошибка сохранения";
            return;
          }
          closeModal();
          syncState(res.state, true);
          setStatus(res.message, "ok", true);
          if (state.data.settings.auto_fetch_limits) fetchLimits(state.selectedKey);
        };
        $("mClose").onclick = closeModal;
        $("mCancel").onclick = closeModal;
        $("mOk").onclick = submit;
        input.onkeydown = (e) => {
          if (e.key === "Enter") submit();
        };
      }
    );
  }

  function openRenameModal(acc) {
    showModal(
      `
      <div class="modal-head">
        <span class="modal-title">Переименовать профиль</span>
        <button class="icon-btn" id="mClose" aria-label="Закрыть"><svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button>
      </div>
      <div class="modal-body">
        <label class="field-label" for="mNameInput">Новое имя</label>
        <input class="text-input" id="mNameInput" type="text" value="${escapeHtml(acc.name)}" autocomplete="off" />
        <div class="field-error" id="mError"></div>
      </div>
      <div class="modal-foot">
        <button class="btn-secondary" id="mCancel">Отмена</button>
        <button class="btn-primary" id="mOk">Сохранить</button>
      </div>`,
      () => {
        const input = $("mNameInput");
        input.focus();
        input.select();
        const submit = async () => {
          const res = await api().rename_profile(acc.name, input.value);
          if (!res.ok) {
            $("mError").textContent = res.error || "Ошибка";
            return;
          }
          closeModal();
          syncState(res.state, true);
          setStatus(res.message, "ok", true);
        };
        $("mClose").onclick = closeModal;
        $("mCancel").onclick = closeModal;
        $("mOk").onclick = submit;
        input.onkeydown = (e) => {
          if (e.key === "Enter") submit();
        };
      }
    );
  }

  function openDeleteModal(acc) {
    showModal(
      `
      <div class="modal-head">
        <span class="modal-title">Удалить профиль «${escapeHtml(acc.name)}»?</span>
        <button class="icon-btn" id="mClose" aria-label="Закрыть"><svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button>
      </div>
      <div class="modal-body">
        <p class="modal-desc">Сохранённый снимок учётных данных будет удалён. Активный <code>auth.json</code> и другие профили не затронутся.</p>
      </div>
      <div class="modal-foot">
        <button class="btn-secondary" id="mCancel">Отмена</button>
        <button class="btn-danger" id="mOk">Удалить</button>
      </div>`,
      () => {
        $("mClose").onclick = closeModal;
        $("mCancel").onclick = closeModal;
        $("mOk").onclick = async () => {
          const res = await api().delete_profile(acc.name);
          closeModal();
          if (!res.ok) {
            setStatus(res.error || "Ошибка удаления", "err", true);
            return;
          }
          syncState(res.state, true);
          setStatus(res.message, "", true);
        };
      }
    );
  }

  function confirmRestore(filename) {
    showModal(
      `
      <div class="modal-head">
        <span class="modal-title">Восстановить бэкап?</span>
        <button class="icon-btn" id="mClose" aria-label="Закрыть"><svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button>
      </div>
      <div class="modal-body">
        <p class="modal-desc">Текущий <code>auth.json</code> будет предварительно сохранён в новый снимок, затем заменён выбранной копией.</p>
      </div>
      <div class="modal-foot">
        <button class="btn-secondary" id="mCancel">Отмена</button>
        <button class="btn-primary" id="mOk">Восстановить</button>
      </div>`,
      () => {
        $("mClose").onclick = closeModal;
        $("mCancel").onclick = closeModal;
        $("mOk").onclick = async () => {
          const res = await api().restore_backup(filename);
          closeModal();
          if (!res.ok) {
            setStatus(res.error || "Ошибка", "err", true);
            return;
          }
          syncState(res.state, true);
          setStatus(res.message, "ok", true);
        };
      }
    );
  }

  function openSettingsModal() {
    const s = (state.data && state.data.settings) || { theme: "dark", auto_sync: true, auto_fetch_limits: true };
    const themes = [
      ["dark", "Тёмная"],
      ["light", "Светлая"],
      ["oled", "OLED"],
      ["system", "Системная"],
    ];
    showModal(
      `
      <div class="modal-head">
        <span class="modal-title">Настройки</span>
        <button class="icon-btn" id="mClose" aria-label="Закрыть"><svg class="ico" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg></button>
      </div>
      <div class="modal-body">
        <div>
          <span class="field-label">Тема оформления</span>
          <div class="segmented" id="themeSeg">
            ${themes.map(([v, label]) => `<button class="seg-btn ${s.theme === v ? "active" : ""}" data-theme-val="${v}">${label}</button>`).join("")}
          </div>
        </div>
        <div class="setting-row">
          <div>
            <div class="setting-title">Автосинхронизация токена</div>
            <div class="setting-desc">Сохранять свежий refresh-токен в профиль перед Swap</div>
          </div>
          <button class="switch ${s.auto_sync ? "on" : ""}" id="swSync"></button>
        </div>
        <div class="setting-row">
          <div>
            <div class="setting-title">Загружать лимиты при запуске</div>
            <div class="setting-desc">Автоматически проверять 5ч/7д квоты после старта</div>
          </div>
          <button class="switch ${s.auto_fetch_limits ? "on" : ""}" id="swLimits"></button>
        </div>
        <div>
          <span class="field-label">Директория CODEX_HOME</span>
          <div class="path-pill">${escapeHtml(state.data.codex_home)}</div>
          <div style="display:flex;gap:8px;margin-top:8px">
            <button class="btn-secondary btn-sm" id="btnOpenCodex">Открыть .codex</button>
            <button class="btn-secondary btn-sm" id="btnOpenProfiles">Открыть профили</button>
          </div>
        </div>
      </div>
      <div class="modal-foot">
        <button class="btn-primary" id="mOk">Готово</button>
      </div>`,
      () => {
        $("mClose").onclick = closeModal;
        $("mOk").onclick = closeModal;
        document.querySelectorAll("[data-theme-val]").forEach((btn) => {
          btn.onclick = async () => {
            document.querySelectorAll("[data-theme-val]").forEach((b) => b.classList.remove("active"));
            btn.classList.add("active");
            const res = await api().update_settings({ theme: btn.dataset.themeVal });
            state.data.settings = res.settings;
            state.data.system_is_dark = res.system_is_dark;
            applyTheme(res.settings, res.system_is_dark);
          };
        });
        $("swSync").onclick = async () => {
          const next = !$("swSync").classList.contains("on");
          $("swSync").classList.toggle("on", next);
          const res = await api().update_settings({ auto_sync: next });
          state.data.settings = res.settings;
        };
        $("swLimits").onclick = async () => {
          const next = !$("swLimits").classList.contains("on");
          $("swLimits").classList.toggle("on", next);
          const res = await api().update_settings({ auto_fetch_limits: next });
          state.data.settings = res.settings;
        };
        $("btnOpenCodex").onclick = () => api().open_folder("codex");
        $("btnOpenProfiles").onclick = () => api().open_folder("profiles");
      }
    );
  }

  // -----------------------------------------------------------------------
  // Actions
  // -----------------------------------------------------------------------
  async function onSwap() {
    const sel = getAccount(state.selectedKey);
    if (!sel || sel.is_active || !sel.saved || !api()) return;
    const res = await api().swap_account(sel.key);
    if (!res.ok) {
      setStatus(res.error || "Ошибка переключения", "err", true);
      return;
    }
    syncState(res.state, true);
    setStatus(res.message, "ok", true);
  }

  async function onAddAccount() {
    if (!api()) return;
    const res = await api().add_account();
    if (!res.ok) {
      setStatus(res.error || "Ошибка", "err", true);
      return;
    }
    if (res.action === "prompt_save") {
      openSaveModal(res.suggested || "account");
    } else if (res.action === "auth_started") {
      syncState(res.state, false);
      setStatus(
        res.mode === "cli"
          ? "Открываем авторизацию ChatGPT через Codex CLI…"
          : "Открыта авторизация ChatGPT в браузере",
        "ok"
      );
    }
  }

  async function onRelogin(name) {
    if (!api()) return;
    const res = await api().relogin_account(name);
    if (res.ok) syncState(res.state, false);
  }

  async function fetchLimits(targetKey = null) {
    if (!api() || state.limitsLoading) return;
    state.limitsLoading = true;
    $("btnRefresh").classList.add("spinning");
    renderCurrentView();
    try {
      const res = await api().fetch_limits(targetKey);
      if (res && res.state) {
        state.limitsLoading = false;
        syncState(res.state, false);
        if (res.updated > 0) {
          setStatus("Лимиты обновлены", "ok", true);
        } else if (res.targets_count === 0) {
          setStatus("Нет OAuth-профилей для проверки лимитов", "", true);
        } else {
          setStatus("Не удалось обновить лимиты — проверьте сеть или VPN", "err", true);
        }
      }
    } catch {
      setStatus("Не удалось обновить лимиты", "err", true);
    } finally {
      state.limitsLoading = false;
      $("btnRefresh").classList.remove("spinning");
      renderCurrentView();
    }
  }

  function startAuthPolling() {
    if (state.authPollTimer) return;
    state.authPollTimer = setInterval(async () => {
      if (!api()) return;
      const res = await api().poll_auth_update();
      if (!res.watching) stopAuthPolling();
      if (res.changed && res.state) {
        syncState(res.state, true);
        if (res.updated_profile) {
          setStatus(`Профиль «${res.updated_profile}» обновлён.`, "ok", true);
        } else if (res.prompt_save) {
          const active = res.state.accounts.find((a) => a.is_active);
          const sug =
            active && active.email && active.email.includes("@")
              ? active.email.split("@")[0].replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^[.-]+|[.-]+$/g, "") || "account"
              : "account";
          openSaveModal(sug);
        }
      }
    }, 2000);
  }

  function stopAuthPolling() {
    if (state.authPollTimer) {
      clearInterval(state.authPollTimer);
      state.authPollTimer = null;
    }
  }

  // -----------------------------------------------------------------------
  // Event Wiring & Keyboard Shortcuts
  // -----------------------------------------------------------------------
  function wireEvents() {
    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view;
        renderCurrentView();
      });
    });

    $("btnSettings").addEventListener("click", openSettingsModal);
    $("btnCompact").addEventListener("click", async () => {
      const res = await api().toggle_compact();
      state.data.compact = res.compact;
      $("app").classList.toggle("compact", res.compact);
    });
    $("btnExpand").addEventListener("click", async () => {
      const res = await api().toggle_compact();
      state.data.compact = res.compact;
      $("app").classList.toggle("compact", res.compact);
    });

    $("btnThemeQuick").addEventListener("click", async () => {
      if (!api() || !state.data) return;
      const cur = resolveTheme(state.data.settings, state.data.system_is_dark);
      const next = cur === "light" ? "dark" : "light";
      const res = await api().update_settings({ theme: next });
      state.data.settings = res.settings;
      state.data.system_is_dark = res.system_is_dark;
      applyTheme(res.settings, res.system_is_dark);
    });

    $("btnRefresh").addEventListener("click", async () => {
      if (!api()) return;
      if (state.view === "vpn") {
        runVpnCheck();
        return;
      }
      const fresh = await api().get_state();
      syncState(fresh, false);
      fetchLimits(null);
    });

    $("btnSwap").addEventListener("click", onSwap);
    $("btnResetSel").addEventListener("click", () => {
      if (state.data && state.data.active_key) {
        state.selectedKey = state.data.active_key;
        renderCurrentView();
        updateFooterSelectionText();
      }
    });

    $("btnCancelAuth").addEventListener("click", async () => {
      const res = await api().cancel_auth_watch();
      if (res && res.state) syncState(res.state, false);
    });

    $("searchInput").addEventListener("input", (e) => {
      state.search = e.target.value;
      renderCurrentView();
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#contextMenu") && !e.target.closest('[data-action="menu"]')) {
        closeMenu();
      }
    });

    $("modalBackdrop").addEventListener("click", (e) => {
      if (e.target === $("modalBackdrop")) closeModal();
    });

    document.addEventListener("keydown", (e) => {
      const modalOpen = !$("modalBackdrop").hidden;
      if (e.key === "Escape") {
        if (modalOpen) {
          closeModal();
        } else if (state.openMenuKey) {
          closeMenu();
        } else if (state.data && state.data.active_key) {
          state.selectedKey = state.data.active_key;
          renderCurrentView();
          updateFooterSelectionText();
        }
        return;
      }
      if (modalOpen) return;

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (state.view === "backups" || state.view === "vpn") {
          state.view = "accounts";
          renderCurrentView();
        }
        $("searchInput").focus();
        $("searchInput").select();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r") {
        e.preventDefault();
        $("btnRefresh").click();
        return;
      }

      if (document.activeElement === $("searchInput")) return;

      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        const list = getFilteredAccounts();
        if (!list.length) return;
        e.preventDefault();
        const idx = list.findIndex((a) => a.key === state.selectedKey);
        const nextIdx =
          e.key === "ArrowDown"
            ? (idx + 1) % list.length
            : (idx - 1 + list.length) % list.length;
        state.selectedKey = list[nextIdx].key;
        renderCurrentView();
        updateFooterSelectionText();
        return;
      }
      if (e.key === "Enter") {
        const sel = getAccount(state.selectedKey);
        if (sel && !sel.is_active && sel.saved) {
          e.preventDefault();
          onSwap();
        }
      }
    });
  }

  async function init() {
    wireEvents();
    if (!api()) {
      setStatus("Инициализация моста…");
      return;
    }
    const initial = await api().get_state();
    syncState(initial, true);
    if (initial.settings && initial.settings.auto_fetch_limits && initial.accounts.length > 0) {
      fetchLimits(null);
    }
  }

  if (window.pywebview && window.pywebview.api) {
    init();
  } else {
    window.addEventListener("pywebviewready", init);
  }
})();
