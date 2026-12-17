// Collapsible staff sidebar (from 992px): the menu folds into an icon rail. Each item's label then
// shows as a Bootstrap tooltip on hover and keyboard focus. The state is the user's preference
// "nav.collapsed" (static/js/preferences.js), so it follows the user, not the workstation.
(function () {
  "use strict";

  function shell() {
    return document.querySelector(".vr-shell");
  }

  function links() {
    return document.querySelectorAll("#vr-nav .vr-navlink");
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
    links().forEach(function (link) {
      var tip = window.bootstrap.Tooltip.getInstance(link);
      if (collapsed && !tip) {
        window.bootstrap.Tooltip.getOrCreateInstance(link, {
          title: label(link),
          placement: "right",
          container: "body", // the rail scrolls; a tooltip inside it would be clipped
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
    syncTooltips(collapsed);
    if (save && window.vrPreferences) {
      window.vrPreferences.set("nav.collapsed", collapsed);
    }
  }

  // Match words in any order, including hyphenated descriptions such as "first-response".
  function normalize(text) {
    return text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  }

  // Filter the links already offered to this account. No record searches or preference writes.
  function setupMenu(nav) {
    var input = nav.querySelector("#vr-menu-search");
    if (!input) return;
    var desktop = window.matchMedia("(min-width: 992px)");
    var status = nav.querySelector(".vr-menu-result");
    var groups = Array.from(nav.querySelectorAll(".vr-nav-section, :scope > .offcanvas-body > ul"));
    var items = Array.from(nav.querySelectorAll(".vr-navlink")).map(function (link) {
      var section = link.closest(".vr-nav-section");
      var group = section ? section.querySelector(".vr-nav-heading").textContent : "My work";
      var setup = section && section.querySelector("#vr-nav-setup");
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
    var searching = false;
    var returnTo = null;
    var restoreRail = false;
    var results = [];
    var toggle = nav.querySelector("[data-vr-nav-toggle]");
    var box = input.closest(".vr-menu-search");
    box.hidden = false;
    box.querySelector("kbd").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K";

    function rail() {
      return desktop.matches && shell().classList.contains("vr-nav-collapsed");
    }

    function scroller() {
      return desktop.matches ? nav : nav.querySelector(".offcanvas-body");
    }

    function filter() {
      var query = normalize(input.value);
      var words = query ? query.split(" ") : [];
      var setupOnly = words.includes("setup");
      searching = Boolean(input.value.trim());
      results = [];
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
        if (!item.link.hidden && item.link.href) results.push(item.link);
        item.tabs.forEach(function (tab) {
          if (tabs.includes(tab)) {
            item.row.append(tab);
            results.push(tab);
          } else {
            tab.remove();
          }
        });
        item.row.hidden = item.link.hidden && !tabs.length;
      });
      groups.forEach(function (group) {
        group.hidden = searching && !group.querySelector("li:not([hidden])");
      });
      var message = !searching ? "" : results.length
        ? status.dataset.results + " · " + results.length : status.dataset.empty;
      if (status.textContent !== message) status.textContent = message;
      if (searching) scroller().scrollTop = 0;
    }

    function reset() {
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function finishShortcut(focusOrigin) {
      var origin = returnTo;
      returnTo = null;
      if (restoreRail) {
        restoreRail = false;
        apply(true, false);
        filter();
      }
      if (!focusOrigin || !origin) return;
      // Some browsers focus the navigation container after a pointer click on
      // its toggle. Return to the button that can expand the menu.
      if (origin === nav && desktop.matches) origin = toggle;
      origin.focus();
      if (document.activeElement !== origin || origin === document.body) {
        // The previous result may have disappeared or the layout may have changed.
        if (desktop.matches) toggle.focus();
        else {
          var opener = Array.from(document.querySelectorAll('[data-bs-toggle][aria-controls="vr-nav"]'))
            .find(function (button) { return button.getClientRects().length; });
          if (opener) opener.focus();
        }
      }
    }

    function showCurrent() {
      var link = nav.querySelector('a[aria-current="page"]');
      if (!link || searching) return;
      var scroll = scroller();
      var top = link.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
      if (top < box.parentElement.offsetHeight || top + link.offsetHeight > scroll.clientHeight) {
        scroll.scrollTop += top - scroll.clientHeight / 2;
      }
    }

    toggle.addEventListener("click", function () {
      restoreRail = false;
      returnTo = null;
      apply(!rail(), true);
      reset();
    });
    desktop.addEventListener("change", function () {
      if (!desktop.matches) {
        reset();
        finishShortcut(nav.contains(document.activeElement));
      }
      syncTooltips(rail());
      filter();
    });
    input.addEventListener("input", filter);
    nav.addEventListener("shown.bs.offcanvas", showCurrent);
    nav.addEventListener("hidden.bs.offcanvas", function () {
      reset();
      finishShortcut(true);
    });
    function leaveMenu(target) {
      if (desktop.matches && returnTo && !nav.contains(target)) {
        reset();
        finishShortcut(false);
      }
    }
    // A pointer focus happens before mouseup. Wait for click so restoring the
    // narrow rail cannot move the target out from under the pointer.
    document.addEventListener("click", function (event) { leaveMenu(event.target); }, true);

    // Escape first clears the filter, then returns from a shortcut. Leave Tab native.
    nav.addEventListener("keydown", function (event) {
      if (event.isComposing || event.altKey || event.metaKey || event.ctrlKey) return;
      if (event.key === "Tab" && returnTo) {
        requestAnimationFrame(function () { leaveMenu(document.activeElement); });
      }
      if (event.key === "Escape" && (input.value || (desktop.matches && returnTo))) {
        event.preventDefault();
        event.stopPropagation();
        if (input.value) {
          reset();
          input.focus();
        } else {
          finishShortcut(true);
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
      if (event.key.toLowerCase() !== "k" || !(event.ctrlKey || event.metaKey) ||
          event.defaultPrevented || event.shiftKey || event.altKey || event.repeat || event.isComposing ||
          event.target.isContentEditable || event.target.closest("input, textarea, select, [role=textbox], [role=combobox]") ||
          document.querySelector('dialog[open], [aria-modal="true"]:not(#vr-nav), .dropdown-menu.show')) return;
      event.preventDefault();
      if (!returnTo) returnTo = document.activeElement;
      if (rail()) {
        restoreRail = true;
        apply(false, false);
        filter();
      }
      if (desktop.matches || nav.classList.contains("show")) input.focus();
      else {
        nav.addEventListener("shown.bs.offcanvas", function () { input.focus(); }, { once: true });
        window.bootstrap.Offcanvas.getOrCreateInstance(nav).show();
      }
    });
    filter();
    if (desktop.matches) showCurrent();
  }

  // Track the section at the reading edge, just below the sticky header. Near the end
  // of a record a short section may never reach that edge. Prefer the requested
  // fragment there while its heading is visible, otherwise mark the final section.
  function trackSections(column) {
    var links = Array.from(column.querySelectorAll("a[href^='#']"));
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
      // Scroll the column alone, without moving the page or taking focus.
      if (current.link.offsetTop < column.scrollTop) column.scrollTop = current.link.offsetTop;
      var bottom = current.link.offsetTop + current.link.offsetHeight;
      if (bottom > column.scrollTop + column.clientHeight) column.scrollTop = bottom - column.clientHeight;
    }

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
    var column = document.getElementById("vr-context");
    if (column) trackSections(column);
    var root = shell();
    if (root) {
      apply(root.classList.contains("vr-nav-collapsed"), false); // the server rendered the state
      var nav = document.getElementById("vr-nav");
      if (nav) setupMenu(nav);
    }
  });
})();
