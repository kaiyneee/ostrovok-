const messagesEl = document.getElementById("messages");
const form = document.getElementById("composer");
const input = document.getElementById("input");
const briefEl = document.getElementById("brief");
const chipsEl = document.getElementById("assumptions");

let sessionId = null;
try {
  sessionId = localStorage.getItem("session_id");
} catch (e) {
  sessionId = null;
}

const LABELS = {
  origin: "Откуда",
  destinations: "Куда",
  date_from: "Заезд",
  date_to: "Выезд",
  month: "Месяц",
  nights: "Ночей",
  adults: "Взрослых",
  children_ages: "Дети, лет",
  pets: "Животные",
  budget_total_rub: "Бюджет, ₽",
  budget_level: "Уровень бюджета",
  max_travel_hours: "В дороге, до ч",
  wishes: "Пожелания",
};

function addMessage(cls, text) {
  const div = document.createElement("div");
  div.className = `msg ${cls}`;
  div.textContent = text;
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}

function isEmpty(v) {
  return v === null || v === undefined || (Array.isArray(v) && v.length === 0);
}

function renderBrief(brief) {
  briefEl.innerHTML = "";
  let filled = 0;
  for (const [key, label] of Object.entries(LABELS)) {
    const v = brief[key];
    if (isEmpty(v)) continue;
    filled += 1;
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = Array.isArray(v) ? v.join(", ") : String(v);
    briefEl.append(dt, dd);
  }
  if (!filled) {
    briefEl.innerHTML = '<dd class="empty">Пока пусто</dd>';
  }

  chipsEl.innerHTML = "";
  for (const a of brief.assumptions || []) {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.title = a.why;
    chip.textContent = `${LABELS[a.field] || a.field}: ${a.value}`;
    chipsEl.appendChild(chip);
  }
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  addMessage("user", text);
  const pending = addMessage("assistant pending", "Думаю…");

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, message: text }),
    });
    const data = await res.json();
    sessionId = data.session_id;
    try {
      localStorage.setItem("session_id", sessionId);
    } catch (err) {
      // без localStorage просто не переживём перезагрузку страницы
    }
    pending.className = "msg assistant";
    pending.textContent = data.reply;
    renderBrief(data.state.brief);
  } catch (err) {
    pending.className = "msg assistant error";
    pending.textContent = "Сервер не ответил. Попробуйте ещё раз.";
  }
});

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    form.requestSubmit();
  }
});
