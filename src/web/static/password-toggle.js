(function () {
  "use strict";

  function setVisible(input, button, visible) {
    const start = input.selectionStart;
    const end = input.selectionEnd;
    input.type = visible ? "text" : "password";
    button.setAttribute("aria-pressed", String(visible));
    button.setAttribute("aria-label", visible ? "Ocultar senha" : "Mostrar senha");
    input.focus();
    if (start !== null && end !== null) input.setSelectionRange(start, end);
  }

  function bind(button) {
    if (button.dataset.bound) return;
    button.dataset.bound = "true";
    button.addEventListener("click", function () {
      const input = button.closest(".password-field").querySelector("input");
      setVisible(input, button, input.type === "password");
    });
  }

  function addToggle(input) {
    if (input.closest(".password-field")) return;
    const wrapper = document.createElement("span");
    wrapper.className = "password-field";
    input.parentNode.insertBefore(wrapper, input);
    wrapper.appendChild(input);
    const button = document.createElement("button");
    button.className = "password-toggle";
    button.type = "button";
    button.setAttribute("data-password-toggle", "");
    button.setAttribute("aria-label", "Mostrar senha");
    button.setAttribute("aria-pressed", "false");
    button.innerHTML = '<svg class="password-eye" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg><svg class="password-eye-off" viewBox="0 0 24 24" aria-hidden="true"><path d="m3 3 18 18M10.6 5.2A10.8 10.8 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3 3.8M6.2 6.2C3.5 8.1 2 12 2 12s3.6 7 10 7a10 10 0 0 0 3-.5"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>';
    wrapper.appendChild(button);
    bind(button);
  }

  window.PasswordToggle = { setVisible };

  function init() {
    document.querySelectorAll("[data-password-toggle]").forEach(bind);
    document.querySelectorAll('input[type="password"]').forEach(addToggle);
    new MutationObserver(function (records) {
      records.forEach(function (record) {
        record.addedNodes.forEach(function (node) {
          if (node.nodeType !== 1) return;
          if (node.matches('input[type="password"]')) addToggle(node);
          node.querySelectorAll('input[type="password"]').forEach(addToggle);
        });
      });
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
}());
