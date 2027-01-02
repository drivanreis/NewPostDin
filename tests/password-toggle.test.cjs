const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const context = {
  window: {},
  document: { readyState: "loading", addEventListener() {} },
};
vm.runInNewContext(fs.readFileSync("src/web/static/password-toggle.js", "utf8"), context);

const input = {
  type: "password",
  selectionStart: 2,
  selectionEnd: 5,
  focused: false,
  focus() { this.focused = true; },
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; },
};
const attributes = {};
const button = { setAttribute(name, value) { attributes[name] = value; } };

context.window.PasswordToggle.setVisible(input, button, true);
assert.equal(input.type, "text");
assert.equal(input.focused, true);
assert.equal(input.selectionStart, 2);
assert.equal(input.selectionEnd, 5);
assert.equal(attributes["aria-label"], "Ocultar senha");
assert.equal(attributes["aria-pressed"], "true");

context.window.PasswordToggle.setVisible(input, button, false);
assert.equal(input.type, "password");
assert.equal(attributes["aria-label"], "Mostrar senha");
assert.equal(attributes["aria-pressed"], "false");
