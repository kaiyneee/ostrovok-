"use strict";

const $ = (id) => document.getElementById(id);
const LABELS = {
  origin: "Откуда", destinations: "Куда", date_from: "Заезд", date_to: "Выезд", month: "Месяц", exact_dates: "Точные даты заезда и выезда",
  nights: "Ночей", adults: "Взрослых", children_ages: "Дети, лет", pets: "Животные", pet_details: "Питомцы",
  budget_total_rub: "Общий бюджет", budget_per_night_rub: "Бюджет за ночь", budget_level: "Уровень бюджета", max_travel_hours: "В дороге, до ч",
  wishes: "Пожелания", direct_only: "Прямой маршрут", transport_mode: "Транспорт", refundable: "Возврат", meal: "Питание",
  max_transfer_minutes: "Трансфер, до мин", warm_sea: "Тёплое море", accessible: "Доступная среда", rooms: "Номеров", children_count: "Детей",
  hotel_priority: "Что важнее в отеле", max_hotel_distance_km: "До центра, не более км"
};
const REQUEST_LABELS = { early_checkin: "Ранний заезд", early_check_in: "Ранний заезд", change_dates: "Изменение дат", transfer: "Трансфер", reminder: "Напоминание" };
const REQUEST_HINTS = {
  early_checkin: "Например: приезжаем в 09:00, хотим заселиться раньше.",
  change_dates: "Например: перенести заезд и выезд на два дня позже.",
  transfer: "Например: нужен трансфер от аэропорта, 2 взрослых и ребёнок.",
  reminder: "Например: напомнить за сутки до выезда. В демо уведомление не отправляется."
};
const emptyState = () => ({ brief: {}, options: [], selected: null, booking: null, bookings: [], revision: 0, preferences: {} });
let state = emptyState();
let sessionId = null;
let messages = [];
let provider = null;
let busy = false;
let loaded = false;
let showAllOptions = false;
let showMoreOptions = false;
let compareOpen = false;
let consentKey = null;
let requestType = null;
let lastFailed = null;
try { sessionId = localStorage.getItem("session_id"); } catch (_) { /* Работаем в текущей сессии без localStorage. */ }
if (sessionId === "undefined" || sessionId === "null") sessionId = null;

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}
function money(value) {
  if (value === null || value === undefined || value === "") return "Цена уточняется";
  const amount = Number(value);
  return Number.isFinite(amount) ? new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(amount) + " ₽" : "Цена уточняется";
}
function date(value, withTime = false) {
  if (!value) return "Дата уточняется";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  const local = String(value).match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/);
  if (withTime && local) {
    const calendarDate = new Date(Date.UTC(Number(local[1]), Number(local[2]) - 1, Number(local[3])));
    const label = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", timeZone: "UTC" }).format(calendarDate);
    const offset = local[5] === "Z" ? "UTC" : local[5] ? "UTC" + local[5] : "местное время";
    return label + ", " + local[4] + " (" + offset + ")";
  }
  return new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", timeZone: "UTC" }).format(parsed);
}
function dateRange(from, to) { return from && to ? date(from) + " — " + date(to) : from ? "С " + date(from) : "Даты уточняются"; }
function plural(number, forms) { const n = Math.abs(Number(number)) % 100, n1 = n % 10; return forms[n > 10 && n < 20 ? 2 : n1 > 1 && n1 < 5 ? 1 : n1 === 1 ? 0 : 2]; }
function travellers(brief = state.brief || {}) {
  const parts = [];
  if (brief.adults) parts.push(brief.adults + " " + plural(brief.adults, ["взрослый", "взрослых", "взрослых"]));
  const children = brief.children_count ?? (Array.isArray(brief.children_ages) ? brief.children_ages.length : 0);
  if (children) parts.push(children + " " + plural(children, ["ребёнок", "ребёнка", "детей"]));
  if (brief.pets && (!Array.isArray(brief.pets) || brief.pets.length)) parts.push("с питомцем");
  return parts.join(" · ") || "Состав путешественников уточняется";
}
function isEmpty(value) { return value === null || value === undefined || value === "" || (Array.isArray(value) && !value.length); }
function safeList(value) { return Array.isArray(value) ? value.filter((item) => typeof item === "string" && item.trim()) : []; }
function duration(value) { return value != null && Number.isFinite(Number(value)) ? String(Number(value)).replace(".", ",") + " ч" : "Время уточняется"; }
function transportLabel(value) { return ({ any: "Любой транспорт", flight: "Самолёт", plane: "Самолёт", air: "Самолёт", rail: "Поезд", train: "Поезд", bus: "Автобус", car: "Автомобиль", flight_direct: "Прямой перелёт", direct_flight: "Прямой перелёт" })[value] || value || "Транспорт"; }
function mealLabel(value) { return ({ breakfast: "Завтрак", breakfast_included: "Завтрак включён", all_inclusive: "Всё включено", half_board: "Завтрак и ужин", full_board: "Полный пансион", room_only: "Без питания", none: "Без питания", BB: "Завтрак", HB: "Завтрак и ужин", FB: "Полный пансион", AI: "Всё включено" })[value] || value || "Питание уточняется"; }
function isHotelOnly(option) { return option?.kind === "hotel_only"; }
function hotelMode() { return isHotelOnly(state.selected || state.options[0]); }
function hotelDistance(hotel = {}) {
  const value = hotel.distance_to_center_km ?? hotel.distance_to_center;
  return typeof value === "number" && Number.isFinite(value) ? new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(value) + " км от центра" : "До центра: нет данных";
}
function hotelQuiet(hotel = {}) { return hotel.quiet === true ? "Тишина заявлена источником" : hotel.quiet === false ? "Источник не отмечает тишину" : "Тишина: нет данных"; }
function hotelAmenities(hotel = {}) {
  const labels = { wifi: "Wi-Fi", parking: "Парковка", pool: "Бассейн", spa: "Спа", gym: "Спортзал", restaurant: "Ресторан", breakfast: "Завтрак", air_conditioning: "Кондиционер", elevator: "Лифт", family_rooms: "Семейные номера" };
  const amenities = safeList(hotel.amenities);
  return amenities.length ? amenities.map((value) => labels[value] || value).join(", ") : "Удобства: нет данных";
}
function optionNights(option) {
  const quoted = option.pricing?.hotel?.nights;
  if (Number.isInteger(quoted) && quoted > 0) return quoted;
  const from = option.dates?.check_in, to = option.dates?.check_out;
  const difference = from && to ? Math.round((Date.parse(to) - Date.parse(from)) / 86400000) : NaN;
  return Number.isFinite(difference) && difference > 0 ? difference : null;
}
function optionPriceCaption(option) {
  if (!isHotelOnly(option)) return option.is_estimate ? "Предварительно · условия уточняются" : "За всех · дорога, отель, трансфер";
  const nights = optionNights(option);
  return "Проживание всех гостей · " + (nights ? nights + " " + plural(nights, ["ночь", "ночи", "ночей"]) : "все ночи") + (option.is_estimate ? " · предварительно" : "");
}
function weatherSource(weather, field) { return weather?.field_sources?.[field] || weather?.provenance?.[field] || {}; }
function weatherYear(source) {
  const from = String(source.coverage?.start_date || "").match(/^(\d{4})-/);
  const to = String(source.coverage?.end_date || "").match(/^(\d{4})-/);
  return from && to && from[1] === to[1] ? from[1] : "";
}
function temperature(value) { return typeof value === "number" && Number.isFinite(value) ? new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(value) + " °C" : null; }
function weatherFieldText(weather, field, includeName = true) {
  const source = weatherSource(weather, field), value = temperature(weather?.[field]);
  const name = includeName ? (field === "air" ? "Воздух: " : "Вода: ") : "";
  if (value === null || source.kind === "no_data") return name + "нет данных";
  if (source.kind === "real" && source.data_type === "historical_reanalysis") return name + value + " · реанализ" + (weatherYear(source) ? " " + weatherYear(source) : "") + ", не прогноз";
  if (source.kind === "real") return name + value + " · открытые данные";
  if (source.kind === "synthetic") return name + value + " · демооценка";
  return name + value + " · источник не указан";
}
function safeWeatherUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password && ["open-meteo.com", "archive-api.open-meteo.com"].includes(url.hostname) ? url.href : null;
  } catch (_) { return null; }
}
function renderSelectedWeather(weather) {
  let section = $("selected-weather");
  if (!section) { section = node("section", "selected-weather"); section.id = "selected-weather"; $("timeline").after(section); }
  section.replaceChildren(); section.hidden = !weather; if (!weather) return;
  section.append(node("h3", "", "Погода · ориентир по сезону"));
  const fields = node("div", "weather-fields");
  ["air", "water"].forEach((field) => {
    const source = weatherSource(weather, field), item = node("p", "weather-field" + (source.kind === "real" ? " weather-field-real" : ""));
    item.append(node("span", "weather-field-label", field === "air" ? "Воздух" : "Вода"), node("strong", "", temperature(weather[field]) || "Нет данных"));
    const origin = source.kind === "real" && source.data_type === "historical_reanalysis" ? "Исторический реанализ" + (weatherYear(source) ? " " + weatherYear(source) : "")
      : source.kind === "real" ? "Открытые данные" : source.kind === "synthetic" ? "Демо · синтетическая оценка" : source.kind === "no_data" || weather[field] == null ? "Нет данных" : "Источник не указан";
    item.append(node("span", "weather-origin", origin)); fields.append(item);
  });
  section.append(fields);
  if (weather.label) section.append(node("p", "weather-description", weather.label));
  const air = weatherSource(weather, "air"), href = safeWeatherUrl(air.url);
  if (air.kind === "real") {
    const attribution = node("div", "weather-source");
    if (href) { const link = node("a", "", "Источник: " + (air.source || "Open-Meteo") + " ↗"); link.href = href; link.target = "_blank"; link.rel = "noopener noreferrer"; attribution.append(link); }
    else attribution.append(node("span", "", "Источник: " + (air.source || "не указан")));
    if (air.retrieved_at) { const retrieved = new Date(air.retrieved_at); if (!Number.isNaN(retrieved.getTime())) attribution.append(node("span", "", "Получено " + new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }).format(retrieved))); }
    section.append(attribution);
    if (air.note) section.append(node("p", "weather-method-note", air.note));
  }
}
function formatValue(key, value) {
  if (isEmpty(value)) return "Не указано";
  if (key === "budget_total_rub" || key === "budget_per_night_rub") return money(value);
  if (key === "date_from" || key === "date_to") return date(value);
  if (key === "meal") return mealLabel(value);
  if (key === "transport_mode") return transportLabel(value);
  if (key === "budget_level") return ({ low: "Экономный", mid: "Средний", high: "Высокий" })[value] || String(value);
  if (key === "hotel_priority") return ({ balanced: "Баланс условий", price: "Цена", comfort: "Комфорт", location: "Расположение", quiet: "Тишина" })[value] || String(value);
  if (key === "month" && Number(value) >= 1 && Number(value) <= 12) return new Intl.DateTimeFormat("ru-RU", { month: "long", timeZone: "UTC" }).format(new Date(Date.UTC(2026, Number(value) - 1, 1)));
  if (key === "pets" && Array.isArray(value)) return value.map((v) => ({ dog: "Собака", cat: "Кошка" })[v] || v).join(", ");
  if (key === "pet_details" && Array.isArray(value)) return value.map((pet) => ({ dog: "Собака", cat: "Кошка" })[pet.species] + (pet.weight_kg != null ? ", " + pet.weight_kg + " кг" : ", вес уточняется")).join("; ");
  if (typeof value === "boolean") return value ? "Да" : "Нет";
  if (Array.isArray(value)) return value.map((v) => typeof v === "object" ? JSON.stringify(v) : String(v)).join(", ");
  if (typeof value === "object") return Object.entries(value).map(([k, v]) => (LABELS[k] || k) + ": " + String(v)).join(", ");
  return String(value);
}
function button(label, className, onClick) { const el = node("button", className, label); el.type = "button"; el.addEventListener("click", onClick); return el; }
function setView(view) {
  $("workspace").dataset.mobileView = view;
  ["chat", "trip"].forEach((name) => { $("tab-" + name).classList.toggle("active", view === name); if (view === name) $("tab-" + name).setAttribute("aria-current", "page"); else $("tab-" + name).removeAttribute("aria-current"); });
  if (view === "chat") requestAnimationFrame(() => { if (messages.length) scrollChat(); else $("messages").scrollTop = 0; });
}
function scrollChat() { $("messages").scrollTop = $("messages").scrollHeight; }
function scrollToSection(id) { setView("trip"); requestAnimationFrame(() => $(id).scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" })); }
function compose(text) { if (busy) return; setView("chat"); $("input").value = text; $("input").focus(); resizeInput(); }
function checkoutBlocked() { return Boolean(state.selected?.is_estimate || state.selected?.checkout_missing?.length); }
function activeBooking() { return state.booking && (state.stage === "booked" || (!state.stage && (!state.selected || state.booking.quote_id === state.selected.id))) ? state.booking : null; }
function hasBrief() { return Object.entries(state.brief).some(([key, value]) => Object.prototype.hasOwnProperty.call(LABELS, key) && !["direct_only", "transport_mode", "assumptions"].includes(key) && !(key === "hotel_priority" && value === "balanced") && !isEmpty(value) && value !== false); }
function updateCheckoutButton() { $("confirm-booking").disabled = busy || !state.selected || Boolean(activeBooking()) || checkoutBlocked() || !$("purchase-consent").checked; }
function setBusy(value, label) {
  busy = value;
  $("request-progress").hidden = !value;
  if (label) $("progress-label").textContent = label;
  $("input").disabled = value; $("send").disabled = value;
  document.querySelectorAll("[data-mutation], [data-prompt], [data-request], .quick-prompt, .select-option").forEach((el) => { el.disabled = value || (el.classList.contains("select-option") && el.dataset.optionId === state.selected?.id); });
  $("edit-brief").disabled = value; $("change-selection").disabled = value;
  $("purchase-consent").disabled = value || checkoutBlocked();
  updateCheckoutButton(); $("composer").setAttribute("aria-busy", String(value));
}
function clearError() { $("error-box").hidden = true; lastFailed = null; }
function showError(error, operation) {
  lastFailed = operation;
  const uncertain = operation?.kind === "action" && ["confirm_booking", "post_booking"].includes(operation.action) && (!error.status || error.status >= 500);
  $("error-message").textContent = uncertain ? "Ответ не получен. Проверьте состояние поездки перед повторным действием: демозаказ или запрос мог сохраниться." : error.message || "Не удалось связаться с сервером. Попробуйте ещё раз.";
  $("retry").textContent = uncertain || operation?.kind === "load" ? "Обновить состояние" : "Повторить";
  $("error-box").hidden = false;
}
async function api(path, payload, timeout = 90000) {
  const controller = new AbortController(), timer = setTimeout(() => controller.abort(), timeout);
  try {
    const res = await fetch(path, { method: payload ? "POST" : "GET", credentials: "same-origin", signal: controller.signal, headers: payload ? { "Content-Type": "application/json" } : {}, ...(payload ? { body: JSON.stringify(payload) } : {}) });
    let data;
    try { data = await res.json(); } catch (_) { throw new Error("Сервер вернул непонятный ответ. Попробуйте обновить состояние."); }
    if (!res.ok) { const detail = typeof data.message === "string" ? data.message : typeof data.error === "string" ? data.error : "Не удалось выполнить запрос."; const error = new Error(detail.slice(0, 350)); error.status = res.status; if (data.state) error.envelope = data; throw error; }
    return data;
  } catch (error) { if (error.name === "AbortError") throw new Error("Ответ занимает слишком много времени. Попробуйте ещё раз."); if (error instanceof TypeError) throw new Error("Не удалось связаться с сервером. Проверьте подключение."); throw error; }
  finally { clearTimeout(timer); }
}
function statePath(path = "/api/state") { return path + (sessionId ? "?session_id=" + encodeURIComponent(sessionId) : ""); }
function applyEnvelope(data, options = {}) {
  if (!data || !data.state || typeof data.state !== "object") throw new Error("Сервер не прислал состояние поездки. Попробуйте обновить страницу.");
  if (typeof data.session_id === "string" && data.session_id) { sessionId = data.session_id; try { localStorage.setItem("session_id", sessionId); } catch (_) { /* Продолжаем текущую сессию. */ } }
  state = { ...emptyState(), ...data.state };
  if (!state.brief || typeof state.brief !== "object") state.brief = {};
  if (!Array.isArray(state.options)) state.options = [];
  if (!Array.isArray(state.bookings)) state.bookings = [];
  if (data.provider) provider = data.provider;
  if (Array.isArray(data.messages)) {
    const previous = messages;
    messages = data.messages.filter((m) => ["user", "assistant"].includes(m.role) && typeof m.content === "string").map((m) => {
      const tools = Array.isArray(m.tool_events) ? m.tool_events : previous.find((old) => old.role === m.role && old.content === m.content && old.tools)?.tools;
      return { role: m.role, content: m.content, ...(tools ? { tools } : {}) };
    });
    if (typeof data.reply === "string" && data.reply && messages.at(-1)?.content !== data.reply) messages.push({ role: "assistant", content: data.reply });
  } else if (typeof data.reply === "string" && data.reply) messages.push({ role: "assistant", content: data.reply });
  const events = data.tool_events || (options.restoring ? state.tool_events : null);
  if (Array.isArray(events) && events.length) { const lastAssistant = [...messages].reverse().find((m) => m.role === "assistant"); if (lastAssistant) lastAssistant.tools = events; }
  loaded = true; render(); if (options.scroll) scrollToSection(options.scroll);
}
async function loadState() {
  if (busy) return; clearError(); setBusy(true, "Восстанавливаю поездку…");
  try { applyEnvelope(await api(statePath()), { restoring: true }); } catch (error) { if (error.envelope) applyEnvelope(error.envelope); showError(error, { kind: "load" }); } finally { setBusy(false); }
}
async function sendChat(text, retry = false) {
  if (busy || !text.trim()) return;
  clearError(); const cleanText = text.trim(); if (!retry) messages.push({ role: "user", content: cleanText });
  $("input").value = ""; resizeInput(); renderMessages(); setView("chat"); setBusy(true, "Готовлю ответ и обновляю план…");
  try { showMoreOptions = false; applyEnvelope(await api("/api/chat", { session_id: sessionId, message: cleanText })); }
  catch (error) { if (error.envelope) applyEnvelope(error.envelope); showError(error, { kind: "chat", text: cleanText }); }
  finally { setBusy(false); $("input").focus({ preventScroll: true }); }
}
async function performAction(action, args = {}, options = {}) {
  if (busy) return; clearError();
  setBusy(true, ({ select: "Собираю выбранную поездку…", confirm_booking: "Сохраняю демозаказ…", post_booking: "Создаю демозапрос…", reset_trip: "Начинаю новую поездку…", forget_preferences: "Удаляю сохранённые предпочтения…" })[action] || "Обновляю поездку…");
  try {
    const data = await api("/api/action", { session_id: sessionId, action, args });
    if (action === "reset_trip") { messages = []; showAllOptions = false; showMoreOptions = false; compareOpen = false; requestType = null; }
    if (action === "select") showAllOptions = false;
    if (action === "post_booking") { requestType = null; $("post-booking-form").hidden = true; $("request-details").value = ""; }
    applyEnvelope(data, options);
    if (action === "reset_trip") { setView("chat"); }
  } catch (error) { if (error.envelope) applyEnvelope(error.envelope); showError(error, { kind: "action", action, args, options }); }
  finally { setBusy(false); }
}
function renderProvider() {
  $("provider-label").replaceChildren(node("span", "status-dot"), document.createTextNode(!provider ? "Проверяем подключение" : provider.configured ? "Модель подключена" : "Модель не подключена"));
  $("provider-notice").hidden = Boolean(provider?.configured) || !loaded;
  if (!provider?.configured) $("provider-notice").textContent = "Модель не подключена. Для работы диалога настройте API-ключ в окружении сервера и перезапустите его. В интерфейсе ключ не запрашивается и не хранится.";
}
function renderWelcome() {
  const welcome = node("div", "message assistant welcome-message"), body = node("div", "message-body");
  body.append(node("span", "welcome-wave", "✺"), node("h3", "", "Привет. Найдём отель, который вам подходит."), node("p", "", "Расскажите, куда и когда едете, с кем и что для вас важно в отеле. Начнём с проживания, остальное добавим по желанию."));
  const examples = node("div", "quick-prompts"), sampleDate = new Date(); sampleDate.setDate(sampleDate.getDate() + 21);
  const when = sampleDate.toLocaleDateString("ru-RU", { day: "numeric", month: "long", year: "numeric" });
  [
    { icon: "⌂", title: "Тихий отель в Казани", caption: "2 взрослых · 3 ночи · до 8 000 ₽ за ночь", message: `Подбери отель в Казани с ${when} на 3 ночи для двух взрослых, до 8000 рублей за ночь. Предпочитаем тишину.` }
  ].forEach((sample) => { const prompt = button("", "quick-prompt", () => sendChat(sample.message)), label = node("span", "", sample.title); label.append(node("small", "", sample.caption)); prompt.append(node("span", "prompt-icon", sample.icon), label, node("span", "", "↗")); prompt.disabled = busy; examples.append(prompt); });
  body.append(examples, node("small", "welcome-footnote", "Можно менять условия в разговоре. Мы покажем, как это влияет на варианты и цену.")); welcome.append(body); return welcome;
}
function renderMessages() {
  $("messages").replaceChildren(); if (!messages.length) $("messages").append(renderWelcome());
  messages.forEach((message) => {
    const item = node("article", "message " + message.role); item.append(node("p", "message-label", message.role === "user" ? "Вы" : "Штурман"), node("div", "message-body", message.content));
    if (message.tools?.length) {
      const tools = message.tools.filter((t) => t && typeof t.label === "string"), trace = node("details", "tool-trace"); trace.append(node("summary", "", "Действия: " + tools.length)); const list = node("ul");
      tools.forEach((tool) => { const li = node("li"); li.append(node("span", "", tool.label + (["error", "failed"].includes(tool.status) ? " · ошибка" : ""))); if (Number.isFinite(tool.duration_ms)) li.append(node("span", "tool-duration", tool.duration_ms < 1000 ? Math.round(tool.duration_ms) + " мс" : (tool.duration_ms / 1000).toFixed(1).replace(".", ",") + " с")); list.append(li); }); trace.append(list); item.append(trace);
    }
    $("messages").append(item);
  }); requestAnimationFrame(() => { if (messages.length) scrollChat(); else $("messages").scrollTop = 0; });
}
function briefItem(key, value) { const item = node("div", "brief-item"); item.append(node("dt", "", LABELS[key] || key), node("dd", "", formatValue(key, value))); return item; }
function renderBrief() {
  const brief = state.brief, main = ["origin", "destinations", "date_from", "date_to", "month", "nights", "adults", "children_ages", "pets", "pet_details", "budget_total_rub", "budget_per_night_rub", "hotel_priority", "max_hotel_distance_km"], present = Object.keys(LABELS).filter((key) => !isEmpty(brief[key]) && (brief[key] !== false || key === "refundable") && !(key === "transport_mode" && brief[key] === "any") && !(hotelMode() && ["origin", "direct_only", "transport_mode", "max_travel_hours", "max_transfer_minutes"].includes(key)));
  $("brief").replaceChildren(); main.filter((key) => present.includes(key)).forEach((key) => $("brief").append(briefItem(key, brief[key])));
  const extra = present.filter((key) => !main.includes(key));
  if (extra.length) { const details = node("details", "brief-more"), dl = node("dl"); details.append(node("summary", "", "Пожелания и ограничения · " + extra.length)); extra.forEach((key) => dl.append(briefItem(key, brief[key]))); details.append(dl); $("brief").append(details); }
  $("brief-section").hidden = !hasBrief(); $("assumptions").replaceChildren();
  (Array.isArray(brief.assumptions) ? brief.assumptions : []).forEach((assumption) => { const chip = node("details", "assumption"); chip.append(node("summary", "", "Предположение · " + (LABELS[assumption.field] || assumption.field || "Условие") + ": " + formatValue(assumption.field, assumption.value))); if (assumption.why) chip.append(node("p", "", assumption.why)); chip.append(button("Уточнить это условие ↗", "text-button", () => compose("Уточнение: " + (LABELS[assumption.field] || assumption.field) + " — "))); $("assumptions").append(chip); });
}
function appendFacts(list, icon, text) { const li = node("li"); li.append(node("span", "", icon), node("span", "", text)); list.append(li); }
function shownOptions() {
  const recommended = state.options.find((option) => option.id === state.recommendation?.option_id);
  const ordered = recommended ? [recommended, ...state.options.filter((option) => option.id !== recommended.id)] : state.options;
  return ordered.slice(0, showMoreOptions ? ordered.length : 3);
}
function renderOptions() {
  const options = shownOptions(); $("options-section").hidden = !options.length || Boolean(activeBooking()) || (Boolean(state.selected) && !showAllOptions); $("options").replaceChildren();
  $("options-description").textContent = options.length && options.every(isHotelOnly) ? "Демоценa за проживание всех гостей за все ночи. Дорога и трансфер в сумму не входят. Реальная доступность не проверяется." : "Демоценa за выбранные услуги для всех путешественников. Состав каждого варианта указан в карточке; реальная доступность не проверяется.";
  options.forEach((option, index) => {
    const recommended = option.id === state.recommendation?.option_id;
    const hotel = option.hotel || {}, transport = option.transport || {}, dates = option.dates || {}, card = node("article", "option-card" + (state.selected?.id === option.id ? " is-selected" : "") + (recommended ? " is-recommended" : ""));
    const visual = node("div", "option-visual"), overline = node("div", "option-overline"); overline.append(node("span", "", "Вариант 0" + (index + 1)));
    const score = Number(option.fit_score); if (!isHotelOnly(option) && option.fit_score != null && Number.isFinite(score)) overline.append(node("span", "option-match", "Релевантность: " + Math.round(score)));
    visual.append(overline, node("h3", "", option.destination || "Направление"), node("p", "option-country", option.country || "Демокаталог"));
    if (recommended) visual.append(node("span", "recommendation-label", "✧ Совет Штурмана"));
    const body = node("div", "option-body"); body.append(node("h4", "hotel-name", hotel.name || "Отель уточняется")); const rating = node("div", "hotel-rating");
    if (hotel.rating) rating.append(node("span", "rating-number", hotel.rating)); if (hotel.stars) rating.append(node("span", "", "★".repeat(Math.max(0, Math.min(5, Number(hotel.stars) || 0))))); rating.append(node("span", "", mealLabel(hotel.meal))); body.append(rating);
    if (recommended && state.recommendation.reason) body.append(node("p", "option-agent-note", state.recommendation.reason));
    if (recommended && Number(state.recommendation.price_premium_rub) > 0) body.append(node("p", "option-premium", "+" + money(state.recommendation.price_premium_rub) + " к самому дешёвому варианту"));
    const facts = node("ul", "option-facts");
    if (!isHotelOnly(option)) appendFacts(facts, "↗", transportLabel(transport.mode) + " · " + duration(transport.duration_hours));
    appendFacts(facts, "◷", dateRange(dates.check_in || hotel.check_in, dates.check_out || hotel.check_out));
    if (isHotelOnly(option)) { appendFacts(facts, "◎", hotelDistance(hotel)); appendFacts(facts, "◌", hotelQuiet(hotel)); appendFacts(facts, "◇", hotelAmenities(hotel)); }
    else appendFacts(facts, "↔", option.transfer ? "Трансфер " + (option.transfer.minutes ?? "—") + " мин" : "Трансфер уточняется");
    body.append(facts);
    if (option.weather) { appendFacts(facts, "☀", weatherFieldText(option.weather, "air")); appendFacts(facts, "≈", weatherFieldText(option.weather, "water")); }
    const reasons = node("ul", "option-reasons"); safeList(option.reasons).slice(0, 3).forEach((reason) => reasons.append(node("li", "", reason))); body.append(reasons);
    const limits = safeList(option.tradeoffs).concat(safeList(option.risks)); if (limits.length) { const details = node("details", "option-limits"), ul = node("ul"); details.append(node("summary", "", "Условия и ограничения")); limits.forEach((limit) => ul.append(node("li", "", limit))); details.append(ul); body.append(details); }
    const bottom = node("div", "option-bottom"), price = node("div"); price.append(node("p", "option-price", money(option.total_rub)), node("p", "option-price-caption", optionPriceCaption(option)));
    const select = button(state.selected?.id === option.id ? "Выбран ✓" : "Выбрать", "button button-primary select-option", () => performAction("select", { option_id: option.id }, { scroll: "selected-section" })); select.dataset.optionId = option.id;
    if (state.selected?.id !== option.id) select.append(node("span", "", "→")); select.disabled = busy || state.selected?.id === option.id;
    bottom.append(price, select); body.append(bottom); card.append(visual, body); $("options").append(card);
  });
  $("show-more-options").hidden = state.options.length <= 3; $("show-more-options").textContent = showMoreOptions ? "Показать только первые 3" : "Ещё варианты · " + (state.options.length - 3);
  renderComparison(options);
}
function renderComparison(options) {
  $("comparison").hidden = !compareOpen; $("compare-toggle").setAttribute("aria-expanded", String(compareOpen)); $("compare-toggle").textContent = compareOpen ? "Скрыть сравнение" : "Сравнить условия"; $("comparison").replaceChildren(); if (!compareOpen) return;
  const hotelsOnly = options.length > 0 && options.every(isHotelOnly);
  const table = node("table"), head = node("thead"), header = node("tr"), body = node("tbody"); header.append(node("th", "", "Условие"));
  options.forEach((o) => { const th = node("th", "", o.hotel?.name || "Отель уточняется"); th.append(node("span", "comparison-destination", o.destination || "")); th.scope = "col"; header.append(th); }); head.append(header);
  const rows = [
    [hotelsOnly ? "Проживание · все гости, все ночи" : "За выбранные услуги", (o) => money(o.total_rub)],
    ["До центра", (o) => hotelDistance(o.hotel)], ["Тишина", (o) => hotelQuiet(o.hotel)], ["Удобства", (o) => hotelAmenities(o.hotel)],
    ["Питание", (o) => mealLabel(o.hotel?.meal)],
    ["Возврат отеля", (o) => typeof o.hotel?.refundable === "boolean" ? o.hotel.refundable ? "Есть условия возврата" : "Невозвратный тариф" : "Уточняется"],
    ["С питомцем", (o) => typeof o.hotel?.pet_friendly === "boolean" ? o.hotel.pet_friendly ? "Разрешено · условия уточнить" : "Не разрешено" : "Уточняется"],
    ["Воздух · сезонный ориентир", (o) => weatherFieldText(o.weather, "air", false)],
    ["Вода · сезонный ориентир", (o) => weatherFieldText(o.weather, "water", false)]
  ];
  if (!hotelsOnly) rows.splice(1, 0, ["В дороге", (o) => isHotelOnly(o) ? "Не входит" : duration(o.transport?.duration_hours)], ["Трансфер", (o) => isHotelOnly(o) ? "Не входит" : o.transfer ? o.transfer.minutes + " мин · " + money(o.transfer.total_rub) : "Уточняется"]);
  rows.forEach(([label, getter]) => { const row = node("tr"), th = node("th", "", label); th.scope = "row"; row.append(th); options.forEach((o) => row.append(node("td", "", getter(o)))); body.append(row); });
  table.append(node("caption", "sr-only", hotelsOnly ? "Сравнение отелей" : "Сравнение вариантов поездки"), head, body); $("comparison").append(table);
}
function timelineItem(icon, title, detail, time) { const item = node("li", "timeline-item"), details = node("div", "timeline-details"); details.append(node("h3", "", title)); if (detail) details.append(node("p", "", detail)); if (time) details.append(node("span", "timeline-time", time)); item.append(node("span", "timeline-icon", icon), details); return item; }
function renderSelected() {
  const booking = activeBooking(), option = state.selected || booking?.option; $("selected-section").hidden = !option; if (!option) return;
  const hotel = option.hotel || {}, transport = option.transport || {}, trip = booking?.trip || state.brief, dates = option.dates || {}, newKey = String(option.id) + ":" + String(state.revision);
  const hotelOnly = isHotelOnly(option), nights = optionNights(option);
  if (consentKey !== newKey) { $("purchase-consent").checked = false; consentKey = newKey; }
  $("selected-eyebrow").textContent = hotelOnly ? "03 · ВАШЕ ПРОЖИВАНИЕ" : "03 · ВАШ МАРШРУТ";
  $("selected-title").textContent = hotelOnly ? hotel.name || "Ваш отель" : option.destination || "Ваша поездка";
  $("selected-summary").textContent = (hotelOnly ? option.destination || "Отель" : hotel.name || "Отель") + " · " + dateRange(dates.check_in || hotel.check_in, dates.check_out || hotel.check_out); $("change-selection").hidden = Boolean(booking);
  $("timeline").replaceChildren();
  if (hotelOnly) {
    const checkIn = date(dates.check_in) + (/^\d{2}:\d{2}$/.test(hotel.check_in || "") ? " · заезд с " + hotel.check_in : "");
    const checkOut = date(dates.check_out) + (/^\d{2}:\d{2}$/.test(hotel.check_out || "") ? " · выезд до " + hotel.check_out : "");
    $("timeline").append(timelineItem("⌂", "Заселение в " + (hotel.name || "отель"), mealLabel(hotel.meal) + " · " + hotelDistance(hotel), checkIn));
    $("timeline").append(timelineItem("↗", "Выезд из отеля", "Окончание проживания", checkOut));
  } else {
    $("timeline").append(timelineItem("↗", transportLabel(transport.mode) + ": " + (transport.origin || trip.origin || "Город отправления") + " → " + (option.destination || "место отдыха"), "Дорога туда · " + duration(transport.duration_hours), transport.departure ? date(transport.departure, true) + (transport.arrival ? " → " + date(transport.arrival, true) : "") : "Время отправления уточняется"));
    if (option.transfer) $("timeline").append(timelineItem("↔", "Трансфер до отеля", option.transfer.minutes + " мин в дороге · " + money(option.transfer.total_rub), "Включён в общую стоимость"));
    $("timeline").append(timelineItem("⌂", hotel.name || "Заселение в отель", mealLabel(hotel.meal) + (hotel.description ? " · " + hotel.description : ""), dateRange(dates.check_in || hotel.check_in, dates.check_out || hotel.check_out)));
    if (transport.return_departure || transport.return_arrival) $("timeline").append(timelineItem("↙", "Обратная дорога", (option.destination || "Место отдыха") + " → " + (transport.origin || trip.origin || "домой"), date(transport.return_departure, true) + (transport.return_arrival ? " → " + date(transport.return_arrival, true) : "")));
  }
  renderSelectedWeather(option.weather);
  $("selected-price-title").textContent = hotelOnly ? "Проживание всех гостей · " + (nights ? nights + " " + plural(nights, ["ночь", "ночи", "ночей"]) : "все ночи") : "Вся поездка";
  $("selected-total-label").textContent = hotelOnly ? "Итого за проживание" : "Итого за всех";
  $("checkout-description").textContent = hotelOnly ? "Это демонстрация: настоящее бронирование отеля не оформляется, деньги не списываются." : "Это демонстрация: настоящие билеты и бронирование не оформляются, деньги не списываются.";
  $("purchase-consent-label").textContent = hotelOnly ? "Я проверил условия проживания и подтверждаю демопокупку" : "Я проверил состав поездки и подтверждаю демопокупку";
  $("travellers-summary").textContent = travellers(trip) + " · " + dateRange(dates.check_in || hotel.check_in, dates.check_out || hotel.check_out); $("price-breakdown").replaceChildren();
  (hotelOnly ? [["hotel", "Проживание в отеле"]] : [["transport", "Дорога туда и обратно"], ["hotel", "Проживание в отеле"], ["transfer", "Трансфер"]]).forEach(([key, label]) => { if (option.breakdown?.[key] != null) $("price-breakdown").append(node("dt", "", label), node("dd", "", money(option.breakdown[key]))); });
  $("selected-total").textContent = money(option.total_rub); $("selected-conditions").replaceChildren();
  const conditions = (hotel.cancellation ? [hotel.cancellation] : []).concat(hotelOnly ? [hotelQuiet(hotel), hotelAmenities(hotel)] : [], safeList(option.tradeoffs), safeList(option.risks)); if (conditions.length) { $("selected-conditions").append(node("strong", "", "Учитывайте при выборе")); const list = node("ul"); conditions.forEach((text) => list.append(node("li", "", text))); $("selected-conditions").append(list); }
  const missing = Array.isArray(option.checkout_missing) ? option.checkout_missing : []; $("checkout-missing").hidden = (!option.is_estimate && !missing.length) || Boolean(booking); $("checkout-missing").replaceChildren();
  if (!$("checkout-missing").hidden) { $("checkout-missing").append(node("strong", "", "До демопокупки нужно уточнить")); const list = node("ul"); missing.forEach((field) => list.append(node("li", "", field === "pet_details" ? "Вид и вес каждого питомца" : LABELS[field] || String(field)))); if (!missing.length) list.append(node("li", "", "Это предварительный расчёт. Уточните даты и состав поездки.")); $("checkout-missing").append(list, button("Уточнить в диалоге ↗", "text-button", () => compose("Давай уточним недостающие условия для покупки: "))); }
  $("checkout").hidden = Boolean(booking); $("purchase-consent").disabled = busy || checkoutBlocked(); updateCheckoutButton();
}
function renderBooking() {
  const booking = activeBooking(); $("booking-section").hidden = !booking; if (!booking) { $("post-booking-form").hidden = true; return; }
  const option = booking.option || state.selected;
  $("booking-reference").textContent = booking.reference || "Демозаказ"; $("booking-summary").textContent = (isHotelOnly(option) ? (option.hotel?.name || "Отель") + ", " + option.destination : option?.destination || "Поездка") + " · " + money(booking.total_rub) + " · " + (isHotelOnly(option) ? optionPriceCaption(option) : "за всех") + " · " + travellers(booking.trip || state.brief); $("booking-requests").replaceChildren();
  const transferButton = document.querySelector('[data-request="transfer"]'); if (transferButton?.firstChild) transferButton.firstChild.textContent = isHotelOnly(option) ? "Запросить трансфер " : "Трансфер ";
  (Array.isArray(booking.requests) ? booking.requests : []).forEach((request) => { const item = node("article", "booking-request"), header = node("div", "booking-request-header"); header.append(node("strong", "", REQUEST_LABELS[request.type] || "Демозапрос"), node("span", "request-status", ({ demo_pending: "Заявка создана · демо", pending: "Ожидает · демо", requested: "Создан · демо", demo_requested: "Создан · демо", created: "Создан · демо", demo_scheduled: "Сохранено · демо", demo_applied: "Изменено в демо" })[request.status] || "Сохранено · демо")); item.append(header, node("p", "", request.details || "Детали не указаны")); $("booking-requests").append(item); });
  document.querySelectorAll("[data-request]").forEach((el) => el.classList.toggle("active", el.dataset.request === requestType));
}
function renderPreferences() {
  const prefs = state.preferences, entries = Array.isArray(prefs) ? prefs.map((v) => ["", v]) : prefs && typeof prefs === "object" ? Object.entries(prefs).filter(([key, value]) => !isEmpty(value) && !["updated_at", "created_at", "session_id"].includes(key)) : [];
  $("preferences").replaceChildren(); entries.slice(0, 10).forEach(([key, value]) => $("preferences").append(node("span", "preference-tag", (LABELS[key] ? LABELS[key] + ": " : "") + formatValue(key, value))));
  $("preferences-description").textContent = entries.length ? "Эти предпочтения сохраняются между поездками в этой сессии." : "Сохраните предпочтения, чтобы учесть их в следующей поездке."; $("forget").hidden = !entries.length;
  $("bookings-history").hidden = !state.bookings.length; $("bookings-count").textContent = state.bookings.length; $("bookings-list").replaceChildren();
  [...state.bookings].reverse().forEach((booking) => { const item = node("div", "history-item"), details = node("div"); details.append(node("strong", "", booking.reference || "Демозаказ"), node("p", "", (booking.option?.destination || "Поездка") + " · " + dateRange(booking.option?.dates?.check_in || booking.option?.hotel?.check_in, booking.option?.dates?.check_out || booking.option?.hotel?.check_out))); item.append(details, node("strong", "", money(booking.total_rub))); $("bookings-list").append(item); });
}
function renderChanges() {
  let summary = $("change-summary");
  if (!summary) { summary = node("section", "change-summary card"); summary.id = "change-summary"; $("brief-section").after(summary); }
  summary.replaceChildren(); const change = state.last_change; summary.hidden = !change || !Array.isArray(change.fields) || !change.fields.length; if (summary.hidden) return;
  summary.append(node("strong", "", "План обновлён"));
  change.fields.filter((field) => field.field !== "assumptions").slice(0, 5).forEach((field) => summary.append(node("p", "", (LABELS[field.field] || field.field) + ": " + formatValue(field.field, field.before) + " → " + formatValue(field.field, field.after))));
  if (change.selection_reason) summary.append(node("p", "", change.selection_reason));
  if (change.price?.delta_rub != null && Number.isFinite(Number(change.price.delta_rub))) summary.append(node("p", "change-price", "Стоимость: " + money(change.price.before_rub) + " → " + money(change.price.after_rub)));
  else if (change.alternatives_from_rub != null) summary.append(node("p", "change-price", "Новые варианты от " + money(change.alternatives_from_rub)));
}
function renderBoard() {
  const destinations = Array.isArray(state.brief.destinations) ? state.brief.destinations.join(", ") : state.brief.destinations;
  const booking = activeBooking();
  $("board-title").textContent = booking?.option?.destination || state.selected?.destination || destinations || (hasBrief() ? "Собираем вашу поездку" : "Пока только идея");
  $("board-status").textContent = booking ? "Демозаказ сохранён" : state.selected ? "Вариант выбран" : state.options.length ? "Есть варианты" : "Начнём с пожеланий";
  $("step-trip").lastChild.textContent = hotelMode() ? "Отель" : "Маршрут";
  const step = booking ? 3 : state.selected ? 2 : state.options.length ? 1 : 0;
  ["step-brief", "step-options", "step-trip", "step-booking"].forEach((id, index) => { $(id).classList.toggle("active", index === step); $(id).classList.toggle("done", index < step); if (index === step) $(id).setAttribute("aria-current", "step"); else $(id).removeAttribute("aria-current"); });
  $("trip-count").hidden = !state.options.length && !booking; $("trip-count").textContent = booking ? "✓" : state.options.length; $("empty-state").hidden = Boolean(state.options.length || state.selected || booking); $("followups").hidden = !state.options.length || Boolean(booking);
  renderBrief(); renderChanges(); renderOptions(); renderSelected(); renderBooking(); renderPreferences();
}
function render() { renderProvider(); renderMessages(); renderBoard(); }
function resizeInput() { $("input").style.height = "auto"; $("input").style.height = Math.min(140, $("input").scrollHeight) + "px"; }

$("composer").addEventListener("submit", (event) => { event.preventDefault(); sendChat($("input").value); });
$("input").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (!busy && $("input").value.trim()) $("composer").requestSubmit(); } });
$("input").addEventListener("input", resizeInput);
$("tab-chat").addEventListener("click", () => setView("chat")); $("tab-trip").addEventListener("click", () => setView("trip")); $("view-trip").addEventListener("click", () => setView("trip"));
$("dismiss-error").addEventListener("click", clearError);
$("retry").addEventListener("click", () => { if (!lastFailed || busy) return; const operation = lastFailed; if (operation.kind === "load" || (operation.kind === "action" && ["confirm_booking", "post_booking"].includes(operation.action))) loadState(); else if (operation.kind === "chat") sendChat(operation.text, true); else performAction(operation.action, operation.args, operation.options); });
$("new-trip").addEventListener("click", () => performAction("reset_trip")); $("edit-brief").addEventListener("click", () => compose("Хочу уточнить условия поездки: "));
document.querySelectorAll("[data-prompt]").forEach((el) => el.addEventListener("click", () => {
  const nightly = hotelMode() && state.brief.budget_per_night_rub && el.dataset.prompt.startsWith("Уменьши общий бюджет");
  sendChat(nightly ? "Уменьши бюджет за ночь на 20%, остальные пожелания сохрани." : el.dataset.prompt);
}));
$("remember").addEventListener("click", () => sendChat("Запомни мои предпочтения для следующих поездок. Сохрани устойчивые пожелания, но не даты и бюджет этой конкретной поездки.")); $("forget").addEventListener("click", () => performAction("forget_preferences"));
$("compare-toggle").addEventListener("click", () => { compareOpen = !compareOpen; renderComparison(shownOptions()); }); $("show-more-options").addEventListener("click", () => { showMoreOptions = !showMoreOptions; renderOptions(); });
$("change-selection").addEventListener("click", () => { showAllOptions = true; renderOptions(); scrollToSection("options-section"); });
$("purchase-consent").addEventListener("change", updateCheckoutButton);
$("confirm-booking").addEventListener("click", () => { if (!$("purchase-consent").checked || !state.selected || activeBooking() || busy || checkoutBlocked()) return; performAction("confirm_booking", { option_id: state.selected.id, revision: state.revision }, { scroll: "booking-section" }); });
document.querySelectorAll("[data-request]").forEach((el) => el.addEventListener("click", () => { if (busy || !state.booking) return; requestType = el.dataset.request; $("request-title").textContent = REQUEST_LABELS[requestType] + ": детали запроса"; $("request-details").placeholder = REQUEST_HINTS[requestType]; $("request-details").value = ""; $("post-booking-form").hidden = false; renderBooking(); $("request-details").focus(); }));
$("cancel-request").addEventListener("click", () => { requestType = null; $("post-booking-form").hidden = true; renderBooking(); });
$("post-booking-form").addEventListener("submit", (event) => { event.preventDefault(); const details = $("request-details").value.trim(); if (requestType && details && !busy) performAction("post_booking", { type: requestType, details }, { scroll: "booking-section" }); });
$("load-metrics").addEventListener("click", async () => {
  const btn = $("load-metrics"); if (btn.disabled) return; btn.disabled = true; btn.textContent = "Загружаю метрики…";
  try { const data = await api(statePath("/api/metrics"), undefined, 15000); $("metrics-output").textContent = JSON.stringify(data, null, 2); $("metrics-output").hidden = false; btn.textContent = "Обновить метрики"; }
  catch (_) { $("metrics-output").textContent = "Метрики пока недоступны. Попробуйте позже."; $("metrics-output").hidden = false; btn.textContent = "Повторить загрузку"; }
  finally { btn.disabled = false; }
});
render();
loadState();
