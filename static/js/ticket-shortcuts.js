// Single letters are opt-in. The number link is the highlight and the only way to
// open a row. Moving focus never asks for a ticket, even with split view enabled.
(function () {
  "use strict";

  var rowLink = "#ticket-list tbody th .vr-row-link";
  var entryKinds = { r: "reply", n: "note", l: "contact" };

  function enabled() {
    return window.vrPreferences && window.vrPreferences.get("desk.shortcuts") === true;
  }

  function highlight(link) {
    var previous = document.querySelector("#ticket-list .vr-ticket-highlight");
    if (previous) previous.classList.remove("vr-ticket-highlight");
    if (link) link.closest("tr").classList.add("vr-ticket-highlight");
  }

  function startEntry(kind) {
    if (!enabled()) return;
    var loading = document.querySelector("#ticket-pane [data-vr-loading]:not([hidden])");
    if (loading) {
      // Change the pending choice without opening the same ticket a second time.
      document.querySelector("[data-vr-full-page]").hash = "#start-" + kind;
      return;
    }
    var composer = document.getElementById("composer");
    if (!composer) return;
    var choice = composer.querySelector('input[name="kind"][value="' + kind + '"]:enabled');
    if (!choice) return; // Only notes on closed tickets.
    if (composer.matches("details")) composer.open = true;
    // A shortcut must never turn an unfinished internal entry into a public reply.
    if (!window.vrTicketDraft.hasDraft()) choice.click();
    composer.querySelector('textarea[name="body"]').focus();
  }

  // The full page takes a one-time fragment. Don't put the choice in the list
  // parameters, send it to the server or change the entry kind again on reload.
  document.addEventListener("DOMContentLoaded", function () {
    var entry = /^#start-(reply|note|contact)$/.exec(location.hash);
    if (entry && !document.getElementById("ticket-workspace")) {
      history.replaceState(history.state, "", location.pathname + location.search);
      startEntry(entry[1]);
    }
  });

  document.addEventListener("vr:ticket-opened", function (event) {
    // A newer highlight still identifies the ticket for the next shortcut.
    if (!document.activeElement.matches(rowLink)) highlight(null);
    if (event.detail && event.detail.entry) startEntry(event.detail.entry);
  });

  document.addEventListener("focusin", function (event) {
    if (enabled() && event.target.matches(rowLink)) highlight(event.target);
  });

  document.addEventListener("click", function (event) {
    if (event.target.closest('[data-vr-setting="desk.shortcuts"]')) highlight(null);
  });

  document.addEventListener("keydown", function (event) {
    var key = event.key;
    if (!enabled() || event.defaultPrevented || event.repeat || event.isComposing ||
        event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || !/^[jkoxrnl]$/.test(key)) return;
    if (event.target.isContentEditable ||
        event.target.closest("input, textarea, select, [contenteditable], [role=textbox], [role=combobox], [role=listbox], [role=searchbox], [role=spinbutton]") ||
        document.querySelector('dialog[open], [aria-modal="true"], .modal.show, .dropdown-menu.show, #vr-nav.is-preview')) return;

    var links = Array.from(document.querySelectorAll(rowLink));
    var current = links.find(function (link) { return link.matches('[aria-current="true"]'); });
    var active = links.find(function (link) { return link.closest(".vr-ticket-highlight"); }) || current;
    var kind = entryKinds[key];
    if (key === "j" || key === "k") {
      var index = active ? links.indexOf(active) + (key === "j" ? 1 : -1) : key === "j" ? 0 : links.length - 1;
      if (!links[index]) return;
      event.preventDefault();
      links[index].focus();
    } else if (kind && (!active || active === current || event.target.closest("#ticket-pane"))) {
      event.preventDefault();
      startEntry(kind);
    } else if (active) {
      event.preventDefault();
      if (key === "x") {
        active.closest("tr").querySelector('input[name="requests"]').click();
      } else if (!kind) {
        active.click();
      } else if (document.querySelector("#ticket-workspace.is-split")) {
        active.dataset.vrEntry = kind;
        active.click();
        delete active.dataset.vrEntry;
      } else {
        location.assign(active.href + "#start-" + kind);
      }
    }
  });
})();
