// Staff menu and the On this page column or sheet.
(function () {
  "use strict";

  function shell() {
    return document.querySelector(".vr-shell");
  }

  function label(link) {
    var span = link.querySelector(":scope > span");
    return (span ? span.textContent : link.textContent).replace(/\s+/g, " ").trim();
  }

  // Tooltips only while collapsed: the expanded menu shows its labels already.
  function syncTooltips(collapsed) {
    if (!window.bootstrap) {
      return;
    }
    document.querySelectorAll("#vr-menu-sections [data-vr-section]").forEach(function (link) {
      var tip = window.bootstrap.Tooltip.getInstance(link);
      if (collapsed && !tip) {
        window.bootstrap.Tooltip.getOrCreateInstance(link, {
          title: label(link),
          placement: "bottom",
          container: "#vr-nav",
          customClass: "vr-nav-tooltip",
        });
      } else if (!collapsed && tip) {
        tip.dispose();
      }
    });
  }

  function apply(collapsed, save) {
    var root = shell();
    var toggle = document.querySelector("[data-vr-nav-toggle]");
    if (!root || !toggle) {
      return;
    }
    root.classList.toggle("vr-nav-collapsed", collapsed);
    toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    // The labels in the page's language (layouts/document.html), English if absent.
    toggle.setAttribute(
      "aria-label",
      collapsed
        ? toggle.getAttribute("data-vr-label-expand") || "Expand menu"
        : toggle.getAttribute("data-vr-label-collapse") || "Collapse menu"
    );
    syncTooltips(collapsed && window.matchMedia("(min-width: 992px)").matches);
    if (save && window.vrPreferences) {
      window.vrPreferences.set("nav.collapsed", collapsed);
    }
  }

  // Match words in any order, including hyphenated descriptions such as "first-response".
  function normalize(text) {
    return text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  }

  function menuButtons() {
    return Array.from(document.querySelectorAll('[aria-controls="vr-nav"]'));
  }

  function focusMenu() {
    var trigger = menuButtons().find(function (element) { return element.getClientRects().length; });
    if (trigger) trigger.focus();
  }

  // Layout can hide and blur a control before the resize callback runs. Remember
  // that control for the next resize, but never displace focus from another field.
  function focusOnResize(...controls) {
    var hidden;
    controls.forEach(function (control) {
      control.addEventListener("focusout", function (event) {
        var target = event.target;
        if (!event.relatedTarget &&
            (!target.getClientRects().length || getComputedStyle(target).visibility === "hidden")) {
          hidden = target;
        }
      });
    });
    return function () {
      var focus = document.activeElement;
      if (focus === document.body && hidden) focus = hidden;
      hidden = null;
      return focus;
    };
  }

  function favoriteLink(item) {
    var link = document.createElement("a");
    link.href = item.link.href;
    link.textContent = item.row.dataset.vrShortLabel || label(item.link);
    return link;
  }

  // The primary action stays in the header unless it fits beside Menu and Find.
  // Measure the actual labels so a translation or larger text can change the fit.
  function phoneActions() {
    var bar = document.querySelector(".vr-thumbbar");
    var action = document.querySelector("#main .vr-page-actions > .btn-primary");
    if (!bar || !action) return;

    var buttons = Array.from(bar.children);
    function fits() {
      if (!bar.clientWidth) return false;
      var style = getComputedStyle(bar);
      var space = bar.clientWidth - parseFloat(style.paddingInlineStart) - parseFloat(style.paddingInlineEnd);
      var gap = parseFloat(style.columnGap);
      buttons.forEach(function (button) {
        space -= button.getBoundingClientRect().width + gap;
      });
      return action.getBoundingClientRect().width <= space;
    }

    var observer = new ResizeObserver(function () {
      var wasFixed = action.classList.contains("vr-thumbbar-action");
      var fixed = action.classList.toggle("vr-thumbbar-action", fits());
      if (wasFixed && !fixed && action === document.activeElement) {
        action.scrollIntoView({ block: "center" });
      }
    });
    [bar, action, ...buttons].forEach(function (element) { observer.observe(element); });
  }

  // Keep Menu and Find in reach. Give favorites the space used by the optional
  // laboratory name before sending any links that still do not fit to More.
  function favoriteBar() {
    var bar = document.querySelector(".vr-favorites");
    var buttons = menuButtons();
    var barFocus = focusOnResize(bar, ...buttons);
    var lab = bar.parentElement.querySelector(".vr-lab-name");
    var more = bar.querySelector(".dropdown");
    var trigger = more.querySelector("button");
    var list = more.querySelector(".dropdown-menu");
    var links = [];
    var visible = 0;

    // A resize can move Menu between bars or replace a favorite with its copy in More.
    document.addEventListener("show.bs.modal", function (event) {
      var opener = event.relatedTarget;
      if (event.target.id !== "vr-form-dialog" || !opener) return;
      var menuButton = buttons.includes(opener);
      if (!menuButton && !bar.contains(opener)) return;
      event.target.addEventListener("hidden.bs.modal", function () {
        if (opener.getClientRects().length) return; // The dialog restored focus itself.
        if (menuButton) return focusMenu();
        var direct = links.find(function (link) { return link.href === opener.href; });
        if (direct && direct.getClientRects().length) direct.focus();
        else if (trigger.getClientRects().length) trigger.focus();
        else focusMenu();
      }, { once: true });
    });

    function fit() {
      if (lab) lab.hidden = false;
      var space = bar.getBoundingClientRect().width;
      var focus = barFocus();
      // Menu can move between bars even when Favorites stays hidden.
      if (buttons.includes(focus) && !focus.getClientRects().length) focusMenu();
      if (!space) {
        if (list.classList.contains("show")) window.bootstrap.Dropdown.getInstance(trigger).hide();
        if (bar.contains(focus)) focusMenu();
        return;
      }
      links.forEach(function (link) { link.hidden = false; });
      more.hidden = false;
      var gap = parseFloat(getComputedStyle(bar).columnGap);
      var width = -gap;
      var ends = links.map(function (link) {
        width += gap + link.getBoundingClientRect().width;
        return width;
      });
      if (width > space && lab && lab.offsetWidth) {
        lab.hidden = true;
        space = bar.getBoundingClientRect().width;
      }
      if (width > space) space -= gap + more.getBoundingClientRect().width;
      var count = ends.filter(function (end) { return end <= space; }).length;
      more.hidden = count === links.length;
      links.forEach(function (link, index) { link.hidden = index >= count; });
      if (visible === count) return;
      visible = count;
      var focusedExtra = list.contains(focus);
      if (list.classList.contains("show")) window.bootstrap.Dropdown.getInstance(trigger).hide();
      list.replaceChildren();
      links.slice(visible).forEach(function (link) {
        var extra = link.cloneNode(true);
        extra.hidden = false;
        extra.className = extra.hasAttribute("aria-current") ? "dropdown-item active" : "dropdown-item";
        list.append(extra);
      });
      if (focus === trigger || focusedExtra || (links.includes(focus) && focus.hidden)) {
        (more.hidden ? links[links.length - 1] : trigger).focus();
      }
    }

    new ResizeObserver(fit).observe(bar.parentElement);
    return function (favorites) {
      list.replaceChildren();
      links.forEach(function (link) { link.remove(); });
      links = favorites.map(function (item) {
        var link = favoriteLink(item);
        link.className = "btn btn-sm vr-topbar-btn vr-menu-direct";
        if (item.link.hasAttribute("aria-current")) link.setAttribute("aria-current", "page");
        more.before(link);
        return link;
      });
      visible = -1;
      bar.hidden = !links.length;
      fit();
    };
  }

  // Search and shortcuts share the same server-authorized destinations.
  function setupMenu(nav) {
    var input = nav.querySelector("#vr-menu-search");
    if (!input) return;
    var desktop = window.matchMedia("(min-width: 992px)");
    var status = nav.querySelector(".vr-menu-result");
    var groups = Array.from(nav.querySelectorAll(".vr-nav-section"));
    var items = Array.from(nav.querySelectorAll("[data-vr-destination] > a.vr-navlink[href]")).map(function (link) {
      var section = link.closest(".vr-nav-section");
      var group = section.querySelector(".vr-nav-heading").textContent;
      var subgroup = link.closest("ul").previousElementSibling;
      if (subgroup) group += " " + subgroup.textContent;
      if (section.dataset.section === "home") group += " My work";
      var setup = section.dataset.section === "setup";
      if (setup) group += " configuration configure";
      var tabs = link.parentElement.querySelector("[data-vr-menu-tabs]");
      return {
        link: link,
        row: link.parentElement,
        setup: Boolean(setup),
        name: normalize([group, label(link), link.dataset.vrMenuTerms].join(" ")),
        descriptions: (link.dataset.vrMenuPurpose || "").split(" | ").map(function (text) {
          return { text: text, words: " " + normalize(text) };
        }),
        tabs: tabs ? Array.from(tabs.content.children) : []
      };
    });
    var planned = nav.querySelectorAll(".vr-navlink.is-unavailable");
    var searching = false;
    var returnTo = null;
    var results = [];
    var toggle = nav.querySelector("[data-vr-nav-toggle]");
    var box = input.closest(".vr-menu-search");
    var fullPrompt = input.placeholder;
    function searchPrompt() {
      input.placeholder = desktop.matches ? fullPrompt : box.querySelector("label").textContent;
    }
    searchPrompt();
    box.hidden = false;
    box.querySelector("kbd").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K";

    var pages = nav.querySelector(".vr-menu-pages");
    var hint = nav.querySelector(".vr-menu-hint");
    var picker = nav.querySelector("[data-vr-choose-section]");
    var sections = nav.querySelector(".vr-menu-sections");
    var quick = nav.querySelector(".vr-menu-quick");
    var actions = nav.querySelector("[data-vr-ticket-actions]");
    var desk = actions && actions.parentElement;
    var buttons = Array.from(nav.querySelectorAll("[data-vr-section]"));
    var favoritesButton = nav.querySelector('[data-vr-section="quick"]');
    var current = nav.querySelector("a[aria-current]");
    var selected = "all";
    var favorites = nav.querySelector(".vr-menu-favorites");
    var destinations = new Map(items.map(function (item) {
      return [item.row.dataset.vrDestination, item];
    }));
    var updateBar = favoriteBar();
    var defaults = quick.dataset.vrDefaults.split(" ").filter(Boolean);
    var resetFavorites = quick.querySelector("[data-vr-reset-favorites]");
    var usingDefaults = quick.querySelector("[data-vr-using-defaults]");
    var pins = window.vrPreferences.get("nav.pins") || defaults;
    var recent = window.vrPreferences.get("nav.recent") || [];

    // Keys are preferences, never authority. Rebuild only from this response's links.
    function shortcuts() {
      resetFavorites.hidden = pins === defaults;
      usingDefaults.hidden = pins !== defaults;
      var available = pins.map(function (key) { return destinations.get(key); }).filter(Boolean);
      updateBar(available);
      // Keep the directory in reach even for a long list. Favorites shows them all.
      favorites.replaceChildren(favorites.firstElementChild);
      available.slice(0, 5).forEach(function (item) {
        var link = favoriteLink(item);
        link.className = "btn btn-sm";
        var icon = item.link.querySelector(".vr-icon");
        if (icon) link.prepend(icon.cloneNode(true));
        favorites.append(link);
      });
      favorites.hidden = !available.length;
      items.forEach(function (item) {
        var pin = item.row.querySelector(".vr-menu-pin");
        pin.hidden = false;
        pin.setAttribute("aria-pressed", String(pins.includes(item.row.dataset.vrDestination)));
      });
      quick.querySelectorAll("[data-vr-menu-shortcuts]").forEach(function (list) {
        var pinned = list.dataset.vrMenuShortcuts === "nav.pins";
        list.replaceChildren();
        (pinned ? pins : recent).forEach(function (key) {
          var item = destinations.get(key);
          if (!item || (!pinned && pins.includes(key))) return;
          var row = document.createElement("li");
          row.dataset.vrDestination = key;
          var link = item.link.cloneNode(true);
          link.hidden = false;
          link.removeAttribute("aria-describedby");
          row.append(link, item.row.querySelector(".vr-menu-pin").cloneNode(true));
          list.append(row);
        });
        list.nextElementSibling.hidden = Boolean(list.childElementCount);
      });
    }

    // Only record an in-app visit after its landing page loads. A sign-in redirect, a reload,
    // a record under the same destination or a cancelled click must not displace a recent page.
    var visit = performance.getEntriesByType("navigation")[0];
    if (current && current.pathname === location.pathname && document.referrer &&
        new URL(document.referrer).origin === location.origin &&
        visit && visit.type === "navigate" && !visit.redirectCount) {
      var visited = current.parentElement.dataset.vrDestination;
      if (recent[0] !== visited) {
        recent = [visited].concat(recent.filter(function (key) { return key !== visited; })).slice(0, 5);
        window.vrPreferences.set("nav.recent", recent);
      }
    }

    // Each click sends a complete list. Keep the controls focusable during the
    // save, but do not accept a second edit that could race it or disappear on
    // navigation before a queued request starts. An empty list is intentional.
    var saving = false;
    async function saveFavorites(value) {
      saving = true;
      pins = value === null ? defaults : value;
      shortcuts();
      var controls = nav.querySelectorAll(".vr-menu-pin, [data-vr-reset-favorites]");
      controls.forEach(function (control) { control.setAttribute("aria-disabled", "true"); });
      var message = hint.textContent;
      var timer = setTimeout(function () { hint.textContent = hint.dataset.saving; }, 300);
      try {
        await window.vrPreferences.set("nav.pins", value);
      } finally {
        clearTimeout(timer);
        if (hint.textContent !== message) hint.textContent = message;
        controls.forEach(function (control) { control.removeAttribute("aria-disabled"); });
        saving = false;
      }
    }

    resetFavorites.addEventListener("click", function () {
      if (saving) return;
      saveFavorites(null);
      var first = quick.querySelector('[data-vr-menu-shortcuts="nav.pins"] a');
      (first || favoritesButton).focus();
    });

    function choose(open) {
      picker.setAttribute("aria-expanded", String(open));
      sections.classList.toggle("is-choosing", open);
    }

    // Fetch ticket counts only for the open Workspace. Never retain a previous opening's
    // records, or accept a different account's response from a shared workstation.
    var workspace = nav.querySelector("[data-vr-workspace-url]");
    var ticketRequest;

    async function showWorkspace() {
      if (!workspace || !destinations.has("requests") || (selected !== "home" && selected !== "all") ||
          searching || ticketRequest || !nav.matches(".show, .is-preview")) return;
      var request = ticketRequest = new AbortController();
      var loading = workspace.querySelector('[role="status"]');
      var error = workspace.querySelector('[role="alert"]');
      workspace.hidden = loading.hidden = false;
      error.hidden = true;
      try {
        var response = await fetch(workspace.dataset.vrWorkspaceUrl, {
          headers: { "X-VR-User": document.body.dataset.vrUser },
          redirect: "error",
          signal: request.signal
        });
        if (!response.ok) throw new Error();
        var page = new DOMParser().parseFromString(await response.text(), "text/html");
        var links = page.querySelector("[data-vr-workspace]");
        if (!links) throw new Error();
        if (request.signal.aborted) return;
        loading.hidden = true;
        workspace.append(links);
      } catch (_) {
        if (request.signal.aborted) return;
        loading.hidden = true;
        error.hidden = false;
      }
    }

    function displaySection() {
      buttons.forEach(function (button) {
        var active = button.dataset.vrSection === selected;
        button.setAttribute("aria-pressed", String(active && !searching));
        if (active) {
          picker.querySelector("span").textContent = selected === "quick" || selected === "all" ? "" : label(button);
        }
      });
      var overview = !searching && selected === "all";
      nav.classList.toggle("is-overview", overview);
      quick.hidden = searching || selected !== "quick";
      groups.forEach(function (group) {
        group.hidden = searching
          ? !group.querySelector("[data-vr-destination]:not([hidden]), [data-vr-ticket-actions]:not([hidden])")
          : !overview && group.dataset.section !== selected;
      });
      nav.classList.toggle("is-searching", searching);
      pages.scrollTop = 0;
      showWorkspace();
    }

    picker.hidden = sections.hidden = favoritesButton.hidden = false;
    picker.addEventListener("click", function () {
      choose(picker.getAttribute("aria-expanded") !== "true");
    });
    nav.addEventListener("click", function (event) {
      var button = event.target.closest("[data-vr-section]");
      if (button) {
        selected = !searching && selected === button.dataset.vrSection
          ? "all" : button.dataset.vrSection;
        reset();
        if (!desktop.matches && button !== favoritesButton) picker.focus();
        return;
      }
      var row = event.target.closest("[data-vr-destination]");
      if (!row) return;
      var key = row.dataset.vrDestination;
      if (saving || !event.target.closest(".vr-menu-pin")) return;
      var inQuick = quick.contains(row);
      var next = row.nextElementSibling || row.previousElementSibling;
      var neighbor = next && next.dataset.vrDestination;
      saveFavorites(pins.includes(key) ? pins.filter(function (value) { return value !== key; }) : pins.concat(key));
      if (inQuick) {
        var target = quick.querySelector('[data-vr-destination="' + key + '"] .vr-menu-pin') ||
          quick.querySelector('[data-vr-destination="' + neighbor + '"] .vr-menu-pin');
        (target || favoritesButton).focus();
      }
    });

    function filter() {
      var query = normalize(input.value);
      var words = query ? query.split(" ") : [];
      var setupOnly = words.includes("setup");
      searching = Boolean(input.value.trim());
      if (actions) {
        var target = !searching && selected === "quick" ? quick.querySelector(".vr-menu-groups") : desk;
        if (actions.parentElement !== target) target.append(actions);
        actions.querySelectorAll("a").forEach(function (link) {
          var name = normalize(label(link));
          var match = words.length && words.every(function (word) { return name.includes(word); });
          link.parentElement.hidden = searching && !match;
        });
        actions.hidden = searching && !actions.querySelector("li:not([hidden])");
      }
      planned.forEach(function (link) { link.parentElement.hidden = searching; });
      items.forEach(function (item, index) {
        var eligible = !searching || (words.length > 0 && (!setupOnly || item.setup));
        var remaining = words.filter(function (word) { return !item.name.includes(word); });
        // A specific tab name takes the reader directly to that list.
        var tabs = item.tabs.filter(function (tab) {
          var title = normalize(tab.dataset.vrTab);
          return eligible && remaining.length && remaining.every(function (word) { return title.includes(word); });
        });
        // Use one description at a time and start at a word boundary in prose,
        // so "sign" does not find "assigned". Show why an indirect match appears.
        var reason = eligible && remaining.length && !tabs.length && item.descriptions.find(function (description) {
          return remaining.every(function (word) { return description.words.includes(" " + word); });
        });
        item.link.hidden = !eligible || (remaining.length > 0 && !reason);
        var note = item.row.querySelector(".vr-menu-reason");
        if (reason) {
          if (!note) {
            note = document.createElement("p");
            note.className = "vr-menu-reason";
            note.id = "vr-menu-reason-" + index;
            item.row.append(note);
            item.link.setAttribute("aria-describedby", note.id);
          }
          note.textContent = reason.text;
        } else if (note) {
          item.link.removeAttribute("aria-describedby");
          note.remove();
        }
        item.tabs.forEach(function (tab) {
          if (tabs.includes(tab)) {
            item.row.append(tab);
          } else {
            tab.remove();
          }
        });
        item.row.hidden = item.link.hidden && !tabs.length;
      });
      nav.querySelectorAll(".vr-nav-section > .vr-menu-groups > div:not([data-vr-workspace-url], [data-vr-ticket-actions])").forEach(function (column) {
        column.hidden = searching && !column.querySelector("li:not([hidden])");
      });
      choose(false);
      displaySection();
      // Follow the visual order across destinations, tabs and ticket actions.
      results = searching ? Array.from(nav.querySelectorAll(
        ".vr-nav-section [data-vr-destination] > a, .vr-nav-section .vr-menu-action"
      )).filter(function (link) { return !link.closest("[hidden]"); }) : [];
      hint.hidden = !destinations.size || (searching && !results.length);
      var message = !searching ? "" : results.length
        ? status.dataset.results + " · " + results.length : status.dataset.empty;
      if (status.textContent !== message) status.textContent = message;
    }

    function reset() {
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }

    toggle.addEventListener("click", function () {
      apply(!shell().classList.contains("vr-nav-collapsed"), true);
    });
    var menuFocus = focusOnResize(picker, sections);
    desktop.addEventListener("change", function () {
      var focus = menuFocus();
      searchPrompt();
      closePreview();
      choose(false);
      if (nav.classList.contains("show") && (focus === picker || sections.contains(focus))) {
        (desktop.matches || searching ? input : picker).focus();
      }
      syncTooltips(desktop.matches && shell().classList.contains("vr-nav-collapsed"));
    });
    input.addEventListener("input", filter);

    var opener = document.querySelector("button.vr-menu-opener");
    // A font change can resize the brand and move Menu without resizing the window.
    var placement = new ResizeObserver(function () {
      if (!desktop.matches) return;
      var button = opener.getBoundingClientRect();
      var start = document.dir === "rtl" ? document.documentElement.clientWidth - button.right : button.left;
      nav.style.setProperty("--vr-menu-start", start + "px");
    });
    placement.observe(opener.parentElement);
    placement.observe(opener.parentElement.querySelector(".vr-brand"));

    // Match the dialog's shade on hover without blocking the pointer or taking focus.
    // Bootstrap supplies its own backdrop when a click activates the dialog.
    var previewBackdrop = document.createElement("div");
    previewBackdrop.className = "offcanvas-backdrop show pe-none";
    var leaveTimer;
    var previewControl;

    function setPreview(visible) {
      nav.classList.toggle("is-preview", visible);
      if (visible) nav.parentElement.append(previewBackdrop);
      else previewBackdrop.remove();
    }

    function closePreview() {
      clearTimeout(leaveTimer);
      if (!nav.classList.contains("is-preview")) return;
      setPreview(false);
      opener.setAttribute("aria-expanded", "false");
      clearWorkspace();
    }

    function leave() {
      if (!nav.classList.contains("is-preview")) return;
      leaveTimer = setTimeout(closePreview, 160);
    }

    // A disappearing backdrop also fires pointerenter over a stationary mouse.
    // Require actual movement so Escape leaves the menu closed.
    opener.addEventListener("pointermove", function (event) {
      clearTimeout(leaveTimer);
      if (!desktop.matches || event.pointerType !== "mouse" || event.buttons ||
          nav.matches(".is-preview, .show, .showing, .hiding") ||
          document.querySelector('dialog:modal, [aria-modal="true"], .dropdown-menu.show')) return;
      opener.setAttribute("aria-expanded", "true");
      setPreview(true);
      pages.scrollTop = 0;
      showWorkspace();
    });
    opener.addEventListener("pointerleave", leave);
    nav.addEventListener("pointerenter", function () { clearTimeout(leaveTimer); });
    nav.addEventListener("pointerleave", leave);
    window.addEventListener("blur", closePreview);
    document.addEventListener("keydown", function (event) {
      if (!nav.classList.contains("is-preview")) return;
      if (event.key === "Tab") return closePreview();
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      closePreview();
    }, true);
    document.addEventListener("pointerdown", function (event) {
      if (!nav.contains(event.target) && !opener.contains(event.target)) closePreview();
    }, true);

    function enterMenu(event) {
      if (!nav.classList.contains("is-preview")) return;
      var control = event.target.closest("input, button");
      if (!control || control.hasAttribute("data-bs-dismiss")) return;
      previewControl = control;
      window.bootstrap.Offcanvas.getOrCreateInstance(nav).show(opener);
    }
    nav.addEventListener("pointerdown", enterMenu);
    nav.addEventListener("focusin", enterMenu);
    // Close before document-level handlers open a linked form or ticket filters.
    window.addEventListener("click", function (event) {
      if (!nav.classList.contains("is-preview") || !nav.contains(event.target)) return;
      if (event.target.closest("a, [data-bs-dismiss]")) {
        closePreview();
        focusMenu();
      }
    }, true);

    nav.addEventListener("show.bs.offcanvas", function (event) {
      clearTimeout(leaveTimer);
      setPreview(false);
      returnTo = event.relatedTarget || document.activeElement;
    });
    nav.addEventListener("shown.bs.offcanvas", function (event) {
      showWorkspace();
      if (previewControl) previewControl.focus({ preventScroll: true });
      else if (!event.relatedTarget || desktop.matches) input.focus();
      previewControl = null;
    });

    function clearWorkspace() {
      if (ticketRequest) {
        ticketRequest.abort();
        ticketRequest = null;
        workspace.hidden = true;
        var links = workspace.querySelector("[data-vr-workspace]");
        if (links) links.remove();
      }
    }

    nav.addEventListener("hidden.bs.offcanvas", function () {
      clearWorkspace();
      selected = "all";
      reset();
      if (returnTo) {
        returnTo.focus();
        if (returnTo === document.body || document.activeElement !== returnTo) {
          focusMenu();
        }
        returnTo = null;
      }
    });

    // Escape clears a query or closes the section chooser before dismissing the dialog.
    nav.addEventListener("keydown", function (event) {
      if (event.isComposing || event.altKey || event.metaKey || event.ctrlKey) return;
      if (event.key === "Escape" && (input.value || sections.classList.contains("is-choosing"))) {
        event.preventDefault();
        event.stopPropagation();
        if (input.value) {
          reset();
          input.focus();
        } else {
          choose(false);
          picker.focus();
        }
      } else if (searching && results.length) {
        var index = results.indexOf(event.target);
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          var next = index + (event.key === "ArrowDown" ? 1 : -1);
          (next < 0 || next >= results.length ? input : results[next]).focus();
        } else if (event.key === "Enter" && event.target === input) {
          event.preventDefault();
          if (results.length === 1) results[0].click();
          else results[0].focus();
        }
      }
    }, true);

    document.addEventListener("keydown", function (event) {
      var findTicket = event.key === "/" && !event.ctrlKey && !event.metaKey &&
        window.vrPreferences.get("desk.shortcuts") === true;
      var findPage = event.key.toLowerCase() === "k" && (event.ctrlKey || event.metaKey);
      if ((!findPage && !findTicket) || event.defaultPrevented || event.shiftKey || event.altKey || event.repeat || event.isComposing ||
          event.target.isContentEditable || event.target.closest("input, textarea, select, [role=textbox], [role=combobox], #vr-documentation") ||
          document.querySelector('dialog[open], [aria-modal="true"]:not(#vr-nav), .dropdown-menu.show')) return;
      if (findTicket) {
        var lookup = document.getElementById("vr-lookup-q");
        if (!nav.matches(".is-preview, .show") && lookup && lookup.getClientRects().length) {
          event.preventDefault();
          lookup.focus();
        }
        return;
      }
      event.preventDefault();
      if (nav.classList.contains("show")) input.focus();
      else {
        window.bootstrap.Offcanvas.getOrCreateInstance(nav).show();
      }
    });
    shortcuts();
    filter();
  }

  function contextNavigation(column) {
    var picker = document.querySelector(".vr-view-picker");
    var opener = picker ? picker.querySelector('[data-bs-toggle="dropdown"]') :
      document.querySelector('button[aria-controls="vr-context"]');
    if (!opener) return;
    var compact = picker || opener;
    var links = Array.from(column.querySelectorAll("a.vr-navlink[href]"));
    var contextFocus = focusOnResize(compact, column);
    window.matchMedia("(min-width: 1200px)").addEventListener("change", function (event) {
      var focus = contextFocus();
      if (event.matches) {
        // A hidden Views dropdown can still intercept keyboard shortcuts.
        var dropdown = picker && window.bootstrap.Dropdown.getInstance(opener);
        if (dropdown) dropdown.hide();
        if (compact.contains(focus) || (column.contains(focus) && !links.includes(focus))) {
          var target = links.find(function (link) { return link.href === focus.href; });
          (target || column.querySelector("[aria-current]") || links[0]).focus();
        }
      } else if (column.contains(focus)) {
        opener.focus();
      }
    });
  }

  // Track the section at the reading edge, just below the sticky header. Near the end
  // of a record a short section may never reach that edge. Prefer the requested
  // fragment there while its heading is visible, otherwise mark the final section.
  function trackSections(column) {
    var links = Array.from(column.querySelectorAll(".vr-page-toc a[href^='#']"));
    var sections = links.map(function (link) {
      var heading = document.getElementById(link.hash.slice(1));
      if (!heading) return null;
      heading.tabIndex = -1;
      return { link: link, heading: heading };
    }).filter(Boolean);
    if (!sections.length) return;

    var current;
    function update() {
      var root = document.documentElement;
      var edge = parseFloat(getComputedStyle(root).scrollPaddingTop) + 1;
      var next = sections[0];
      var atEnd = window.scrollY > 0 && window.scrollY + window.innerHeight >= root.scrollHeight - 1;
      // When two headings share a row, honour a link to either and otherwise
      // mark the first in reading order.
      var nearest = -Infinity;
      sections.forEach(function (section) {
        var top = section.heading.getBoundingClientRect().top;
        if (top <= edge && (top > nearest || section.link.hash === location.hash)) {
          next = section;
          nearest = top;
        }
      });
      if (atEnd) {
        next = sections.find(function (section) {
          return section.link.hash === location.hash && section.heading.getBoundingClientRect().top >= edge - 2;
        }) || sections[sections.length - 1];
      }
      if (current === next) return;
      if (current) current.link.removeAttribute("aria-current");
      current = next;
      current.link.setAttribute("aria-current", "location");
      // Scroll a sticky column independently of the page. A sheet scrolls when opened.
      if (getComputedStyle(column).position !== "sticky") return;
      if (current.link.offsetTop < column.scrollTop) column.scrollTop = current.link.offsetTop;
      var bottom = current.link.offsetTop + current.link.offsetHeight;
      if (bottom > column.scrollTop + column.clientHeight) column.scrollTop = bottom - column.clientHeight;
    }

    column.addEventListener("shown.bs.offcanvas", function () {
      current.link.scrollIntoView({ block: "nearest" });
    });

    // Native fragment navigation handles the desktop and browser history. In a sheet,
    // wait until Bootstrap releases its focus trap and returns focus to the trigger.
    column.addEventListener("click", function (event) {
      if (!column.classList.contains("show") || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      var section = sections.find(function (item) { return item.link === event.target.closest("a"); });
      if (!section) return;
      event.preventDefault();
      column.addEventListener("hidden.bs.offcanvas", function () {
        // Setting an unchanged hash does not scroll a second time.
        if (location.hash === section.link.hash) section.heading.scrollIntoView();
        else location.hash = section.link.hash;
        section.heading.focus({ preventScroll: true });
      }, { once: true });
      window.bootstrap.Offcanvas.getInstance(column).hide();
    });

    window.addEventListener("scroll", update);
    window.addEventListener("hashchange", update);
    new ResizeObserver(update).observe(document.getElementById("main"));
    update();
  }

  document.addEventListener("DOMContentLoaded", function () {
    phoneActions();
    var column = document.getElementById("vr-context");
    if (column) {
      contextNavigation(column);
      if (column.querySelector(".vr-page-toc")) trackSections(column);
    }
    var root = shell();
    if (root) {
      apply(root.classList.contains("vr-nav-collapsed"), false); // the server rendered the state
      var nav = document.getElementById("vr-nav");
      if (nav) setupMenu(nav);
    }
  });
})();
