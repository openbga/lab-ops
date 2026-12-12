// On the ticket page and in each fresh pane, the ordinary Message field owns the draft.
(function () {
  "use strict";

  var ready = new WeakSet();

  function setup() {
    var picker = document.querySelector(".vr-composer [data-vr-templates]");
    if (!picker || ready.has(picker)) return;
    ready.add(picker);
    var form = picker.closest("form");
    var message = form.elements.body;
    var status = picker.querySelector("[role=status]");
    var choices = picker.querySelector("[data-vr-choices]");
    var summary = picker.querySelector("summary");
    var mode = form.querySelector('input[name="kind"]:checked');
    var pending;
    picker.hidden = !mode || mode.value === "contact";

    function clear() {
      if (pending) pending.abort();
      pending = null;
      choices.replaceChildren();
      status.textContent = "";
    }

    function close() {
      clear();
      picker.open = false;
    }

    form.addEventListener("change", function (event) {
      var next = event.target;
      if (next.name !== "kind") return;
      close();
      // Includes drafts recovered after a sign-out, or drawn again after a refused entry.
      if (next.value === "reply" && mode && mode.value !== "reply" &&
          (message.value || form.elements.files.value || form.elements["files-previous"]) &&
          !window.confirm("Make this internal message and any selected files visible to the client when you send the reply?")) {
        mode.checked = true;
        mode.focus();
        return;
      }
      mode = next;
      picker.hidden = mode.value === "contact";
    });

    function offer(items) {
      status.textContent = items.length ? "Choose text to add to the end of your message." :
        "No templates are available for this entry.";
      items.forEach(function (item) {
        var button = window.vrUi.button(item.name + " (" + (item.team || "All staff") + ")", "secondary");
        button.classList.add("text-wrap", "vr-break-anywhere");
        button.addEventListener("click", function () { load(item); });
        choices.append(button);
      });
    }

    async function load(item) {
      clear();
      var controller = new AbortController();
      pending = controller;
      var url = new URL(picker.dataset.vrTemplates, location.href);
      url.searchParams.set("kind", mode.value);
      url.searchParams.set("expected_revision", form.elements.expected_revision.value);
      if (item) {
        url.searchParams.set("template", item.id);
        url.searchParams.set("revision", item.revision);
        summary.focus();
      }
      status.textContent = item ? "Adding template…" : "Loading templates…";
      try {
        var response = await fetch(url, {
          headers: { "X-VR-User": document.body.dataset.vrUser },
          signal: controller.signal,
          redirect: "error",
        });
        if (!response.ok && response.status !== 400) throw new Error();
        var data = await response.json();
      } catch (error) {
        if (!controller.signal.aborted) {
          status.textContent = "Templates unavailable. Close and reopen Insert template to try again.";
        }
        return;
      }
      // The pane, entry kind or open disclosure may have changed during either read.
      if (controller.signal.aborted || !picker.isConnected || !picker.open) return;
      if (!mode.checked || form.closest("[inert]")) {
        close();
        return;
      }
      if (data.error) {
        status.textContent = data.error;
      } else if (item) {
        close();
        // Keep all existing text, including anything typed while waiting.
        message.value += (message.value ? "\n\n" : "") + data.text;
        message.dispatchEvent(new Event("input", { bubbles: true }));
        message.focus();
      } else {
        offer(data.templates);
      }
    }

    picker.addEventListener("toggle", function () {
      if (picker.open) load();
      else clear();
    });
    picker.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && picker.open) {
        event.preventDefault(); // Close the picker before the pane.
        close();
        summary.focus();
      }
    });
    form.addEventListener("submit", close);
  }

  setup();
  document.addEventListener("vr:ticket-opened", setup);
})();
