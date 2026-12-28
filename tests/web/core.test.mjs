// Unit tests of the web client's pure logic (app/web/static/core.js).
//
// Run: node --test tests/web/*.test.mjs   (Node >= 18, no npm dependencies)
//
// The module is loaded from its source text: core.js is an ES module
// without a package.json next to it, and a data: URL imports it as ESM
// whatever the file extension says.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(
  new URL("../../app/web/static/core.js", import.meta.url),
  "utf8",
);
const core = await import(`data:text/javascript,${encodeURIComponent(source)}`);

const at = (iso) => new Date(iso);

test("parseHashToken reads the token out of the login link", () => {
  assert.equal(core.parseHashToken("#token=alex_abc-DEF_123"), "alex_abc-DEF_123");
  assert.equal(core.parseHashToken("#/lesson?token=alex_abc-DEF_123"), "alex_abc-DEF_123");
  assert.equal(core.parseHashToken("token=alex_abc"), "alex_abc");
});

test("parseHashToken refuses anything that is not a clean token", () => {
  assert.equal(core.parseHashToken(""), null);
  assert.equal(core.parseHashToken("#/settings"), null);
  assert.equal(core.parseHashToken("#token="), null);
  assert.equal(core.parseHashToken("#token=has%20space"), null);
  assert.equal(core.parseHashToken(`#token=${"a".repeat(129)}`), null);
  assert.equal(core.parseHashToken(null), null);
});

test("cleanToken trims and validates pasted tokens", () => {
  assert.equal(core.cleanToken("  alex_abc  "), "alex_abc");
  assert.equal(core.cleanToken(""), null);
  assert.equal(core.cleanToken(undefined), null);
  assert.equal(core.cleanToken("two words"), null);
});

test("parseTime and formatTime normalise the API's HH:MM:SS", () => {
  assert.equal(core.parseTime("08:05"), 485);
  assert.equal(core.parseTime("19:00:00"), 1140);
  assert.equal(core.parseTime("0:00"), 0);
  assert.equal(core.parseTime("24:00"), null);
  assert.equal(core.parseTime("12:60"), null);
  assert.equal(core.parseTime("soon"), null);
  assert.equal(core.parseTime(null), null);
  assert.equal(core.formatTime("08:05:00"), "08:05");
  assert.equal(core.formatTime("9:5"), "");
  assert.equal(core.formatTime(""), "");
});

test("minutesInZone follows the zone's offset and daylight saving", () => {
  const january = at("2026-01-15T10:20:00Z");
  const july = at("2026-07-15T10:20:00Z");
  assert.equal(core.minutesInZone(january, "UTC"), 620);
  assert.equal(core.minutesInZone(january, "Europe/Moscow"), 800);
  assert.equal(core.minutesInZone(january, "America/New_York"), 320);
  assert.equal(core.minutesInZone(july, "America/New_York"), 380);
  // 21:05 UTC is 10:05 next day in Auckland (UTC+13 in January).
  assert.equal(core.minutesInZone(at("2026-01-15T21:05:00Z"), "Pacific/Auckland"), 605);
  // Midnight stays 0 (never "24").
  assert.equal(core.minutesInZone(at("2026-01-15T21:00:00Z"), "Europe/Moscow"), 0);
});

test("minutesInZone rejects unknown zones", () => {
  assert.throws(() => core.minutesInZone(at("2026-01-15T10:20:00Z"), "Mars/Olympus"), RangeError);
  assert.equal(core.isValidTimeZone("Mars/Olympus"), false);
  assert.equal(core.isValidTimeZone(""), false);
  assert.equal(core.isValidTimeZone("Europe/Berlin"), true);
});

test("browserTimeZone returns a zone the clock can use", () => {
  assert.equal(core.isValidTimeZone(core.browserTimeZone()), true);
});

test("minutesUntil wraps around midnight and tolerates a missing target", () => {
  assert.equal(core.minutesUntil(10, 20), 10);
  assert.equal(core.minutesUntil(1430, 10), 20);
  assert.equal(core.minutesUntil(300, 300), 0);
  assert.equal(core.minutesUntil(300, null), null);
});

const schedule = { lesson_time: "08:00", review_time: "19:00", timezone: "Europe/Moscow" };

test("scheduleState names the next slot of the day in the learner's zone", () => {
  // 03:00 in Moscow: both slots are ahead.
  const early = core.scheduleState(schedule, at("2026-01-15T00:00:00Z"));
  assert.deepEqual(early.next, { kind: "lesson", inMinutes: 300 });
  assert.equal(early.reviewIn, 960);
  // 12:00 in Moscow: the lesson is done, the review is next.
  const midday = core.scheduleState(schedule, at("2026-01-15T09:00:00Z"));
  assert.deepEqual(midday.next, { kind: "review", inMinutes: 420 });
  // 21:00 in Moscow: both are over, tomorrow's lesson is next.
  const evening = core.scheduleState(schedule, at("2026-01-15T18:00:00Z"));
  assert.deepEqual(evening.next, { kind: "lesson", inMinutes: 660 });
  // Exactly at the slot: zero minutes.
  assert.equal(core.scheduleState(schedule, at("2026-01-15T05:00:00Z")).lessonIn, 0);
});

test("scheduleState crosses the date line and daylight saving", () => {
  // 10:30 UTC is 23:30 the same day in Auckland (UTC+13 in January).
  const auckland = core.scheduleState(
    { ...schedule, timezone: "Pacific/Auckland" },
    at("2026-01-15T10:30:00Z"),
  );
  assert.equal(auckland.nowMinutes, 23 * 60 + 30);
  assert.deepEqual(auckland.next, { kind: "lesson", inMinutes: 510 });

  // 12:30 UTC is already tomorrow (01:30) in Auckland: the local date
  // runs ahead of UTC's.
  const pastMidnight = core.scheduleState(
    { ...schedule, timezone: "Pacific/Auckland" },
    at("2026-01-15T12:30:00Z"),
  );
  assert.equal(pastMidnight.nowMinutes, 60 + 30);
});

test("scheduleState falls back to UTC for an unknown zone", () => {
  const broken = core.scheduleState(
    { ...schedule, timezone: "Mars/Olympus" },
    at("2026-01-15T09:00:00Z"),
  );
  assert.equal(broken.nowMinutes, 540);
  assert.deepEqual(broken.next, { kind: "review", inMinutes: 600 });
});

test("isSlotOpen covers the minutes before a slot and an hour after it", () => {
  const moscow = (iso) => core.scheduleState(schedule, at(iso));
  // 07:54 in Moscow: the lesson is in six minutes — not yet.
  assert.equal(core.isSlotOpen(moscow("2026-01-15T04:54:00Z").lessonIn), false);
  // 07:56, 08:00 (exactly) and 08:20: open.
  assert.equal(core.isSlotOpen(moscow("2026-01-15T04:56:00Z").lessonIn), true);
  assert.equal(core.isSlotOpen(moscow("2026-01-15T05:00:00Z").lessonIn), true);
  assert.equal(core.isSlotOpen(moscow("2026-01-15T05:20:00Z").lessonIn), true);
  // 09:00 (an hour later) is still open, 09:01 is not — until tomorrow's window.
  assert.equal(core.isSlotOpen(moscow("2026-01-15T06:00:00Z").lessonIn), true);
  assert.equal(core.isSlotOpen(moscow("2026-01-15T06:01:00Z").lessonIn), false);
  // The review slot is independent of the lesson one.
  assert.equal(core.isSlotOpen(moscow("2026-01-15T05:00:00Z").reviewIn), false);
  assert.equal(core.isSlotOpen(moscow("2026-01-15T15:58:00Z").reviewIn), true);
  assert.equal(core.isSlotOpen(null), false);
  assert.equal(core.isSlotOpen(undefined), false);
});

test("nextSlotText says which slot is open, else the nearest one", () => {
  // 03:00 in Moscow: both ahead, the lesson is nearest.
  assert.equal(
    core.nextSlotText(core.scheduleState(schedule, at("2026-01-15T00:00:00Z"))),
    "урок через 5 ч",
  );
  // 08:20: the lesson slot is open, although the nearest future slot is the review.
  assert.equal(
    core.nextSlotText(core.scheduleState(schedule, at("2026-01-15T05:20:00Z"))),
    "урок сейчас",
  );
  // 10:00: the lesson window is over, the review is next.
  assert.equal(
    core.nextSlotText(core.scheduleState(schedule, at("2026-01-15T07:00:00Z"))),
    "повторение через 9 ч",
  );
  // 19:30: the review slot is open.
  assert.equal(
    core.nextSlotText(core.scheduleState(schedule, at("2026-01-15T16:30:00Z"))),
    "повторение сейчас",
  );
  // Three minutes before the review slot it already reads "сейчас".
  assert.equal(
    core.nextSlotText(core.scheduleState(schedule, at("2026-01-15T15:57:00Z"))),
    "повторение сейчас",
  );
  // Without times there is nothing to name.
  assert.equal(core.nextSlotText({ lessonIn: null, reviewIn: null, next: null }), null);
});

test("formatDuration and pluralDays render Russian durations", () => {
  assert.equal(core.formatDuration(0), "сейчас");
  assert.equal(core.formatDuration(4), "сейчас");
  assert.equal(core.formatDuration(5), "через 5 мин");
  assert.equal(core.formatDuration(125), "через 2 ч 5 мин");
  assert.equal(core.formatDuration(120), "через 2 ч");
  assert.equal(core.pluralDays(1), "1 день");
  assert.equal(core.pluralDays(2), "2 дня");
  assert.equal(core.pluralDays(5), "5 дней");
  assert.equal(core.pluralDays(11), "11 дней");
  assert.equal(core.pluralDays(21), "21 день");
  assert.equal(core.pluralDays(22), "22 дня");
  assert.equal(core.nextReviewLabel(1), "завтра");
  assert.equal(core.nextReviewLabel(6), "через 6 дней");
});

test("formatDateTime renders in the given zone and survives a bad one", () => {
  const text = core.formatDateTime("2026-01-15T10:20:00Z", "Europe/Moscow");
  assert.match(text, /15/);
  assert.match(text, /13:20/);
  assert.equal(core.formatDateTime("not a date", "UTC"), "");
  assert.match(core.formatDateTime("2026-01-15T10:20:00Z", "Mars/Olympus"), /2026-01-15/);
});

test("recentDayKeys ends today, oldest first", () => {
  assert.deepEqual(core.recentDayKeys(3, at("2026-12-30T23:30:00Z")), [
    "2026-12-28",
    "2026-12-29",
    "2026-12-30",
  ]);
  assert.equal(core.recentDayKeys(30).length, 30);
});

test("greeting follows the local hour", () => {
  assert.equal(core.greeting(300), "Доброй ночи");
  assert.equal(core.greeting(420), "Доброе утро");
  assert.equal(core.greeting(900), "Добрый день");
  assert.equal(core.greeting(1200), "Добрый вечер");
});

const cards = [
  { expression_id: 11, text: "one" },
  { expression_id: 22, text: "two" },
  { expression_id: 33, text: "three" },
];

test("LessonSession reveals, advances and reports the viewed cards", () => {
  const lesson = new core.LessonSession(cards, { now: 1000 });
  assert.equal(lesson.total, 3);
  assert.equal(lesson.current.expression_id, 11);
  assert.equal(lesson.isLast, false);
  // Nothing is viewed before the first answer is revealed.
  assert.deepEqual(lesson.viewedIds, []);

  // A card cannot be skipped without revealing it.
  assert.equal(lesson.next(), false);
  assert.equal(lesson.index, 0);

  lesson.reveal();
  assert.deepEqual(lesson.viewedIds, [11]);
  assert.equal(lesson.next(), true);
  assert.equal(lesson.current.expression_id, 22);
  assert.equal(lesson.revealed, false);
  // Card 22 is shown but not answered yet.
  assert.deepEqual(lesson.viewedIds, [11]);

  lesson.reveal();
  assert.equal(lesson.next(), true);
  assert.equal(lesson.isLast, true);
  lesson.reveal();
  assert.equal(lesson.next(), false);
  assert.deepEqual(lesson.viewedIds, [11, 22, 33]);
  assert.deepEqual(lesson.finishPayload({ now: 46000 }), {
    expression_ids: [11, 22, 33],
    expressions_total: 3,
    duration_seconds: 45,
  });
});

test("LessonSession keeps a clock that never went backwards", () => {
  const lesson = new core.LessonSession(cards, { now: 5000 });
  lesson.reveal();
  assert.equal(lesson.finishPayload({ now: 1000 }).duration_seconds, 0);
});

test("ReviewSession counts answers until every card is done", () => {
  const review = new core.ReviewSession(cards);
  assert.equal(review.total, 3);
  assert.equal(review.done, false);
  assert.equal(review.current.expression_id, 11);

  assert.equal(review.answer(true), false);
  assert.equal(review.current.expression_id, 22);
  assert.equal(review.answer(false), false);
  assert.equal(review.current.expression_id, 33);
  assert.equal(review.answer(true), true);
  assert.equal(review.done, true);
  assert.equal(review.current, undefined);
  assert.deepEqual(review.summary(), { remembered: 2, forgot: 1 });
});

test("ReviewSession can leave out a card that can no longer be answered", () => {
  const single = new core.ReviewSession(cards.slice(0, 1));
  assert.equal(single.skip(), true);
  assert.deepEqual(single.summary(), { remembered: 0, forgot: 0 });
});

const profile = {
  native_language: "ru",
  target_language: "en",
  level: "A2",
  learning_goal: "travel",
  topics: ["travel", "work"],
  preferred_accent: "us",
  daily_study_minutes: 15,
  new_items_per_day: 5,
  lesson_time: "08:00:00",
  review_time: "19:00:00",
  timezone: "Europe/Moscow",
};

test("profileToDraft and buildProfilePayload round-trip the profile", () => {
  const draft = core.profileToDraft(profile);
  assert.equal(draft.lesson_time, "08:00");
  assert.deepEqual(core.buildProfilePayload(draft), {
    native_language: "ru",
    target_language: "en",
    level: "A2",
    learning_goal: "travel",
    topics: ["travel", "work"],
    preferred_accent: "us",
    daily_study_minutes: 15,
    new_items_per_day: 5,
    lesson_time: "08:00",
    review_time: "19:00",
    timezone: "Europe/Moscow",
  });
});

test("buildProfilePayload turns form strings into the API's types", () => {
  const payload = core.buildProfilePayload({
    ...core.ONBOARDING_DEFAULTS,
    native_language: "ru",
    target_language: "es",
    daily_study_minutes: "30",
    new_items_per_day: "7",
    timezone: " Asia/Tbilisi ",
  });
  assert.equal(payload.daily_study_minutes, 30);
  assert.equal(payload.new_items_per_day, 7);
  assert.equal(payload.timezone, "Asia/Tbilisi");
  assert.deepEqual(payload.topics, []);
});

test("changedFields returns only what the form actually changed", () => {
  const draft = { ...core.profileToDraft(profile), level: "B1", lesson_time: "09:30" };
  // "08:00:00" and "08:00" are the same value.
  assert.deepEqual(core.changedFields(core.profileToDraft(profile), profile, core.PROFILE_FIELDS), {});
  assert.deepEqual(core.changedFields(draft, profile, core.PROFILE_FIELDS), {
    level: "B1",
    lesson_time: "09:30",
  });
  // A section that does not own a field never sends it.
  assert.deepEqual(core.changedFields(draft, profile, ["target_language", "timezone"]), {});
  // Topics are compared as lists.
  const topics = { ...core.profileToDraft(profile), topics: ["work", "travel"] };
  assert.deepEqual(core.changedFields(topics, profile, ["topics"]), {
    topics: ["work", "travel"],
  });
});

test("validationMessage names the fields to fix", () => {
  const labels = { daily_study_minutes: "Время в день", timezone: "Часовой пояс" };
  const detail = [
    { loc: ["body", "timezone"], msg: "bad" },
    { loc: ["body", "daily_study_minutes"], msg: "bad" },
    { loc: ["body", "timezone"], msg: "bad again" },
  ];
  assert.equal(
    core.validationMessage(detail, labels),
    "Проверьте поля: «Часовой пояс», «Время в день»",
  );
  assert.equal(
    core.validationMessage([{ loc: ["body", "daily_study_minutes"] }], labels),
    "Проверьте поле «Время в день»",
  );
  assert.equal(core.validationMessage([{ loc: ["body", "something"] }], labels), "Проверьте поле «something»");
  assert.equal(core.validationMessage([{ loc: ["path", "lesson_ref"] }], labels), "Проверьте введённые значения.");
  assert.equal(core.validationMessage("not a list", labels), null);
  assert.equal(core.validationMessage([], labels), null);
});

test("apiErrorMessage explains every failure the site can meet", () => {
  assert.equal(
    core.apiErrorMessage(new core.ApiError(0, "Failed to fetch", "network")),
    "Нет соединения с сервером. Проверьте интернет и попробуйте ещё раз.",
  );
  assert.match(core.apiErrorMessage(new core.ApiError(401)), /команда \/web в боте/);
  assert.match(core.apiErrorMessage(new core.ApiError(404)), /обновите страницу/);
  assert.match(core.apiErrorMessage(new core.ApiError(429)), /Подождите|подождите/);
  assert.match(core.apiErrorMessage(new core.ApiError(503)), /временно недоступен/);
  assert.equal(core.apiErrorMessage(new core.ApiError(418), "Свой текст"), "Свой текст");
  assert.equal(core.apiErrorMessage(new TypeError("boom"), "Свой текст"), "Свой текст");
  assert.equal(
    core.apiErrorMessage(new core.ApiError(422, [{ loc: ["body", "level"] }]), "x", { level: "Уровень" }),
    "Проверьте поле «Уровень»",
  );
});
