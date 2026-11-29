// The form submits card slugs in DOM order, including cards hidden in statistics.
(function () {
  "use strict";

  const board = document.querySelector('[data-sortable="reports"]');
  if (!board) return;

  const cards = () => Array.from(board.querySelectorAll("[data-report-slug]"));
  const announcement = document.getElementById("report-board-announcement");

  function updateControls() {
    for (const card of cards()) {
      card.querySelector('[data-board-order="up"]').disabled = !card.previousElementSibling;
      card.querySelector('[data-board-order="down"]').disabled = !card.nextElementSibling;
    }
  }

  function moved(card) {
    updateControls();
    const order = cards();
    announcement.textContent = announcement.dataset.positionMessage
      .replace(/__name__|__position__|__total__/g, (token) => ({
        __name__: card.querySelector("h2").textContent.trim(),
        __position__: order.indexOf(card) + 1,
        __total__: order.length,
      })[token]);
  }

  board.addEventListener("click", (event) => {
    const button = event.target.closest("[data-board-order]");
    if (!button) return;

    const card = button.closest("[data-report-slug]");
    if (button.dataset.boardOrder === "up") {
      card.previousElementSibling.before(card);
    } else {
      card.nextElementSibling.after(card);
    }
    moved(card);
    const nextFocus = button.disabled ? card.querySelector("[data-board-order]:enabled") : button;
    nextFocus.focus();
  });

  for (const controls of board.querySelectorAll("[data-order-controls]")) {
    controls.hidden = false;
  }
  updateControls();

  if (window.Sortable) {
    window.Sortable.create(board, {
      handle: ".drag-handle",
      draggable: "[data-report-slug]",
      animation: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 150,
      onEnd: (event) => {
        if (event.oldIndex !== event.newIndex) moved(event.item);
      },
    });
    for (const handle of board.querySelectorAll(".drag-handle")) {
      handle.hidden = false;
    }
  }
})();
