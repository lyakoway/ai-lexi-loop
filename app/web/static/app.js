// Lexi Loop web client: views, DOM and calls to /api/v1.
//
// Rules this file follows (a Python test keeps them so): text that comes
// from the API or from the user is rendered with textContent, never as
// HTML; the token lives in browser storage and travels only in the
// Authorization header, to this same origin. Everything with a rule to
// get wrong is in core.js.

import {
  ApiError,
  LessonSession,
  ONBOARDING_DEFAULTS,
  ReviewSession,
  TOKEN_KEY,
  TOKEN_MODE_KEY,
  TOKEN_MODES,
  apiErrorMessage,
  browserTimeZone,
  buildProfilePayload,
  changedFields,
  cleanToken,
  formatDateTime,
  formatTime,
  greeting,
  isSlotOpen,
  nextReviewLabel,
  nextSlotText,
  parseHashToken,
  profileToDraft,
  recentDayKeys,
  scheduleState,
} from "./core.js";

const API = "/api/v1";
const ACTIVITY_DAYS = 30;
/** The <select> value that reveals the free-form time zone input. */
const CUSTOM_ZONE = "__custom__";

/** Each settings section sends only the fields it owns. */
const LEARNING_FIELDS = [
  "target_language",
  "level",
  "learning_goal",
  "topics",
  "preferred_accent",
  "daily_study_minutes",
  "new_items_per_day",
];
const SCHEDULE_FIELDS = ["lesson_time", "review_time", "timezone"];

// The API names three reasons; it cannot tell "this language has nothing
// yet" from "nothing for these topics" — so the texts promise nothing.
const LESSON_UNAVAILABLE = {
  no_expressions_for_topics:
    "По вашим темам в словаре пока нет выражений — словарь небольшой и постоянно растёт. Можно выбрать другие темы или уровень в настройках, другой язык на главной — или заглянуть позже.",
  no_expressions_for_level: (level) =>
    `Для уровня ${level} по выбранным темам выражений пока нет. Можно изменить уровень или темы в настройках, выбрать другой язык на главной — или заглянуть позже.`,
  all_served:
    "Новые выражения закончились — вы видели всё, что подходит под ваши настройки. Возвращайтесь, когда словарь пополнится, или измените темы и уровень.",
};

const MESSENGER_NOTE = {
  linked:
    "Урок и повторение приходят в Telegram по командам /lesson и /review. Автоматическая отправка по расписанию в этой версии ещё не включена; расписание уже использует сайт — главная страница подсказывает, когда пора заниматься.",
  unlinked:
    "Этот аккаунт вошёл по токену без привязки к Telegram. Чтобы заниматься в боте и на сайте под одним аккаунтом, откройте сайт по ссылке из бота — команда /web.",
};

const root = document.querySelector("#app");
const toastRegion = document.querySelector("#toasts");

const state = {
  token: null,
  mode: null,
  options: null,
  profile: null,
  overview: null,
  progress: null,
  account: null,
  /** The profile form values of a first setup that is still in progress. */
  draft: null,
  /** The lesson or review in progress (warns before leaving the page). */
  session: null,
  /** View sequence: a result that arrives after the view changed is dropped. */
  seq: 0,
  /** Keyboard shortcuts of the current view (key → action). */
  keys: new Map(),
};

// ---------------------------------------------------------------------------
// Token storage
// ---------------------------------------------------------------------------

function storage() {
  try {
    return window.localStorage;
  } catch (error) {
    return null;
  }
}

function saveToken(token, mode) {
  try {
    const store = storage();
    store?.setItem(TOKEN_KEY, token);
    store?.setItem(TOKEN_MODE_KEY, mode);
  } catch (error) {
    // Storage is blocked or full: the token stays in memory for this page.
  }
}

function readToken() {
  const empty = { token: null, mode: null };
  try {
    const store = storage();
    const token = cleanToken(store?.getItem(TOKEN_KEY));
    if (!token) return empty;
    const mode =
      store?.getItem(TOKEN_MODE_KEY) === TOKEN_MODES.WEB ? TOKEN_MODES.WEB : TOKEN_MODES.API;
    return { token, mode };
  } catch (error) {
    return empty;
  }
}

function clearToken() {
  try {
    const store = storage();
    store?.removeItem(TOKEN_KEY);
    store?.removeItem(TOKEN_MODE_KEY);
  } catch (error) {
    // Nothing stored: already signed out.
  }
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

/** One request to the API; never retried (building a lesson is not idempotent). */
async function api(path, { method = "GET", body, token = state.token } = {}) {
  if (!token) throw new ApiError(401);
  const headers = { Authorization: `Bearer ${token}`, Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(`${API}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (error) {
    throw new ApiError(0, error instanceof Error ? error.message : String(error), "network");
  }
  if (response.status === 204) return null;
  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch (error) {
      payload = null;
    }
  }
  if (!response.ok) throw new ApiError(response.status, payload?.detail ?? "", "http");
  return payload;
}

function optionLabel(kind, value) {
  const options = state.options?.[kind] ?? [];
  return options.find((option) => option.value === value)?.label ?? String(value ?? "");
}

// ---------------------------------------------------------------------------
// DOM helpers
// ---------------------------------------------------------------------------

/** Build one element. Children may be nodes, strings, arrays, null, false. */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "class") node.className = value;
    else if (name === "text") node.textContent = value;
    else if (name.startsWith("on") && typeof value === "function") {
      node.addEventListener(name.slice(2).toLowerCase(), value);
    } else {
      node.setAttribute(name, value === true ? "" : String(value));
    }
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

const isMissing = (error) => error instanceof ApiError && error.status === 404;

function button(kind, label, onClick) {
  return el("button", { class: `btn btn--${kind}`, type: "button", onclick: onClick }, label);
}

function primaryButton(label, onClick) {
  return el(
    "button",
    { class: "btn btn--primary btn--wide", type: "button", onclick: onClick },
    label,
  );
}

/** Run the action with the control disabled, so a double press sends once. */
function guarded(node, action) {
  if (node.disabled) return;
  node.disabled = true;
  node.classList.add("is-busy");
  action().finally(() => {
    node.disabled = false;
    node.classList.remove("is-busy");
  });
}

function toast(message, kind = "info") {
  if (!toastRegion) return;
  const node = el("div", {
    class: `toast toast--${kind}`,
    role: kind === "error" ? "alert" : "status",
    text: message,
  });
  toastRegion.append(node);
  window.setTimeout(() => {
    node.classList.add("toast--leaving");
    window.setTimeout(() => node.remove(), 300);
  }, kind === "error" ? 7000 : 4200);
}

// ---------------------------------------------------------------------------
// View plumbing
// ---------------------------------------------------------------------------

function beginView() {
  state.seq += 1;
  state.keys = new Map();
  return state.seq;
}

const stale = (seq) => seq !== state.seq;

function mount(...children) {
  window.scrollTo(0, 0);
  root.replaceChildren(...children.filter(Boolean));
  root.querySelector("[data-autofocus]")?.focus({ preventScroll: true });
}

/** Explain a failure; true when the session turned out to be expired. */
function reportError(error, fallback) {
  if (error instanceof ApiError && error.status === 401) {
    expireSession();
    return true;
  }
  toast(apiErrorMessage(error, fallback, state.options?.field_labels), "error");
  return false;
}

function resetAccount() {
  clearToken();
  state.token = null;
  state.mode = null;
  state.profile = null;
  state.overview = null;
  state.progress = null;
  state.account = null;
  state.draft = null;
  state.session = null;
}

function expireSession() {
  if (!state.token) return;
  resetAccount();
  mount(loginView("Ссылка для входа больше не действует. Получите новую — команда /web в боте."));
}

/** Space / Enter press these buttons while the focus is outside form controls. */
function bindSpaceAndEnter(...nodes) {
  for (const node of nodes) {
    state.keys.set("Space", () => node.click());
    state.keys.set("Enter", () => node.click());
  }
}

// ---------------------------------------------------------------------------
// Shared layout
// ---------------------------------------------------------------------------

function layout(tab, ...children) {
  const tabButton = (name, label, target) =>
    el(
      "button",
      {
        class: `tab${tab === name ? " tab--active" : ""}`,
        type: "button",
        "aria-current": tab === name ? "page" : undefined,
        onclick: target,
      },
      label,
    );
  return el(
    "div",
    { class: "shell" },
    el(
      "header",
      { class: "topbar" },
      el("span", { class: "brand", text: "Lexi Loop" }),
      el(
        "nav",
        { class: "tabs", "aria-label": "Разделы" },
        tabButton("home", "Главная", () => showDashboard()),
        tabButton("settings", "Настройки", () => showSettings()),
      ),
      el(
        "div",
        { class: "topbar__right" },
        state.profile
          ? el("span", { class: "badge", text: optionLabel("languages", state.profile.target_language) })
          : null,
        button("ghost", "Выйти", () => logout()),
      ),
    ),
    el("main", { class: "page" }, ...children),
  );
}

function bareShell(...children) {
  return el("div", { class: "shell" }, el("main", { class: "page page--narrow" }, ...children));
}

function sessionShell(exitLabel, onExit, ...children) {
  return el(
    "div",
    { class: "shell" },
    el(
      "header",
      { class: "session-bar" },
      button("ghost", exitLabel, onExit),
      el("span", { class: "session-bar__brand", text: "Lexi Loop" }),
    ),
    el("main", { class: "page page--narrow" }, ...children),
  );
}

function loadingView(text) {
  return el(
    "div",
    { class: "boot", role: "status" },
    el("span", { class: "spinner", "aria-hidden": "true" }),
    text,
  );
}

function problemCard(title, retry) {
  return el(
    "section",
    { class: "card card--pad stack" },
    el("h1", { class: "card__title", "data-autofocus": "", tabindex: "-1" }, title),
    el("p", { class: "card__text" }, "Проверьте соединение и попробуйте ещё раз."),
    el("div", { class: "row" }, button("primary", "Повторить", () => retry())),
  );
}

function progressBar(max, label) {
  return el("progress", { class: "progress", max, value: 1, "aria-label": label });
}

/** One expression card. The answer stays inert until the card is revealed. */
function cardView(card, index, total) {
  const meta = [card.level, optionLabel("topics", card.topic)].filter(Boolean).join(" · ");
  const language = card.language || undefined;
  return el(
    "article",
    { class: "card lesson-card" },
    el("div", { class: "lesson-card__meta", text: `Карточка ${index + 1} из ${total} · ${meta}` }),
    el("h2", { class: "lesson-card__text", lang: language, text: card.text }),
    card.show_ipa && card.ipa ? el("div", { class: "lesson-card__ipa", text: `/${card.ipa}/` }) : null,
    card.show_phonetic_hint && card.phonetic_hint_ru
      ? el("div", { class: "lesson-card__hint", text: `🗣 ${card.phonetic_hint_ru}` })
      : null,
    el(
      "div",
      { class: "card__answer-wrap", inert: "", "aria-hidden": "true" },
      el(
        "div",
        { class: "card__answer" },
        el(
          "div",
          { class: "card__answer-inner" },
          el("p", { class: "card__translation", text: card.translation }),
          card.example
            ? el("p", { class: "card__example", lang: language, text: card.example })
            : null,
          card.example_translation
            ? el("p", { class: "card__example-translation", text: card.example_translation })
            : null,
        ),
      ),
    ),
  );
}

function setRevealed(article, revealed) {
  if (!(article instanceof Element)) return;
  const answer = article.querySelector(".card__answer-wrap");
  article.classList.toggle("is-revealed", revealed);
  if (revealed) {
    answer.removeAttribute("inert");
    answer.removeAttribute("aria-hidden");
  } else {
    answer.setAttribute("inert", "");
    answer.setAttribute("aria-hidden", "true");
  }
}

// ---------------------------------------------------------------------------
// Entry and session
// ---------------------------------------------------------------------------

async function enter() {
  const seq = beginView();
  mount(loadingView("Входим…"));
  try {
    const [profile, account, options] = await Promise.all([
      api("/profile").catch((error) => {
        if (isMissing(error)) return null;
        throw error;
      }),
      api("/account"),
      api("/profile/options"),
    ]);
    if (stale(seq)) return;
    state.account = account;
    state.options = options;
    state.profile = profile;
    if (profile === null) await showOnboarding();
    else await showDashboard();
  } catch (error) {
    if (stale(seq)) return;
    if (!reportError(error, "Не удалось войти")) {
      mount(layout("home", problemCard("Не удалось войти", enter)));
    }
  }
}

async function logout() {
  const token = state.token;
  const ownsToken = state.mode === TOKEN_MODES.WEB;
  // The account leaves the screen at once; the server catches up below.
  resetAccount();
  const note = ownsToken
    ? "Вы вышли. Войти снова — команда /web в боте."
    : "Вы вышли. Токен для Web API продолжит работать.";
  mount(loginView(note));
  if (ownsToken && token) {
    try {
      await api("/account/tokens/current", { method: "DELETE", token });
    } catch (error) {
      // 401: the token is already dead. Anything else: it stays valid.
      if (!(error instanceof ApiError && error.status === 401)) {
        toast("Токен не удалось отозвать на сервере — выход выполнен только в этом браузере", "error");
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------

async function showDashboard() {
  const seq = beginView();
  state.session = null;
  mount(layout("home", loadingView("Загружаем…")));
  try {
    const [profile, overview, progress] = await Promise.all([
      api("/profile"),
      api("/stats/overview"),
      api("/stats/progress"),
    ]);
    if (stale(seq)) return;
    state.profile = profile;
    state.overview = overview;
    state.progress = progress;
    mount(dashboardView());
  } catch (error) {
    if (stale(seq)) return;
    if (!reportError(error, "Не удалось загрузить данные")) {
      mount(layout("home", problemCard("Не удалось загрузить данные", showDashboard)));
    }
  }
}

function dashboardView() {
  const schedule = scheduleState(state.profile);
  const due = state.overview.due_count;

  let nudge = null;
  if (isSlotOpen(schedule.reviewIn) && due > 0) {
    nudge = scheduleNudge(
      "По вашему расписанию — время повторения.",
      `Вас ждут карточек: ${due}.`,
      "Повторить",
      startReview,
    );
  } else if (isSlotOpen(schedule.lessonIn)) {
    nudge = scheduleNudge(
      "По вашему расписанию — время урока.",
      "Несколько новых карточек займут пару минут.",
      "Начать урок",
      startLesson,
    );
  }

  return layout(
    "home",
    el(
      "section",
      { class: "hero" },
      el(
        "h1",
        { class: "hero__title", "data-autofocus": "", tabindex: "-1" },
        `${greeting(schedule.nowMinutes)} 👋`,
      ),
      el("p", { class: "hero__sub" }, "Изучаю: ", languageSwitcher()),
      el("p", { class: "hero__schedule", text: scheduleLine(schedule) }),
    ),
    nudge,
    el(
      "section",
      { class: "actions" },
      actionCard({
        icon: "📚",
        title: "Новый урок",
        text: "Карточки, которые вы ещё не видели",
        onClick: startLesson,
        primary: true,
      }),
      actionCard({
        icon: "🔁",
        title: "Повторение",
        text: due > 0 ? `Ждут карточек: ${due}` : "Пока нечего повторять",
        onClick: startReview,
        disabled: due === 0,
      }),
    ),
    statsGrid(state.overview),
    activityChart(),
    messengerCard("Настроить расписание", () => showSettings()),
  );
}

function scheduleLine(schedule) {
  const parts = [
    `⏰ Урок в ${formatTime(state.profile.lesson_time)}`,
    `повторение в ${formatTime(state.profile.review_time)}`,
  ];
  const next = nextSlotText(schedule);
  if (next) parts.push(`ближайшее — ${next}`);
  parts.push(state.profile.timezone);
  return parts.join(" · ");
}

function scheduleNudge(title, text, actionLabel, action) {
  return el(
    "section",
    { class: "nudge", role: "status" },
    el(
      "div",
      { class: "nudge__body" },
      el("div", { class: "nudge__title", text: title }),
      el("div", { class: "nudge__text", text }),
    ),
    button("primary", actionLabel, action),
  );
}

/** The language picker of the main page: a change is saved at once. */
function languageSwitcher() {
  const current = state.profile.target_language;
  const options = state.options?.languages ?? [];
  const select = el(
    "select",
    { class: "input input--inline", "aria-label": "Изучаемый язык" },
    options.map((option) =>
      el(
        "option",
        { value: option.value, selected: option.value === current ? "" : undefined },
        option.label,
      ),
    ),
  );
  select.addEventListener("change", () =>
    guarded(select, async () => {
      try {
        state.profile = await api("/profile", {
          method: "PATCH",
          body: { target_language: select.value },
        });
        toast("Язык сменён. Прогресс по каждому языку сохраняется.", "success");
        await showDashboard();
      } catch (error) {
        if (!reportError(error, "Не удалось сменить язык")) {
          select.value = state.profile.target_language;
        }
      }
    }),
  );
  return select;
}

function actionCard({ icon, title, text, onClick, disabled = false, primary = false }) {
  return el(
    "button",
    {
      class: `action${primary ? " action--primary" : ""}`,
      type: "button",
      disabled: disabled ? "" : undefined,
      onclick: disabled ? undefined : onClick,
    },
    el("span", { class: "action__icon", "aria-hidden": "true", text: icon }),
    el(
      "span",
      { class: "action__body" },
      el("span", { class: "action__title", text: title }),
      el("span", { class: "action__text", text }),
    ),
  );
}

function statsGrid(overview) {
  const ratio =
    overview.remember_ratio === null || overview.remember_ratio === undefined
      ? "—"
      : `${Math.round(overview.remember_ratio * 100)} %`;
  const tiles = [
    ["Серия", `${overview.streak_days} дн.`],
    ["Карточек показано", overview.expressions_shown],
    ["Карточек пройдено", overview.expressions_completed],
    ["Уроков завершено", overview.lessons_completed],
    ["Повторений", overview.reviews_total],
    ["Запоминаемость", ratio],
  ];
  return el(
    "section",
    { class: "card card--pad" },
    el("h2", { class: "card__title" }, "Ваш прогресс"),
    el(
      "div",
      { class: "stats" },
      ...tiles.map(([label, value]) =>
        el(
          "div",
          { class: "stat" },
          el("div", { class: "stat__value", text: value }),
          el("div", { class: "stat__label", text: label }),
        ),
      ),
    ),
  );
}

function activityChart() {
  const byDay = new Map((state.progress?.days ?? []).map((day) => [day.day, day]));
  const keys = recentDayKeys(ACTIVITY_DAYS);
  const count = (key) => {
    const day = byDay.get(key);
    return (day?.expressions_shown ?? 0) + (day?.reviews ?? 0);
  };
  const max = Math.max(1, ...keys.map(count));
  return el(
    "section",
    { class: "card card--pad" },
    el("h2", { class: "card__title" }, `Активность за ${ACTIVITY_DAYS} дней`),
    el(
      "div",
      { class: "activity" },
      ...keys.map((key) => {
        const total = count(key);
        const level = total === 0 ? 0 : Math.max(1, Math.ceil((total / max) * 3));
        const title =
          total === 0
            ? `${key}: занятий не было`
            : `${key}: карточек ${byDay.get(key).expressions_shown}, повторений ${byDay.get(key).reviews}`;
        return el("span", { class: `activity__cell activity__cell--${level}`, title });
      }),
    ),
  );
}

const isTelegramLinked = () => state.account?.identities.includes("telegram") ?? false;

function messengerStatus() {
  const linked = isTelegramLinked();
  return el(
    "p",
    { class: `status status--${linked ? "on" : "off"}` },
    linked ? "✅ Telegram привязан к аккаунту" : "⚠️ Telegram не привязан к аккаунту",
  );
}

function messengerNote() {
  return el(
    "p",
    { class: "card__text" },
    isTelegramLinked() ? MESSENGER_NOTE.linked : MESSENGER_NOTE.unlinked,
  );
}

function messengerCard(actionLabel, action) {
  return el(
    "section",
    { class: "card card--pad stack" },
    el("h2", { class: "card__title" }, "Сообщения в Telegram"),
    messengerStatus(),
    messengerNote(),
    el("div", { class: "row" }, button("ghost", actionLabel, action)),
  );
}

// ---------------------------------------------------------------------------
// Lesson
// ---------------------------------------------------------------------------

async function startLesson() {
  if (state.session) return;
  const back = () => showDashboard();
  const seq = beginView();
  mount(sessionShell("‹ На главную", back, loadingView("Собираем урок…")));
  let plan;
  try {
    plan = await api("/lessons", { method: "POST" });
  } catch (error) {
    if (stale(seq)) return;
    if (!reportError(error, "Не удалось собрать урок")) {
      mount(
        sessionShell("‹ На главную", back, problemCard("Не удалось собрать урок", startLesson)),
      );
    }
    return;
  }
  if (stale(seq)) return;
  const cards = plan.expressions ?? [];
  if (plan.unavailable_reason || cards.length === 0) {
    mount(lessonUnavailableView(plan.unavailable_reason ?? "all_served"));
    return;
  }
  const session = { kind: "lesson", ref: plan.lesson_ref, core: new LessonSession(cards) };
  state.session = session;
  mount(lessonView(session, plan.used_default_level));
}

function lessonUnavailableView(reason) {
  // With no level chosen, lessons are built for the service default (A2).
  const level = state.profile?.level === "unknown" ? "A2" : (state.profile?.level ?? "");
  const render = LESSON_UNAVAILABLE[reason] ?? LESSON_UNAVAILABLE.all_served;
  const text = typeof render === "function" ? render(level) : render;
  return layout(
    "home",
    el(
      "section",
      { class: "card card--pad stack" },
      el(
        "h1",
        { class: "card__title", "data-autofocus": "", tabindex: "-1" },
        "Новый урок пока не собрать",
      ),
      el("p", { class: "card__text", text }),
      el(
        "div",
        { class: "row" },
        button("primary", "Изменить настройки", () => showSettings()),
        button("ghost", "На главную", () => showDashboard()),
      ),
    ),
  );
}

function lessonView(session, usedDefaultLevel) {
  const core = session.core;
  const cardSlot = el("div", { class: "stage__card" });
  const actionsSlot = el("div", { class: "player-actions" });
  const progress = progressBar(core.total, "Прогресс урока");
  let shownIndex = -1;

  const actions = () => {
    state.keys = new Map();
    if (!core.revealed) {
      const show = primaryButton("Показать перевод", () => {
        core.reveal();
        setRevealed(cardSlot.firstElementChild, true);
        actionsSlot.replaceChildren(...actions());
      });
      bindSpaceAndEnter(show);
      return [show];
    }
    if (!core.isLast) {
      const next = primaryButton("Далее →", () => {
        core.next();
        draw();
      });
      bindSpaceAndEnter(next);
      return [next];
    }
    const finish = primaryButton("Завершить урок", () =>
      guarded(finish, () => completeLesson(session)),
    );
    return [finish];
  };

  const draw = () => {
    progress.value = core.index + 1;
    if (shownIndex !== core.index) {
      shownIndex = core.index;
      cardSlot.replaceChildren(cardView(core.current, core.index, core.total));
    }
    actionsSlot.replaceChildren(...actions());
  };

  draw();
  return sessionShell(
    "Прервать урок",
    () => exitLesson(session),
    usedDefaultLevel
      ? el("p", { class: "notice" }, "Уровень не выбран — начинаем с A2. Изменить можно в настройках.")
      : null,
    progress,
    el("div", { class: "stage" }, cardSlot, actionsSlot),
  );
}

/** Send the finished lesson and show its result; stays on the card if saving fails. */
async function completeLesson(session) {
  try {
    const result = await api(`/lessons/${session.ref}/finish`, {
      method: "POST",
      body: session.core.finishPayload(),
    });
    if (state.session !== session) return;
    state.session = null;
    await refreshOverview();
    mount(
      summaryView(
        "Урок завершён",
        `Пройдено карточек: ${result.completed}. Через день они вернутся в повторение.`,
      ),
    );
  } catch (error) {
    reportError(error, "Не удалось сохранить прогресс — нажмите ещё раз");
  }
}

async function exitLesson(session) {
  state.session = null;
  // Leaving mid-way still counts the cards whose answer was opened — the
  // same as «Завершить урок» on that card in Telegram.
  const payload = session.core.finishPayload();
  if (payload.expression_ids.length > 0) {
    try {
      await api(`/lessons/${session.ref}/finish`, { method: "POST", body: payload });
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        expireSession();
        return;
      }
      toast("Прогресс урока не сохранился — карточки всё равно вернутся в повторении", "error");
    }
  }
  await showDashboard();
}

async function refreshOverview() {
  try {
    state.overview = await api("/stats/overview");
  } catch (error) {
    // The result is already on screen; a stale count only hides a shortcut.
  }
}

function summaryView(title, text) {
  const due = state.overview?.due_count ?? 0;
  return layout(
    "home",
    el(
      "section",
      { class: "card card--pad stack" },
      el("h1", { class: "summary__title", "data-autofocus": "", tabindex: "-1" }, title),
      el("p", { class: "summary__text", text }),
      el(
        "div",
        { class: "actions actions--row" },
        actionCard({
          icon: "📚",
          title: "Ещё урок",
          text: "Следующие новые карточки",
          onClick: startLesson,
          primary: true,
        }),
        due > 0
          ? actionCard({
              icon: "🔁",
              title: "К повторению",
              text: `Ждут карточек: ${due}`,
              onClick: startReview,
            })
          : null,
      ),
      el("div", { class: "row" }, button("ghost", "На главную", () => showDashboard())),
    ),
  );
}

// ---------------------------------------------------------------------------
// Review
// ---------------------------------------------------------------------------

async function startReview() {
  if (state.session) return;
  const back = () => showDashboard();
  const seq = beginView();
  mount(sessionShell("‹ На главную", back, loadingView("Ищем карточки…")));
  let due;
  try {
    due = await api("/reviews/due");
  } catch (error) {
    if (stale(seq)) return;
    if (!reportError(error, "Не удалось открыть повторение")) {
      mount(
        sessionShell(
          "‹ На главную",
          back,
          problemCard("Не удалось открыть повторение", startReview),
        ),
      );
    }
    return;
  }
  if (stale(seq)) return;
  const cards = due.cards ?? [];
  if (cards.length === 0) {
    toast("Повторений пока нет — карточки возвращаются через день после урока");
    await showDashboard();
    return;
  }
  const session = { kind: "review", core: new ReviewSession(cards), revealed: false };
  state.session = session;
  mount(reviewView(session));
}

function reviewView(session) {
  const core = session.core;
  const cardSlot = el("div", { class: "stage__card" });
  const actionsSlot = el("div", { class: "player-actions" });
  const note = el("p", { class: "session-note", role: "status" });
  const progress = progressBar(core.total, "Прогресс повторения");
  let shownIndex = -1;

  const actions = () => {
    state.keys = new Map();
    if (!session.revealed) {
      const show = primaryButton("Показать ответ", () => {
        session.revealed = true;
        setRevealed(cardSlot.firstElementChild, true);
        actionsSlot.replaceChildren(...actions());
      });
      bindSpaceAndEnter(show);
      return [show];
    }
    const remember = button("success", "✅ Помню", () => answer(true, [remember, forgot]));
    const forgot = button("danger", "🔁 Забыл", () => answer(false, [remember, forgot]));
    state.keys.set("1", () => remember.click());
    state.keys.set("2", () => forgot.click());
    return [remember, forgot];
  };

  const draw = () => {
    progress.value = Math.min(core.index + 1, core.total);
    if (shownIndex !== core.index) {
      shownIndex = core.index;
      cardSlot.replaceChildren(cardView(core.current, core.index, core.total));
    }
    actionsSlot.replaceChildren(...actions());
  };

  /** Send one answer, then show the next card or the summary. */
  const answer = async (remembered, buttons) => {
    if (state.session !== session) return;
    state.keys = new Map();
    for (const node of buttons) node.disabled = true;
    const card = core.current;
    try {
      const result = await api(`/reviews/${card.expression_id}/answer`, {
        method: "POST",
        body: { remembered },
      });
      if (state.session !== session) return;
      core.answer(remembered);
      const when = formatDateTime(result.next_review_at, state.profile.timezone);
      note.textContent = `${remembered ? "Помню" : "Забыл"} · следующее повторение ${nextReviewLabel(
        result.interval_days,
      )} (${when})`;
    } catch (error) {
      if (state.session !== session) return;
      if (isMissing(error)) {
        // The card left the learner's progress (a stale session): skip it.
        core.skip();
        note.textContent = "Эту карточку больше не нужно повторять — пропускаем её";
      } else if (reportError(error, "Не удалось сохранить ответ — попробуйте ещё раз")) {
        return;
      } else {
        // The card stays: the answer can be sent again.
        for (const node of buttons) node.disabled = false;
        actions();
        return;
      }
    }
    if (core.done) {
      await completeReview(session);
      return;
    }
    session.revealed = false;
    draw();
  };

  draw();
  return sessionShell(
    "Прервать повторение",
    () => exitReview(session),
    progress,
    note,
    el("div", { class: "stage" }, cardSlot, actionsSlot),
  );
}

async function completeReview(session) {
  state.session = null;
  const summary = session.core.summary();
  try {
    await api("/reviews/complete", { method: "POST", body: summary });
  } catch (error) {
    // Every answer is already stored; only the summary event is lost.
    if (error instanceof ApiError && error.status === 401) {
      expireSession();
      return;
    }
  }
  await refreshOverview();
  const tail =
    summary.forgot > 0
      ? "Забытые карточки вернутся завтра."
      : "Следующие повторения рассчитаны по вашим ответам.";
  mount(
    summaryView("Повторение завершено", `Помню: ${summary.remembered} · Забыл: ${summary.forgot}. ${tail}`),
  );
}

async function exitReview(session) {
  state.session = null;
  try {
    await api("/reviews/complete", { method: "POST", body: session.core.summary() });
  } catch (error) {
    // See completeReview: answers are stored, only the summary may be lost.
  }
  await showDashboard();
}

// ---------------------------------------------------------------------------
// First setup and settings
// ---------------------------------------------------------------------------

async function showOnboarding() {
  const seq = beginView();
  mount(loadingView("Готовим настройку…"));
  try {
    state.options ??= await api("/profile/options");
    if (stale(seq)) return;
    mount(onboardingLanguageView());
  } catch (error) {
    if (stale(seq)) return;
    if (!reportError(error, "Не удалось загрузить варианты")) {
      mount(layout("home", problemCard("Не удалось загрузить варианты", showOnboarding)));
    }
  }
}

function onboardingLanguageView() {
  const options = state.options.languages;
  let selected = state.draft?.target_language ?? "";
  if (!options.some((option) => option.value === selected)) selected = "";

  const submit = primaryButton("Продолжить", () => {
    state.draft = {
      ...ONBOARDING_DEFAULTS,
      ...(state.draft ?? {}),
      native_language: state.options.native_languages[0]?.value ?? "ru",
      target_language: selected,
      timezone: state.draft?.timezone || browserTimeZone(),
    };
    mount(onboardingSetupView());
  });
  submit.disabled = !selected;

  const picker = el("div", { class: "picker", role: "radiogroup", "aria-label": "Изучаемый язык" });
  for (const option of options) {
    const input = el("input", {
      class: "picker__input",
      type: "radio",
      name: "target_language",
      value: option.value,
      checked: option.value === selected ? "" : undefined,
    });
    input.addEventListener("change", () => {
      selected = option.value;
      submit.disabled = false;
    });
    picker.append(
      el("label", { class: "picker__option" }, input, el("span", { class: "picker__label", text: option.label })),
    );
  }

  return bareShell(
    el(
      "section",
      { class: "stack" },
      el("p", { class: "page__lead", text: "Первичная настройка · шаг 1 из 2" }),
      el("h1", { class: "page__title", "data-autofocus": "", tabindex: "-1" }, "Какой язык изучаем?"),
      el(
        "p",
        { class: "card__text" },
        "Уроки и повторения собираются по этому языку. Изменить его можно в любой момент — прогресс по каждому языку сохраняется.",
      ),
      picker,
      el("div", { class: "row row--end" }, submit),
    ),
  );
}

function onboardingSetupView() {
  const form = buildProfileForm(state.draft, { language: false });

  const start = primaryButton("Начать обучение", () =>
    guarded(start, async () => {
      try {
        state.profile = await api("/profile", {
          method: "PUT",
          body: buildProfilePayload(form.read()),
        });
        state.draft = null;
        toast("Готово! Профиль сохранён.", "success");
        await showDashboard();
      } catch (error) {
        reportError(error, "Не удалось сохранить профиль");
      }
    }),
  );

  return bareShell(
    el(
      "section",
      { class: "stack" },
      el("p", { class: "page__lead", text: "Первичная настройка · шаг 2 из 2" }),
      el("h1", { class: "page__title", "data-autofocus": "", tabindex: "-1" }, "Настройте обучение"),
      el(
        "p",
        { class: "card__text" },
        "Всё уже заполнено разумными значениями — можно сразу начать или подстроить под себя.",
      ),
      el("section", { class: "card card--pad stack" }, el("h2", { class: "card__title" }, "Уроки"), form.learning),
      el(
        "section",
        { class: "card card--pad stack" },
        el("h2", { class: "card__title" }, "Сообщения в Telegram"),
        messengerStatus(),
        messengerNote(),
        form.timetable,
      ),
      el(
        "div",
        { class: "row row--split" },
        button("ghost", "← Назад", () => {
          state.draft = form.read();
          mount(onboardingLanguageView());
        }),
        start,
      ),
    ),
  );
}

async function showSettings() {
  const seq = beginView();
  state.session = null;
  mount(layout("settings", loadingView("Загружаем…")));
  try {
    const [profile, options] = await Promise.all([
      api("/profile"),
      state.options ?? api("/profile/options"),
    ]);
    if (stale(seq)) return;
    state.profile = profile;
    state.options = options;
    mount(settingsView());
  } catch (error) {
    if (stale(seq)) return;
    if (isMissing(error)) {
      await showOnboarding();
    } else if (!reportError(error, "Не удалось загрузить настройки")) {
      mount(layout("settings", problemCard("Не удалось загрузить настройки", showSettings)));
    }
  }
}

function settingsView() {
  const form = buildProfileForm(profileToDraft(state.profile), { language: true });

  const save = (fields, done) => async () => {
    const patch = changedFields(form.read(), state.profile, fields);
    if (Object.keys(patch).length === 0) {
      toast("Изменений нет");
      return;
    }
    try {
      state.profile = await api("/profile", { method: "PATCH", body: patch });
      toast(done, "success");
      mount(settingsView());
    } catch (error) {
      reportError(error, "Не удалось сохранить");
    }
  };

  const saveLearning = button("primary", "Сохранить изменения", () =>
    guarded(saveLearning, save(LEARNING_FIELDS, "Изменения сохранены")),
  );
  const saveSchedule = button("primary", "Сохранить расписание", () =>
    guarded(saveSchedule, save(SCHEDULE_FIELDS, "Расписание сохранено")),
  );

  return layout(
    "settings",
    el("h1", { class: "page__title", "data-autofocus": "", tabindex: "-1" }, "Настройки"),
    el(
      "section",
      { class: "card card--pad stack" },
      el("h2", { class: "card__title" }, "Профиль обучения"),
      el(
        "p",
        { class: "card__text" },
        "Менять можно в любой момент: прогресс и история повторений сохраняются.",
      ),
      form.learning,
      el("div", { class: "row row--end" }, saveLearning),
    ),
    el(
      "section",
      { class: "card card--pad stack" },
      el("h2", { class: "card__title" }, "Сообщения в Telegram"),
      messengerStatus(),
      messengerNote(),
      form.timetable,
      el("div", { class: "row row--end" }, saveSchedule),
    ),
  );
}

/** The profile form in two separately saved sections: learning and timetable. */
function buildProfileForm(draft, { language = false } = {}) {
  const options = state.options;
  const label = (name) => options.field_labels[name] ?? name;
  const fields = {};
  const add = (name, make) => {
    fields[name] = make();
    return fields[name].node;
  };

  const learning = el(
    "div",
    { class: "form" },
    language
      ? add("target_language", () =>
          selectField(options.languages, draft.target_language, label("target_language")),
        )
      : null,
    add("level", () => selectField(options.levels, draft.level, label("level"))),
    add("learning_goal", () => selectField(options.goals, draft.learning_goal, label("learning_goal"))),
    add("preferred_accent", () =>
      segmentField("preferred_accent", options.accents, draft.preferred_accent, label("preferred_accent")),
    ),
    add("daily_study_minutes", () =>
      numberField(draft.daily_study_minutes, label("daily_study_minutes"), {
        min: 5,
        max: 120,
        unit: "мин",
      }),
    ),
    add("new_items_per_day", () =>
      numberField(draft.new_items_per_day, label("new_items_per_day"), {
        min: 1,
        max: 20,
        unit: "карточек",
      }),
    ),
    add("topics", () =>
      topicsField(options.topics, draft.topics, label("topics"), "Ничего не выбрано — карточки всех тем."),
    ),
  );

  const timetable = el(
    "div",
    { class: "form" },
    add("lesson_time", () => timeField(draft.lesson_time, label("lesson_time"))),
    add("review_time", () => timeField(draft.review_time, label("review_time"))),
    add("timezone", () => timezoneField(draft.timezone, label("timezone"))),
  );

  return {
    learning,
    timetable,
    /** A full draft: rendered fields are read from the form, the rest keep their values. */
    read: () => {
      const next = { ...draft };
      for (const [name, field] of Object.entries(fields)) next[name] = field.read();
      return next;
    },
  };
}

/** A labelled control; the hint stays outside the <label>, so assistive
 * tech names the control by the label alone and reads the hint separately. */
function field(labelText, control, hint = "") {
  return el(
    "div",
    { class: "field" },
    el("label", { class: "field__main" }, el("span", { class: "field__label", text: labelText }), control),
    hint ? el("span", { class: "field__hint", text: hint }) : null,
  );
}

function selectField(options, value, labelText) {
  const control = el(
    "select",
    { class: "input" },
    options.map((option) =>
      el("option", { value: option.value, selected: option.value === value ? "" : undefined }, option.label),
    ),
  );
  return { node: field(labelText, control), read: () => control.value };
}

function numberField(value, labelText, { min, max, unit }) {
  const control = el("input", {
    class: "input",
    type: "number",
    value,
    min,
    max,
    step: 1,
    inputmode: "numeric",
    required: "",
  });
  const box = el(
    "span",
    { class: "field__control field__control--number" },
    control,
    el("span", { class: "field__suffix", text: unit }),
  );
  return { node: field(labelText, box), read: () => control.value };
}

function timeField(value, labelText) {
  const control = el("input", { class: "input", type: "time", value: formatTime(value), required: "" });
  return { node: field(labelText, control), read: () => control.value };
}

function segmentField(name, options, value, labelText) {
  const group = el("div", { class: "segment", role: "radiogroup", "aria-label": labelText });
  for (const option of options) {
    group.append(
      el(
        "label",
        { class: "segment__option" },
        el("input", {
          type: "radio",
          name,
          value: option.value,
          checked: option.value === value ? "" : undefined,
        }),
        el("span", { text: option.label }),
      ),
    );
  }
  return {
    node: el("div", { class: "field" }, el("div", { class: "field__label", text: labelText }), group),
    read: () => group.querySelector("input:checked")?.value ?? "",
  };
}

function topicsField(options, selected, labelText, hint) {
  const chosen = new Set(selected);
  const group = el("div", { class: "chips", role: "group", "aria-label": labelText });
  for (const option of options) {
    const on = chosen.has(option.value);
    const chip = el(
      "button",
      { class: `chip${on ? " chip--on" : ""}`, type: "button", "aria-pressed": on ? "true" : "false" },
      option.label,
    );
    chip.addEventListener("click", () => {
      if (chosen.has(option.value)) chosen.delete(option.value);
      else chosen.add(option.value);
      chip.classList.toggle("chip--on");
      chip.setAttribute("aria-pressed", chosen.has(option.value) ? "true" : "false");
    });
    group.append(chip);
  }
  return {
    node: el(
      "div",
      { class: "field" },
      el("div", { class: "field__label", text: labelText }),
      group,
      el("span", { class: "field__hint", text: hint }),
    ),
    read: () => options.filter((option) => chosen.has(option.value)).map((option) => option.value),
  };
}

function timezoneField(value, labelText) {
  const zones = state.options.timezones.map((option) => option.value);
  const known = zones.includes(value);
  const select = el("select", { class: "input" });
  const customOption = el("option", { value: CUSTOM_ZONE }, known ? "Другой…" : `${value} (текущий)`);
  if (!known) customOption.selected = true;
  select.append(customOption);
  for (const zone of zones) {
    const option = el("option", { value: zone }, zone);
    if (zone === value) option.selected = true;
    select.append(option);
  }
  const custom = el("input", {
    class: "input",
    type: "text",
    value: known ? "" : value,
    placeholder: "Например, Asia/Tbilisi",
    "aria-label": "Свой часовой пояс (зона IANA)",
    hidden: known ? "" : undefined,
  });
  const sync = () => {
    custom.hidden = select.value !== CUSTOM_ZONE;
  };
  select.addEventListener("change", sync);
  const box = el("span", { class: "field__control field__control--stack" }, select, custom);
  return {
    node: field(labelText, box, "По нему считается время урока и повторения."),
    read: () => (select.value === CUSTOM_ZONE ? custom.value.trim() : select.value),
  };
}

// ---------------------------------------------------------------------------
// Login
// ---------------------------------------------------------------------------

function loginView(notice = "") {
  const input = el("input", {
    class: "input",
    id: "token",
    type: "password",
    autocomplete: "off",
    spellcheck: "false",
    placeholder: "alex_…",
    required: "",
  });
  const form = el(
    "form",
    { class: "stack" },
    field(
      "Токен",
      input,
      "Токен из команды /token. При выходе сайт только забудет его — для ваших скриптов он продолжит работать.",
    ),
    el("div", { class: "row row--end" }, el("button", { class: "btn btn--primary", type: "submit" }, "Войти по токену")),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const token = cleanToken(input.value);
    if (!token) {
      toast("Вставьте токен целиком, без пробелов", "error");
      input.focus();
      return;
    }
    saveToken(token, TOKEN_MODES.API);
    state.token = token;
    state.mode = TOKEN_MODES.API;
    enter();
  });

  return el(
    "div",
    { class: "auth" },
    el(
      "section",
      { class: "auth__intro" },
      el("p", { class: "auth__brand", text: "Lexi Loop" }),
      el("h1", { class: "auth__title", "data-autofocus": "", tabindex: "-1" }, "Тренажёр языка в браузере"),
      el(
        "p",
        { class: "auth__lead" },
        "Уроки, интервальные повторения и расписание занятий — с тем же аккаунтом, что и в Telegram.",
      ),
    ),
    el(
      "section",
      { class: "card card--pad stack auth__card" },
      notice ? el("p", { class: "notice", role: "status", text: notice }) : null,
      el("h2", { class: "card__title" }, "Вход по ссылке из бота"),
      el(
        "ol",
        { class: "steps" },
        el("li", {}, "Откройте бота Lexi Loop в Telegram"),
        el("li", {}, "Отправьте команду ", el("code", {}, "/web")),
        el("li", {}, "Нажмите кнопку «🌐 Открыть сайт»"),
      ),
      el(
        "p",
        { class: "field__hint" },
        "Ссылка — это ключ от вашего аккаунта. Не пересылайте её никому.",
      ),
      el("details", { class: "details" }, el("summary", {}, "Нет бота под рукой? Войти по токену Web API"), form),
    ),
  );
}

// ---------------------------------------------------------------------------
// Global wiring
// ---------------------------------------------------------------------------

document.addEventListener("keydown", (event) => {
  if (event.repeat || event.altKey || event.ctrlKey || event.metaKey) return;
  const target = event.target;
  if (target instanceof Element && target.closest("input, textarea, select, button, a, summary")) {
    return;
  }
  const action = state.keys.get(event.key === " " ? "Space" : event.key);
  if (!action) return;
  event.preventDefault();
  action();
});

window.addEventListener("beforeunload", (event) => {
  if (!state.session) return;
  event.preventDefault();
  event.returnValue = "";
});

window.addEventListener("unhandledrejection", (event) => {
  console.error("unhandled error", event.reason);
  toast("Что-то пошло не так. Обновите страницу.", "error");
});

/** The token of a login link (the URL fragment) becomes this browser's;
 * true when the link carried one. The fragment never stays in history,
 * bookmarks or the address bar. */
function takeLinkToken() {
  const linkToken = parseHashToken(window.location.hash);
  if (!linkToken) return false;
  saveToken(linkToken, TOKEN_MODES.WEB);
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  return true;
}

function init() {
  takeLinkToken();
  const saved = readToken();
  if (!saved.token) {
    mount(loginView());
    return;
  }
  state.token = saved.token;
  state.mode = saved.mode;
  enter();
}

// The site is usually already open in the tab when a fresh /web link is
// opened (Telegram's in-app browser reuses the tab). A link that differs
// from the current address only by the fragment does not reload the page,
// so the new token arrives here instead.
window.addEventListener("hashchange", () => {
  if (!parseHashToken(window.location.hash)) return;
  resetAccount();
  init();
});

init();
