// The same submit buttons work with a page or a dialog. The server supplies each
// comparison, list of allowed values and group. Only refreshes move focus here.
(function () {
  "use strict";
  if (window.vrRuleControls) return;
  window.vrRuleControls = true;

  function ready() {
    var form = document.querySelector("#rule-editor, #rule-trial");
    if (!form) return;
    form.querySelector("[data-rule-manual]").hidden = true;
    var section = form.querySelector("[data-rule-focus]");
    var field = section && form.elements.namedItem(section.dataset.ruleFocus);
    var preview = form.querySelector("#rule-preview");
    if (field || preview) {
      requestAnimationFrame(function () {
        if (!form.isConnected || form.closest("[inert]")) return;
        (preview || (field.tomselect ? field.tomselect.focus_node : field)).focus();
      });
    }
  }

  document.addEventListener("change", function (event) {
    var select = event.target;
    if (!select.matches("select[data-rule-refresh]")) return;
    var button = select.form.querySelector("[data-rule-manual] button");
    button.value = select.name;
    button.click();
  });
  document.addEventListener("vr:form-ready", ready);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready);
  else ready();
})();
