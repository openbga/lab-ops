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

  // The diagram points at the same Django controls as grouped rows. Hiding a row
  // must never disable its inputs or drop their values from a draft adjustment.
  function initTree(form, focus) {
    var tree = form.querySelector(".vr-rule-tree");
    var views = form.querySelector(".vr-rule-switch");
    var settings = form.querySelector(".vr-rule-settings");
    var done = settings.querySelector("[data-rule-done]");
    var cards = tree.querySelectorAll("[aria-controls]");
    var view = form.elements.condition_view;
    view.disabled = false;

    function rowFor(card) {
      return form.querySelector("#" + card.getAttribute("aria-controls"));
    }

    function fieldFor(card) {
      var name = card.dataset.ruleLeaf || card.dataset.ruleEvent || card.dataset.ruleAction;
      if (!name) return rowFor(card).querySelector("button");
      var field = form.elements.namedItem(name);
      return field instanceof RadioNodeList ? field[0] : field;
    }

    function label(card) {
      if (!card.classList.contains("vr-rule-leaf")) return;
      var field = fieldFor(card);
      var row = rowFor(card);
      var caption = card.querySelector("small");
      var text = display(field);
      if (card.dataset.ruleLeaf) {
        var op = row.querySelector("select[name$=_op]");
        var value = row.querySelector("[name$=_value]");
        caption.textContent = value ? text + " " + display(op) : "";
        text = value ? display(value) : (text + " " + display(op)).trim();
      } else if (card.dataset.ruleEvent) {
        var details = [];
        row.querySelectorAll("select, input:not([type=hidden])").forEach(function (part) {
          if (part === field || !part.name || !part.value || part.name.endsWith("_field")) return;
          if (part.type === "checkbox") {
            if (part.checked) details.push(part.labels[0].textContent.trim());
          } else {
            var minutes = part.name.endsWith("minutes");
            details.push(display(part) + (minutes ? " " + card.dataset.minutes : ""));
          }
        });
        var picker = row.querySelector("[data-rule-any]");
        if (picker && picker.value === picker.dataset.ruleAny) {
          caption.textContent = card.dataset.label;
        } else {
          caption.textContent = card.dataset.changeLabel || (details.length ? text : card.dataset.label);
          if (details.length || card.dataset.changeLabel) text = details.join(" · ");
        }
      } else if (field.type === "checkbox") {
        text = Array.from(row.querySelectorAll("input:checked"), function (box) {
          return box.labels[0].textContent.trim();
        }).join(", ");
      }
      card.querySelector("strong").textContent = text || tree.dataset.placeholder;
    }

    function show(mode, card) {
      var diagram = mode !== "rows";
      var current = diagram && card ? rowFor(card) : null;
      view.value = diagram ? "tree" : "rows";
      tree.hidden = !diagram;
      views.querySelectorAll("button").forEach(function (button) {
        button.setAttribute("aria-pressed", button.dataset.ruleView === view.value);
      });
      form.classList.toggle("vr-show-tree", diagram);
      cards.forEach(function (item) {
        item.setAttribute("aria-expanded", diagram && item === card);
        rowFor(item).hidden = diagram && item !== card;
        label(item);
      });
      settings.querySelectorAll("[data-rule-section], .vr-rule-group").forEach(function (section) {
        section.hidden = diagram && !section.contains(current);
      });
      var warning = settings.querySelector("[data-rule-destination]");
      if (warning) warning.hidden = diagram && !(card && ["team", "table"].includes(card.dataset.ruleAction));
      settings.querySelector(".vr-rule-action-help").hidden = diagram && !(current && current.id === "action-options");
      settings.querySelector("[data-rule-empty]").hidden = !diagram || !!current;
      done.hidden = !current;
    }

    if (settings.querySelector("[aria-invalid=true], .vr-rule-condition .alert, .vr-rule-trigger .alert, [name$=_confirm]:not(:checked)")) {
      view.value = "rows";
    }
    if (focus && focus.matches("select[name^=group]") && view.value !== "rows") {
      var first = focus.closest(".vr-rule-group").querySelector("select[name$=_field]");
      if (first && !first.value) {
        focus = first;
      } else {
        focus = tree.querySelector('[data-rule-gate="' + focus.name + '"]') || tree.querySelector("[value=add-0]");
      }
    }
    if (view.value !== "rows" && focus && focus.id === "rule-actions") {
      focus = tree.querySelector("[data-rule-add-action]");
    }
    var active = Array.from(cards).find(function (card) {
      return focus && (card === focus || rowFor(card).contains(focus));
    });
    views.hidden = false;
    show(view.value, active || tree.querySelector("[data-rule-event]"));
    form.addEventListener("click", function (event) {
      var button = event.target.closest("button");
      if (!button) return;
      if (button.dataset.ruleView) {
        show(button.dataset.ruleView, tree.querySelector("[data-rule-event]"));
      } else if (button.dataset.ruleGate) {
        var mode = form.elements.namedItem(button.dataset.ruleGate);
        mode.value = mode.value === "all" ? "any" : "all";
        mode.dispatchEvent(new Event("change", { bubbles: true }));
      } else if (button.hasAttribute("data-rule-remove")) {
        var leaf = button.closest(".vr-rule-item").querySelector("[data-rule-leaf]");
        rowFor(leaf).querySelector("button[name=adjust]").click();
      } else if (tree.contains(button) && button.hasAttribute("aria-controls")) {
        show("tree", button);
        control(fieldFor(button)).focus();
      } else if (button === done) {
        var previous = tree.querySelector("[aria-expanded=true]");
        show("tree", null);
        previous.focus();
      }
    });
    function update(event) {
      var row = event.target.closest("[data-rule-row]");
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
        if (/^(csrfmiddlewaretoken$|event$|trigger\d+_event$|counts$|group\d+$|t\d+_\d+_|sample-)/.test(name)) body.append(name, value);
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
