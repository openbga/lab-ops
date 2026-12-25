// The server supplies each comparison, list of allowed values and group.
// The buttons work on a page or in the shared dialog.
(function () {
  "use strict";
  if (window.vrRuleControls) return;
  window.vrRuleControls = true;

  function showJoins(form) {
    form.querySelectorAll("[data-rule-join], [data-rule-gate]").forEach(function (join) {
      var mode = form.elements.namedItem(join.dataset.ruleJoin || join.dataset.ruleGate).value;
      join.querySelectorAll("[data-mode]").forEach(function (word) {
        word.hidden = word.dataset.mode !== mode;
      });
      join.dataset.logic = mode;
      join.hidden = false;
    });
  }

  function control(field) {
    return field.tomselect ? field.tomselect.focus_node : field;
  }

  function display(field) {
    if (!field) return "";
    if (!field.selectedOptions) return field.value;
    return Array.from(field.selectedOptions, function (option) {
      // Match the list labels in routing.conditions.describe_conditions.
      var label = option.text;
      if (field.multiple && /[",]/.test(label)) return '"' + label.replace(/"/g, '""') + '"';
      return label;
    }).join(", ");
  }

  // A comparison can have 100 choices. A draft or trial sample can include
  // a whole catalog. Submit each list as one field to stay within the form limit.
  function compactLists(event) {
    var data = event.formData;
    // Keep the original field name. Older servers reject the list as an invalid
    // staff ID instead of treating a missing field as a request to clear it.
    var approvers = data.getAll("people");
    if (approvers.length > 1) data.set("people", JSON.stringify(approvers));

    var lists = ".vr-rule-condition select[multiple], select[data-rule-sample]";
    event.currentTarget.querySelectorAll(lists).forEach(function (field) {
      var sample = field.hasAttribute("data-rule-sample");
      var values = data.getAll(field.name);
      if (values.length < 2 || (!sample && values.length > 100)) return;
      data.delete(field.name);
      data.set(field.name + (sample ? "-values" : "s"), JSON.stringify(values));
    });
  }

  // Only the labels and connectors are new. Both views edit the same server-rendered
  // controls, including remote choices, exact decimals and partially completed rows.
  function initTree(form, focus) {
    var tree = form.querySelector(".vr-rule-tree");
    var views = form.querySelector(".vr-rule-switch");
    var leaves = tree.querySelectorAll("[data-rule-leaf]");
    var view = form.elements.condition_view;
    view.disabled = false;
    var invalid = form.querySelector(
      ".vr-rule-group [aria-invalid=true], .vr-rule-condition .alert, .vr-rule-condition [name$=_confirm]:not(:checked)"
    );
    if (invalid) view.value = "rows";
    var active = focus && focus.closest(".vr-rule-condition");
    if (focus && focus.matches("select[name^=group]") && view.value !== "rows") {
      var group = focus.closest(".vr-rule-group");
      var first = group.querySelector("select[name$=_field]");
      if (first && !first.value) {
        active = first.closest(".vr-rule-condition");
        focus = first;
      } else {
        focus = tree.querySelector('[data-rule-gate="' + focus.name + '"]') || form.querySelector("[value=add-0]");
      }
    }

    function label(leaf) {
      var field = form.elements.namedItem(leaf.dataset.ruleLeaf);
      var row = field.closest(".vr-rule-condition");
      var op = row.querySelector("select[name$=_op]");
      var value = row.querySelector("[name$=_value]");
      var text = display(field);
      leaf.querySelector("small").textContent = value ? text + " " + display(op) : "";
      leaf.querySelector("strong").textContent = value ?
        (display(value) || leaf.dataset.placeholder) : (text + " " + display(op)).trim();
    }

    function show(mode, current) {
      var diagram = mode !== "rows";
      view.value = diagram ? "tree" : "rows";
      tree.hidden = !diagram;
      views.querySelectorAll("button").forEach(function (button) {
        button.setAttribute("aria-pressed", button.dataset.ruleView === view.value);
      });
      form.classList.toggle("vr-show-tree", diagram);
      leaves.forEach(function (leaf) {
        var row = form.elements.namedItem(leaf.dataset.ruleLeaf).closest(".vr-rule-condition");
        row.hidden = diagram && row !== current;
        row.querySelector("[data-rule-done]").hidden = !diagram;
        leaf.setAttribute("aria-expanded", diagram && row === current);
        label(leaf);
      });
      form.querySelectorAll(".vr-rule-group").forEach(function (group) {
        group.hidden = diagram && !group.contains(current);
      });
    }

    views.hidden = false;
    show(view.value, active);
    form.addEventListener("click", function (event) {
      var button = event.target.closest("button");
      if (!button) return;
      if (button.dataset.ruleView) {
        show(button.dataset.ruleView, null);
      } else if (button.dataset.ruleGate) {
        var mode = form.elements.namedItem(button.dataset.ruleGate);
        mode.value = mode.value === "all" ? "any" : "all";
        mode.dispatchEvent(new Event("change", { bubbles: true }));
      } else if (button.dataset.ruleLeaf) {
        var field = form.elements.namedItem(button.dataset.ruleLeaf);
        var expand = button.getAttribute("aria-expanded") !== "true";
        show("tree", expand ? field.closest(".vr-rule-condition") : null);
        if (expand) control(field).focus();
      } else if (button.hasAttribute("data-rule-done")) {
        var id = button.closest(".vr-rule-condition").id;
        show("tree", null);
        tree.querySelector('[aria-controls="' + id + '"]').focus();
      }
    });
    function update(event) {
      var row = event.target.closest(".vr-rule-condition");
      if (row) label(tree.querySelector('[aria-controls="' + row.id + '"]'));
    }
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    return focus;
  }

  // Check only while the sample is open. Clear stale marks immediately and
  // ignore replies for an earlier draft, including a replaced dialog.
  function initSample(form, panel) {
    var status = panel.querySelector("[role=status]");
    var marks = form.querySelectorAll("[data-rule-mark]");
    var leaves = form.querySelectorAll("[data-rule-leaf]");
    var timer, pending;

    async function check() {
      // The shared dialog disables every input (including CSRF) while submitting.
      // Its next ready event will check the replacement or the recovered draft.
      if (!form.isConnected || form.closest("[inert]") || !panel.open) return;
      var controller = new AbortController();
      pending = controller;
      var body = new FormData();
      new FormData(form).forEach(function (value, name) {
        if (/^(csrfmiddlewaretoken$|event$|counts$|group\d+$|t\d+_\d+_|sample-)/.test(name)) body.append(name, value);
      });
      try {
        var response = await fetch(panel.dataset.ruleCheck, {
          method: "POST", body: body, signal: controller.signal, mode: "same-origin",
        });
        if (!response.ok) throw new Error();
        var result = await response.json();
        if (controller.signal.aborted || !form.isConnected) return;
        if (result.error) {
          status.textContent = result.error;
          return;
        }
        if (result.tests.length !== leaves.length) throw new Error();
        status.textContent = result.matched ? status.dataset.yes : status.dataset.no;
        status.dataset.match = result.matched;
        var tests = new Map();
        leaves.forEach(function (leaf, i) { tests.set(leaf.dataset.ruleLeaf, result.tests[i]); });
        marks.forEach(function (mark) {
          mark.hidden = false;
          mark.querySelectorAll("[data-match]").forEach(function (item) {
            item.hidden = item.dataset.match !== String(tests.get(mark.dataset.ruleMark));
          });
        });
      } catch (error) {
        if (!controller.signal.aborted) status.textContent = status.dataset.failed;
      }
    }

    function refresh() {
      clearTimeout(timer);
      if (pending) pending.abort();
      marks.forEach(function (mark) { mark.hidden = true; });
      delete status.dataset.match;
      status.textContent = panel.open ? status.dataset.checking : "";
      if (panel.open) timer = setTimeout(check, 250);
    }

    panel.querySelector("fieldset").disabled = false;
    panel.hidden = false;
    panel.open = form.elements.sample_open.value === "1";
    panel.addEventListener("toggle", function () {
      form.elements.sample_open.value = panel.open ? "1" : "";
      refresh();
    });
    function changed(event) {
      if (panel.open && /^(group\d+$|t\d+_\d+_|sample-)/.test(event.target.name)) refresh();
    }
    form.addEventListener("input", changed);
    form.addEventListener("change", changed);
    return refresh;
  }

  var initialized = new WeakMap();
  function ready() {
    // The approval trial stays on the page when a step opens in the editor.
    var trial = document.getElementById("approval-trial");
    if (trial) trial.addEventListener("formdata", compactLists);
    var form = document.querySelector("#rule-editor, #rule-trial");
    // A newly loaded dialog restores each control's disabled state before
    // vr:form-ready. Wait for that event before enabling the view and sample.
    if (!form || form.closest("[inert]")) return;
    if (initialized.has(form)) {
      var retry = initialized.get(form);
      if (retry) retry();
      return;
    }
    initialized.set(form, null);
    form.addEventListener("formdata", compactLists);
    form.querySelector("[data-rule-manual]").hidden = true;
    showJoins(form);
    var section = form.querySelector("[data-rule-focus]");
    var name = section && section.dataset.ruleFocus;
    var field = name === "actions" ? form.querySelector("#rule-actions") : form.elements.namedItem(name);
    if (field instanceof RadioNodeList) field = field[0];
    if (form.matches(".vr-ticket-editor")) {
      field = initTree(form, field);
      var panel = form.querySelector("[data-rule-check]");
      if (panel) initialized.set(form, initSample(form, panel));
    }
    var preview = form.querySelector("#rule-preview");
    if (field || preview) {
      requestAnimationFrame(function () {
        if (!form.isConnected || form.closest("[inert]")) return;
        (preview || control(field)).focus();
      });
    }
  }

  function clearPreview(event) {
    var form = event.target.form;
    if (!form || form.id !== "rule-editor" || !event.target.name || event.target.name === "reason") return;
    if (event.target.closest("[data-rule-check]")) return;
    form.querySelectorAll("#rule-preview, .vr-rule-warning").forEach(function (notice) {
      notice.hidden = true;
    });
  }

  // Row buttons change the draft without firing an input event. Tell the
  // shared dialog so closing it offers to keep these edits too.
  document.addEventListener("submit", function (event) {
    var button = event.submitter;
    if (event.target.id === "rule-editor" && button && button.name === "adjust" &&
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
