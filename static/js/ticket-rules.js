// The server supplies each comparison, list of allowed values and group.
// Only refreshes move focus here. The buttons work on a page or in a dialog.
(function () {
  "use strict";
  if (window.vrRuleControls) return;
  window.vrRuleControls = true;

  function showJoins(form) {
    form.querySelectorAll("[data-rule-join]").forEach(function (join) {
      var mode = form.elements.namedItem(join.dataset.ruleJoin).value;
      join.querySelectorAll("[data-mode]").forEach(function (word) {
        word.hidden = word.dataset.mode !== mode;
      });
      join.hidden = false;
    });
  }

  function ready() {
    var form = document.querySelector("#rule-editor, #rule-trial");
    if (!form) return;
    form.querySelector("[data-rule-manual]").hidden = true;
    showJoins(form);
    var section = form.querySelector("[data-rule-focus]");
    var name = section && section.dataset.ruleFocus;
    var field = name === "actions" ? form.querySelector("#rule-actions") : form.elements.namedItem(name);
    if (field instanceof RadioNodeList) field = field[0];
    var preview = form.querySelector("#rule-preview");
    if (field || preview) {
      requestAnimationFrame(function () {
        if (!form.isConnected || form.closest("[inert]")) return;
        (preview || (field.tomselect ? field.tomselect.focus_node : field)).focus();
      });
    }
  }

  function clearPreview(event) {
    var form = event.target.form;
    if (!form || form.id !== "rule-editor" || !event.target.name || event.target.name === "reason") return;
    form.querySelectorAll("#rule-preview, .vr-rule-warning").forEach(function (notice) {
      notice.hidden = true;
    });
  }

  // Row buttons change the draft without firing an input event. Tell the
  // shared dialog so closing it offers to keep these edits too.
  document.addEventListener("submit", function (event) {
    var button = event.submitter;
    if (event.target.matches(".vr-ticket-editor") && button && button.name === "adjust" &&
        /^(add|remove)-/.test(button.value)) {
      event.target.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }, true);
  document.addEventListener("input", clearPreview);
  document.addEventListener("change", function (event) {
    clearPreview(event);
    var select = event.target;
    if (select.matches(".vr-ticket-editor select[name^=group]")) showJoins(select.form);
    if (!select.matches("select[data-rule-refresh]")) return;
    var button = select.form.querySelector("[data-rule-manual] button");
    button.value = select.name;
    button.click();
  });
  document.addEventListener("vr:form-ready", ready);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready);
  else ready();
})();
