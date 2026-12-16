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

  document.addEventListener("click", function (event) {
    var toggle = event.target.closest("[data-vr-nav-toggle]");
    if (toggle) {
      apply(!shell().classList.contains("vr-nav-collapsed"), true);
    }
  });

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
    }
  });
})();
