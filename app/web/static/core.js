// Pure logic of the Lexi Loop web client: no DOM, no network.
//
// Everything that has a rule to get wrong lives here — parsing the login
// link, the daily schedule in the learner's time zone, lesson and review
// session state, profile payloads — so it is unit-tested by
// `node --test tests/web/*.test.mjs`. app.js only renders and calls the API.

export const TOKEN_KEY = "lexiloop.token";
export const TOKEN_MODE_KEY = "lexiloop.tokenMode";

// How the stored token was obtained. A link from the bot's /web command
// mints a token that belongs to this site, so logging out revokes it; a
// pasted Web API token may also serve scripts, so logging out only
// forgets it.
export const TOKEN_MODES = Object.freeze({ WEB: "web", API: "api" });

export const MINUTES_PER_DAY = 24 * 60;

// First setup on the site: everything but the language has a sensible
// default, the same the bot offers when a step is skipped.
export const ONBOARDING_DEFAULTS = Object.freeze({
  level: "unknown",
  learning_goal: "for_myself",
  topics: [],
  preferred_accent: "us",
  daily_study_minutes: 15,
  new_items_per_day: 5,
  lesson_time: "08:00",
  review_time: "19:00",
});

export const PROFILE_FIELDS = Object.freeze([
  "native_language",
  "target_language",
  "level",
  "learning_goal",
  "topics",
  "preferred_accent",
  "daily_study_minutes",
  "new_items_per_day",
  "lesson_time",
  "review_time",
  "timezone",
]);

export class ApiError extends Error {
  constructor(status, detail = "", kind = "http") {
    super(detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.kind = kind;
  }
}

// ---------------------------------------------------------------------------
// Login link and token
// ---------------------------------------------------------------------------

/** A token as accepted from the link or the paste field, or null. */
export function cleanToken(value) {
  const token = String(value ?? "").trim();
  if (!token || token.length > 128 || /\s/.test(token)) return null;
  return token;
}

/** The login token carried by a URL fragment ("#token=…"), or null. */
export function parseHashToken(hash) {
  const raw = String(hash ?? "").replace(/^#/, "");
  if (!raw) return null;
  const query = raw.includes("?") ? raw.slice(raw.indexOf("?") + 1) : raw;
  return cleanToken(new URLSearchParams(query).get("token"));
}

// ---------------------------------------------------------------------------
// Time and schedule
// ---------------------------------------------------------------------------

/** Minutes since midnight of an "HH:MM" or "HH:MM:SS" value, or null. */
export function parseTime(value) {
  const match = /^(\d{1,2}):(\d{2})(?::\d{2})?$/.exec(String(value ?? "").trim());
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 23 || minutes > 59) return null;
  return hours * 60 + minutes;
}

/** An "HH:MM" form of a time value (the API returns "HH:MM:SS"). */
export function formatTime(value) {
  const total = parseTime(value);
  if (total === null) return "";
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

const clockFormatters = new Map();

function clockFormatter(timeZone) {
  let formatter = clockFormatters.get(timeZone);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat("en-US", {
      timeZone,
      hourCycle: "h23",
      hour: "numeric",
      minute: "numeric",
    });
    clockFormatters.set(timeZone, formatter);
  }
  return formatter;
}

/** Minutes since midnight in the IANA zone; RangeError when the zone is unknown. */
export function minutesInZone(date, timeZone) {
  const parts = clockFormatter(timeZone).formatToParts(date);
  let hours = 0;
  let minutes = 0;
  for (const part of parts) {
    if (part.type === "hour") hours = Number(part.value);
    if (part.type === "minute") minutes = Number(part.value);
  }
  return hours * 60 + minutes;
}

export function isValidTimeZone(timeZone) {
  if (typeof timeZone !== "string" || !timeZone) return false;
  try {
    minutesInZone(new Date(0), timeZone);
    return true;
  } catch (error) {
    if (error instanceof RangeError) return false;
    throw error;
  }
}

/** The browser's zone as an IANA name; "UTC" when it cannot be known. */
export function browserTimeZone() {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return isValidTimeZone(zone) ? zone : "UTC";
}

/** Minutes from `from` to `to` inside one day (wraps past midnight). */
export function minutesUntil(from, to) {
  if (to === null) return null;
  return (to - from + MINUTES_PER_DAY) % MINUTES_PER_DAY;
}

/** What the daily schedule says about `now`, in the profile's time zone. */
export function scheduleState(profile, now = new Date()) {
  const zone = profile?.timezone || "UTC";
  const nowMinutes = isValidTimeZone(zone)
    ? minutesInZone(now, zone)
    : now.getUTCHours() * 60 + now.getUTCMinutes();
  const lessonIn = minutesUntil(nowMinutes, parseTime(profile?.lesson_time));
  const reviewIn = minutesUntil(nowMinutes, parseTime(profile?.review_time));
  let next = null;
  if (lessonIn !== null && (reviewIn === null || lessonIn <= reviewIn)) {
    next = { kind: "lesson", inMinutes: lessonIn };
  } else if (reviewIn !== null) {
    next = { kind: "review", inMinutes: reviewIn };
  }
  return { nowMinutes, lessonIn, reviewIn, next };
}

/** The home page starts nudging this many minutes before a slot. */
export const REMIND_BEFORE_MINUTES = 5;
/** … and keeps nudging this many minutes after it: a learner who opens the
 * site a quarter of an hour late still gets "it's lesson time". */
export const SLOT_OPEN_AFTER_MINUTES = 60;

/** Whether a slot of the schedule (minutes until it, from scheduleState) is
 * open right now: less than REMIND_BEFORE_MINUTES ahead (the last minutes
 * before it) or at most SLOT_OPEN_AFTER_MINUTES behind (the wrap-around end
 * of the day). */
export function isSlotOpen(inMinutes) {
  if (inMinutes === null) return false;
  return (
    inMinutes < REMIND_BEFORE_MINUTES ||
    inMinutes >= MINUTES_PER_DAY - SLOT_OPEN_AFTER_MINUTES
  );
}

/** The schedule line's last part: which slot is nearest and when — or that
 * a slot is open now. */
export function nextSlotText(schedule) {
  if (isSlotOpen(schedule.lessonIn)) return "урок сейчас";
  if (isSlotOpen(schedule.reviewIn)) return "повторение сейчас";
  if (!schedule.next) return null;
  const what = schedule.next.kind === "lesson" ? "урок" : "повторение";
  return `${what} ${formatDuration(schedule.next.inMinutes)}`;
}

/** "сейчас" inside the five-minute arrival window, then "через …". */
export function formatDuration(minutes) {
  if (minutes < 5) return "сейчас";
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const parts = [];
  if (hours) parts.push(`${hours} ч`);
  if (rest) parts.push(`${rest} мин`);
  return `через ${parts.join(" ")}`;
}

/** "5 дней", "3 дня", "21 день" — Russian plural forms included. */
export function pluralDays(count) {
  const absolute = Math.abs(count) % 100;
  const last = absolute % 10;
  if (absolute > 10 && absolute < 20) return `${count} дней`;
  if (last > 1 && last < 5) return `${count} дня`;
  if (last === 1) return `${count} день`;
  return `${count} дней`;
}

/** When a card comes back: "завтра" or "через N дней(я)". */
export function nextReviewLabel(intervalDays) {
  if (intervalDays === 1) return "завтра";
  return `через ${pluralDays(intervalDays)}`;
}

/** A short local date and time for the learner's zone. */
export function formatDateTime(value, timeZone, locale = "ru-RU") {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat(locale, {
      timeZone,
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    }).format(date);
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return date.toISOString();
  }
}

/** Day keys (YYYY-MM-DD) of the last `days` days, oldest first, UTC-based
 *  like the API's activity data. */
export function recentDayKeys(days, now = new Date()) {
  const keys = [];
  for (let offset = days - 1; offset >= 0; offset -= 1) {
    keys.push(new Date(now.getTime() - offset * 86_400_000).toISOString().slice(0, 10));
  }
  return keys;
}

export function greeting(nowMinutes) {
  if (nowMinutes < 6 * 60) return "Доброй ночи";
  if (nowMinutes < 12 * 60) return "Доброе утро";
  if (nowMinutes < 18 * 60) return "Добрый день";
  return "Добрый вечер";
}

// ---------------------------------------------------------------------------
// Learning sessions
// ---------------------------------------------------------------------------

/** One lesson: cards are revealed one by one, the viewed prefix is saved on finish. */
export class LessonSession {
  constructor(cards, { now = Date.now() } = {}) {
    this.cards = cards;
    this.index = 0;
    this.revealed = false;
    this.startedAt = now;
  }

  get total() {
    return this.cards.length;
  }

  get current() {
    return this.cards[this.index];
  }

  get isLast() {
    return this.index >= this.cards.length - 1;
  }

  /** Cards the learner has actually seen the answer of. */
  get viewedIds() {
    const viewed = this.revealed ? this.index + 1 : this.index;
    return this.cards.slice(0, viewed).map((card) => card.expression_id);
  }

  reveal() {
    this.revealed = true;
  }

  /** Move past the revealed card; false when it was the last one. */
  next() {
    if (!this.revealed || this.isLast) return false;
    this.index += 1;
    this.revealed = false;
    return true;
  }

  finishPayload({ now = Date.now() } = {}) {
    return {
      expression_ids: this.viewedIds,
      expressions_total: this.total,
      duration_seconds: Math.max(0, Math.round((now - this.startedAt) / 1000)),
    };
  }
}

/** One review session: every answer is stored at once, counts feed the summary. */
export class ReviewSession {
  constructor(cards) {
    this.cards = cards;
    this.index = 0;
    this.remembered = 0;
    this.forgot = 0;
  }

  get total() {
    return this.cards.length;
  }

  get current() {
    return this.cards[this.index];
  }

  /** True once every card has been answered or skipped. */
  get done() {
    return this.index >= this.cards.length;
  }

  /** Store the learner's answer and advance; true when the session is over. */
  answer(remembered) {
    if (remembered) this.remembered += 1;
    else this.forgot += 1;
    this.index += 1;
    return this.done;
  }

  /** Leave a card that can no longer be answered out of the session. */
  skip() {
    this.index += 1;
    return this.done;
  }

  summary() {
    return { remembered: this.remembered, forgot: this.forgot };
  }
}

// ---------------------------------------------------------------------------
// Profile form
// ---------------------------------------------------------------------------

/** The stored profile as form values (times as "HH:MM"). */
export function profileToDraft(profile) {
  return {
    native_language: profile.native_language,
    target_language: profile.target_language,
    level: profile.level,
    learning_goal: profile.learning_goal,
    topics: [...profile.topics],
    preferred_accent: profile.preferred_accent,
    daily_study_minutes: profile.daily_study_minutes,
    new_items_per_day: profile.new_items_per_day,
    lesson_time: formatTime(profile.lesson_time),
    review_time: formatTime(profile.review_time),
    timezone: profile.timezone,
  };
}

/** A full profile payload (what PUT /profile expects) from form values. */
export function buildProfilePayload(draft) {
  return {
    native_language: draft.native_language,
    target_language: draft.target_language,
    level: draft.level,
    learning_goal: draft.learning_goal,
    topics: [...draft.topics],
    preferred_accent: draft.preferred_accent,
    daily_study_minutes: Number(draft.daily_study_minutes),
    new_items_per_day: Number(draft.new_items_per_day),
    lesson_time: formatTime(draft.lesson_time),
    review_time: formatTime(draft.review_time),
    timezone: String(draft.timezone ?? "").trim(),
  };
}

function sameValue(left, right) {
  if (Array.isArray(left) || Array.isArray(right)) {
    return JSON.stringify(left) === JSON.stringify(right);
  }
  return left === right;
}

/** The subset of `fields` whose value differs between the form and the stored profile. */
export function changedFields(draft, profile, fields) {
  const next = buildProfilePayload(draft);
  const current = buildProfilePayload(profileToDraft(profile));
  const patch = {};
  for (const field of fields) {
    if (!sameValue(next[field], current[field])) patch[field] = next[field];
  }
  return patch;
}

// ---------------------------------------------------------------------------
// Error messages
// ---------------------------------------------------------------------------

/** A message for a 422 detail list, naming the fields to fix; null if unusable. */
export function validationMessage(detail, labels = {}) {
  if (!Array.isArray(detail) || detail.length === 0) return null;
  const names = [];
  for (const item of detail) {
    const location = Array.isArray(item?.loc) ? item.loc : [];
    const field = location[location.length - 1];
    const name = labels[field] ?? (location[0] === "body" ? String(field) : null);
    if (name && !names.includes(name)) names.push(name);
  }
  if (names.length === 0) return "Проверьте введённые значения.";
  const quoted = names.map((name) => `«${name}»`);
  return names.length === 1
    ? `Проверьте поле ${quoted[0]}`
    : `Проверьте поля: ${quoted.join(", ")}`;
}

/** A human-readable reason for a failed request. */
export function apiErrorMessage(error, fallback = "Не получилось. Попробуйте ещё раз.", labels = {}) {
  if (!(error instanceof ApiError)) return fallback;
  if (error.kind === "network") {
    return "Нет соединения с сервером. Проверьте интернет и попробуйте ещё раз.";
  }
  if (error.status === 401) {
    return "Ссылка для входа больше не действует. Получите новую: команда /web в боте.";
  }
  if (error.status === 404) {
    return "Не найдено. Возможно, данные изменились — обновите страницу.";
  }
  if (error.status === 422) {
    return validationMessage(error.detail, labels) ?? "Проверьте введённые значения.";
  }
  if (error.status === 429) {
    return "Слишком много запросов — подождите немного.";
  }
  if (error.status >= 500) {
    return "Сервис временно недоступен. Попробуйте чуть позже.";
  }
  return fallback;
}
