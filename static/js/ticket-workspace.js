// A ticket is one ordinary, authorized read of its own page. The address holds only the
// queue and ticket ID. Never copy a record, a revealed value or a draft into browser history.
(function () {
  "use strict";

  var workspace = document.getElementById("ticket-workspace");
  if (!workspace || !window.htmx || !window.vrPreferences || !window.vrTicketDraft) return;

  var wide = window.matchMedia("(min-width: 1200px)");
  var settings = document.getElementById("ticket-display");
  var list = document.getElementById("ticket-list");
  var filter = list.querySelector(".vr-filter-button");
  var sheet = list.querySelector(".vr-grid-sheet");
  var pane = document.getElementById("ticket-pane");
  var content = document.getElementById("ticket-content");
  var tools = pane.querySelector(".vr-ticket-tools");
  var fullPage = tools.querySelector("[data-vr-full-page]");
  var loading = pane.querySelector("[data-vr-loading]");
  var choose = pane.querySelector("[data-vr-choose]");
  var readError = document.getElementById("ticket-read-error");
  var saveError = document.getElementById("ticket-save-error");
  var queue = new URL(window.location.href);
  queue.searchParams.delete("ticket");
  queue.hash = "";
  var active = "";
  var pending = null;
  var initialRow;
  var focusAnchor = /^#(?:conversation-heading|handover-[1-9][0-9]*)$/;

  function split() {
    return wide.matches && window.vrPreferences.get("desk.split") === true;
  }

  function ticketAtAddress() {
    var id = new URL(window.location.href).searchParams.get("ticket");
    return /^[1-9][0-9]{0,18}$/.test(id) ? id : "";
  }

  function address(id) {
    var url = new URL(queue);
    if (id) url.searchParams.set("ticket", id);
    return url;
  }

  function record(id) {
    var url = new URL(id + "/", queue);
    url.searchParams.set("list", workspace.dataset.vrListQuery);
    return url;
  }

  function row(id) {
    return id && list.querySelector('th[scope=row] .vr-row-link[href^="' + record(id).pathname + '?"]');
  }

  function mayChange() {
    return !content.inert && !workspace.closest("[inert]") && window.vrTicketDraft.mayLeave();
  }

  function change(id, mode, kind, keepFocus) {
    var previous = row(active);
    if (previous) previous.removeAttribute("aria-current");
    if (mode) window.history[mode](null, "", address(id));
    if (pending) {
      var old = pending;
      pending = null;
      old.abort();
      content.removeAttribute("aria-busy");
    }
    window.htmx.swap(content, "", { swapStyle: "innerHTML", settleDelay: 0 });
    var pager = tools.querySelector(".vr-record-pager");
    if (pager) pager.remove();
    readError.hidden = saveError.hidden = true;
    loading.hidden = tools.hidden = !id;
    choose.hidden = Boolean(id);
    active = id;
    if (!id) {
      if (!wide.matches) display();
      if (!keepFocus) focus(previous || list);
      return;
    }
    var link = row(id);
    if (link) {
      link.setAttribute("aria-current", "true");
      link.scrollIntoView({ block: "nearest" });
    }
    pane.scrollTop = 0;
    // Keep the pending shortcut on the link so Full page and the pane use the same choice.
    var url = record(id);
    fullPage.href = url;
    if (kind) fullPage.hash = "#start-" + kind;
    window.htmx.ajax("GET", url.href, {
      source: content, target: content, swap: "innerHTML",
      headers: { "X-VR-Ticket-Pane": "1" },
    }).catch(function () { /* The failure notice is shown on htmx:afterRequest. */ });
  }

  // Only the ticket's own content belongs here. Even a 200 response can be a sign-in
  // page, or be for a different account if someone signed in again on this workstation.
  content.addEventListener("htmx:beforeSwap", function (event) {
    var result = event.detail;
    if (result.target !== content) return;
    var page = new DOMParser().parseFromString(result.serverResponse, "text/html");
    var main = page.querySelector("#main");
    var ticket = main && main.querySelector(".vr-ticket-header [data-vr-ticket]");
    var status = result.xhr.status;
    result.isError = false;
    result.shouldSwap = Boolean(ticket && ticket.dataset.vrTicket === active &&
      page.body.dataset.vrUser === document.body.dataset.vrUser &&
      (status === 200 || (status === 400 && main.querySelector(".vr-composer .alert-danger"))));
    if (!result.shouldSwap) {
      failure();
      return;
    }
    main.querySelector(".vr-app-foot").remove();
    var heading = main.querySelector("h1");
    var title = page.createElement("h2");
    title.className = heading.className;
    title.tabIndex = -1;
    title.append(...heading.childNodes);
    heading.replaceWith(title);

    // Entry, Take it and link visibility stay in the pane. Other actions keep their dialog,
    // reveal or download behaviour. X-VR-Form preserves the redirect before the
    // browser can follow it and open the ticket a second time (core.form_dialog).
    main.querySelectorAll('form[method="post"]:not([hx-post])').forEach(function (form) {
      if (form.matches(".vr-composer")) form.dataset.vrKeptPage = record(active).href;
      form.setAttribute("hx-post", form.getAttribute("action"));
      form.setAttribute("hx-target", "#ticket-content");
      form.setAttribute("hx-headers", '{"X-VR-Ticket-Pane":"1","X-VR-Form":"1"}');
      form.setAttribute("hx-sync", "this:drop");
      if (form.enctype === "multipart/form-data") form.setAttribute("hx-encoding", form.enctype);
    });
    result.serverResponse = main.innerHTML;
  });

  function focus(node) {
    if (!node) return;
    if (node.tagName === "FIELDSET") node = node.querySelector("input, select, textarea");
    if (node.tomselect) node = node.tomselect.focus_node;
    if (node.tabIndex < 0) node.tabIndex = -1;
    node.focus();
  }

  // Staff can move to another ticket number, Find or a filter while the pane loads.
  function keepQueueFocus(entry) {
    var field = document.activeElement;
    if (field.matches("#ticket-list .vr-row-link")) {
      // A shortcut can target the ticket being restored after focus moved to its row.
      return entry ? field !== row(active) : field !== initialRow;
    }
    return !pane.contains(field) && (field.isContentEditable ||
      field.closest("input, textarea, select, [role=textbox], [role=combobox]"));
  }

  // A pane response must leave Help and menus usable. Switching to the full page
  // closes them, so the pending entry type still belongs on the full-page link.
  function keepFocusOnResponse(entry) {
    return keepQueueFocus(entry) || document.activeElement.closest(
      "dialog[open], [aria-modal=true], .dropdown-menu.show, [data-bs-toggle=dropdown].show"
    );
  }

  content.addEventListener("htmx:afterSettle", function (event) {
    if (event.detail.target !== content || !content.querySelector(".vr-ticket-header")) return;
    var entry = fullPage.hash.slice("#start-".length);
    fullPage.hash = "";
    loading.hidden = true;
    var pager = content.querySelector(".vr-record-pager");
    var old = tools.querySelector(".vr-record-pager");
    if (old) old.remove();
    if (pager) tools.prepend(pager);

    var invalid = content.querySelector("[aria-invalid=true], .is-invalid") ||
      content.querySelector(".vr-composer .alert-danger");
    var anchor = window.location.hash;
    var restoreFocus = focusAnchor.test(anchor);
    if (restoreFocus) window.history.replaceState(null, "", address(active));
    if (keepFocusOnResponse(entry)) {
      entry = ""; // A delayed shortcut would move the next keystrokes into the message.
    } else {
      focus(invalid || (restoreFocus && content.querySelector(anchor)) ||
        content.querySelector(".vr-page-title"));
    }
    pane.dispatchEvent(new CustomEvent("vr:ticket-opened", { bubbles: true, detail: { entry: entry } }));
  });

  function failure() {
    fullPage.hash = "";
    loading.hidden = true;
    var notice = content.querySelector(".vr-ticket-header") ? saveError : readError;
    notice.hidden = false;
    if (!keepFocusOnResponse()) notice.focus();
  }

  document.addEventListener("htmx:beforeSend", function (event) {
    if (event.detail.target !== content) return;
    pending = event.detail.xhr;
    initialRow = list.querySelector(".vr-row-link:focus");
    saveError.hidden = true;
    content.inert = event.detail.requestConfig.verb === "post";
    content.setAttribute("aria-busy", "true");
  });
  document.addEventListener("htmx:afterRequest", function (event) {
    if (event.detail.xhr !== pending) return;
    pending = null;
    content.inert = false;
    content.removeAttribute("aria-busy");
    // Without an HTTP response HTMX leaves failed unset. Switching tickets
    // clears pending before aborting, so a cancelled read never reaches here.
    if (event.detail.failed || event.detail.xhr.status === 0) failure();
  });

  // A dialog opened later must not silently upgrade a stale reading of the ticket.
  var ticketAction = false;
  var formDialog = document.getElementById("vr-form-dialog");
  formDialog.addEventListener("show.bs.modal", function (event) {
    ticketAction = content.contains(event.relatedTarget);
  });
  document.addEventListener("htmx:configRequest", function (event) {
    var request = event.detail;
    var ticket = content.querySelector("[data-vr-ticket]");
    if (ticketAction && ticket && request.target.id === "vr-form-content" && request.verb === "get") {
      request.headers["X-VR-Ticket-Revision"] = ticket.dataset.vrRevision;
    }
  });

  // The server, not the old list, decides whether this ticket still belongs to the queue.
  // A change that sends us elsewhere (e.g. out of scope) keeps the server's destination.
  document.addEventListener("htmx:beforeOnLoad", function (event) {
    var result = event.detail;
    var redirect = result.xhr.getResponseHeader("HX-Redirect");
    if (!active || !redirect || result.xhr.status !== 204 || result.requestConfig.verb !== "post" ||
        (result.target !== content && result.target.id !== "vr-form-content")) return;
    var destination = new URL(redirect, queue);
    if (destination.origin !== queue.origin || destination.pathname !== fullPage.pathname) return;
    event.preventDefault();
    if (!wide.matches) {
      // An intermediate queue reload would consume the confirmation or warning.
      window.location.replace(destination.href);
      return;
    }
    var anchor = result.elt.matches(".vr-composer") ? "#conversation-heading" : destination.hash;
    if (focusAnchor.test(anchor)) {
      window.history.replaceState(null, "", address(active) + anchor);
    }
    window.location.reload();
  });

  function close() {
    if (active && mayChange()) change("", "pushState");
  }

  workspace.addEventListener("click", function (event) {
    if (!split() || event.defaultPrevented || event.button || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey) return;
    var link = event.target.closest("a[href]");
    if (!link) return;
    if (link.matches('.vr-ticket-header a[href="#composer"]')) {
      event.preventDefault();
      var composer = content.querySelector("#composer");
      composer.open = true;
      composer.querySelector("textarea").focus();
      return;
    }
    if (!link.matches("#ticket-list th[scope=row] .vr-row-link, .vr-record-pager a")) return;
    var id = link.pathname.split("/").at(-2);
    if (!/^[1-9][0-9]{0,18}$/.test(id)) return;
    event.preventDefault();
    if (!mayChange()) return;
    change(id, id === active ? "replaceState" : "pushState", link.dataset.vrEntry);
  });
  tools.querySelector("[data-vr-close]").addEventListener("click", close);
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.repeat || !active ||
        document.querySelector(".modal.show, .offcanvas.show, .dropdown-menu.show, .dropdown-active")) return;
    // Closing the pane would send the next letters to the ticket number's shortcuts.
    if (event.target.value && event.target.matches("#vr-lookup-q, #ticket-list .vr-grid-search input[type=search]")) {
      var clear = event.target.parentElement.querySelector(".vr-search-clear");
      if (clear) {
        event.preventDefault();
        clear.click();
      }
      return;
    }
    event.preventDefault();
    close();
  });

  function display() {
    var on = split();
    // Hiding a focused filter would send the next letters to ticket shortcuts.
    if (on && sheet.contains(document.activeElement)) {
      list.classList.add("show-filters");
    }
    workspace.classList.toggle("is-split", on);
    pane.hidden = !on && !active;
    if (on) {
      list.setAttribute("role", "region");
      list.setAttribute("aria-label", "Ticket list");
      list.tabIndex = 0;
      filter.removeAttribute("data-bs-toggle");
      filter.setAttribute("aria-expanded", String(list.classList.contains("show-filters")));
    } else {
      list.removeAttribute("role");
      list.removeAttribute("aria-label");
      list.removeAttribute("tabindex");
      filter.setAttribute("data-bs-toggle", "offcanvas");
      filter.setAttribute("aria-expanded", String(sheet.classList.contains("show")));
    }
  }

  filter.addEventListener("click", function () {
    if (!split()) return;
    var shown = list.classList.toggle("show-filters");
    filter.setAttribute("aria-expanded", String(shown));
  });
  if (list.querySelector(".vr-grid-toolbar [aria-invalid=true]")) {
    list.classList.add("show-filters");
    filter.setAttribute("aria-expanded", "true");
  }
  settings.querySelectorAll("[data-vr-setting]").forEach(function (button) {
    var key = button.dataset.vrSetting;
    function label() {
      var enabled = window.vrPreferences.get(key) === true;
      button.setAttribute("aria-pressed", String(enabled));
      button.querySelector("span").textContent = enabled ? "On" : "Off";
    }
    label();
    button.addEventListener("click", function () {
      if (key === "desk.split" && active) {
        if (!mayChange()) return;
        change("", "replaceState");
      }
      window.vrPreferences.set(key, !window.vrPreferences.get(key));
      label();
      display();
      document.getElementById("ticket-display-menu").focus();
    });
  });
  settings.hidden = false;
  display();

  var selectionBox = '#ticket-list input[name="requests"], #ticket-list [data-vr-select-all]';

  function keepSelectionVisible() {
    var box = document.activeElement;
    if (!box.matches(selectionBox)) return;
    // Phones and Split view put Select this page above the table instead of in its header.
    if (box.hasAttribute("data-vr-select-all") && !box.getClientRects().length) {
      box = list.querySelector(box.closest("thead") ? ".vr-bulk-master input" : "thead [data-vr-select-all]");
      box.focus();
    }
    box.scrollIntoView({ block: "center" });
  }

  // Keep typing in the same filter or bulk action when rotation hides the inline controls.
  window.matchMedia("(max-width: 575.98px)").addEventListener("change", function (event) {
    keepSelectionVisible();
    var panel = document.activeElement.closest("#ticket-list .vr-sheet");
    if (!event.matches || !panel || panel.hasAttribute("aria-modal")) return;
    // Bootstrap focuses the sheet when its focus trap starts. Even a brief
    // blur would clear the search in an open list of choices.
    panel.removeAttribute("tabindex");
    panel.addEventListener("shown.bs.offcanvas", function () {
      panel.tabIndex = -1;
      var field = document.activeElement;
      if (panel.contains(field)) (field.closest(".vr-field") || field).scrollIntoView({ block: "nearest" });
    }, { once: true });
    list.querySelector('[aria-controls="' + panel.id + '"]').click();
  });

  // The staff menu opens the existing All tickets filters, including in split view.
  function advancedSearch() {
    if (location.hash !== "#ticket-filters") return;
    var menu = document.querySelector("#vr-nav.show");
    if (menu) {
      menu.addEventListener("hidden.bs.offcanvas", advancedSearch, { once: true });
      window.bootstrap.Offcanvas.getInstance(menu).hide();
      return;
    }
    window.history.replaceState(history.state, "", location.pathname + location.search);
    var more = list.querySelector(".vr-grid-more");
    if (more) window.bootstrap.Collapse.getOrCreateInstance(more, { toggle: false }).show();
    var search = list.querySelector('.vr-grid-search input[type="search"]');
    function focus() { if (search) search.focus(); }
    if (filter.getClientRects().length && !split()) {
      sheet.addEventListener("shown.bs.offcanvas", focus, { once: true });
      filter.click();
    } else {
      if (split() && !list.classList.contains("show-filters")) filter.click();
      focus();
    }
  }
  window.addEventListener("hashchange", advancedSearch);
  window.addEventListener("DOMContentLoaded", advancedSearch);

  function restore() {
    var id = ticketAtAddress();
    if (id === active) return;
    if (!mayChange()) {
      window.history.pushState(null, "", address(active));
    } else if (id && !split()) {
      window.location.replace(record(id));
    } else {
      change(id);
    }
  }
  window.addEventListener("popstate", restore);
  wide.addEventListener("change", function resize() {
    var otherNumber;
    if (active && !wide.matches) {
      // Opening the full page would interrupt the form. Recheck the width after
      // the dialog restores the background and returns focus to its opener.
      if (workspace.closest("[inert]")) {
        formDialog.addEventListener("hidden.bs.modal", resize, { once: true });
        return;
      }
      var focused = document.activeElement;
      if (focused.matches("#ticket-list .vr-row-link") && focused !== row(active)) otherNumber = focused;
      var keepFocus = Boolean(otherNumber || focused.matches(selectionBox) ||
        focused.closest("#vr-lookup-q, #vr-nav, #vr-documentation, #ticket-list .vr-sheet"));
      // Navigating during a save can interrupt the request or lose its warning.
      // Keep the ticket until the server redirects or the reader closes it.
      if (content.inert || !saveError.hidden) {
        if (pane.contains(focused)) focused.scrollIntoView({ block: "center" });
        else if (!keepFocus) pane.scrollIntoView();
      } else if (!keepFocus || window.vrTicketDraft.hasDraft()) {
        window.location.replace(keepQueueFocus(fullPage.hash) ? record(active) : fullPage.href);
        return;
      } else {
        // Reopening the ticket would lose queue input or send shortcuts to the wrong ticket.
        change("", "replaceState", null, keepFocus);
      }
    }
    if (split() && sheet.hasAttribute("aria-modal")) {
      // Bootstrap returns focus to a visible opener when the phone sheet closes.
      // Wait to show the split view button so focus stays in the field.
      sheet.addEventListener("hidden.bs.offcanvas", display, { once: true });
    } else display();
    if (otherNumber) otherNumber.scrollIntoView({ block: "center" });
    keepSelectionVisible();
  });
  restore();
})();
