/* Модуль modal_dismiss.js — закрытие окна кликом по затемнению вокруг него.
   Вызывается обычная кнопка закрытия окна, поэтому каждое окно выполняет свою логику закрытия.
   Окна с вводом данных и обязательным решением помечены data-no-outside-close и не закрываются. */
"use strict";

let pressTarget = null;

function closeButtonOf(backdrop) {
  return backdrop.querySelector("[data-modal-dismiss]")
    || backdrop.querySelector(".modal-head .btn-icon");
}

function onPress(ev) {
  pressTarget = ev.target;
}

function onClick(ev) {
  const backdrop = ev.target;
  // Нажатие началось внутри окна (например, выделение текста) и закончилось на затемнении — не закрываем.
  if (!backdrop || backdrop !== pressTarget) return;
  if (!backdrop.classList || !backdrop.classList.contains("modal-backdrop")) return;
  if (backdrop.classList.contains("hidden") || backdrop.hasAttribute("data-no-outside-close")) return;
  const btn = closeButtonOf(backdrop);
  if (btn && !btn.disabled) btn.click();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("mousedown", onPress, true);
  document.addEventListener("click", onClick);
}
