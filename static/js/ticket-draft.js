// Guard an unsent ticket entry when the reader tries to leave.
(function () {
  "use strict";

  // The workspace can replace the composer in this document. Never keep the previous entry.
  function composer() {
    return document.querySelector("form.vr-composer");
  }

  function hasDraft() {
    var form = composer();
    return form && Array.from(form.elements).some(function (field) {
      if (field.name === "handover") return field.checked;
      return /^(body|mentions|files|files-previous|contact_direction|contact_channel|contact_with|contact_outcome|new_status|minutes|worked_on|work_note)$/.test(field.name) && Boolean(field.value);
    });
  }

  function allowDiscard() {
    return window.confirm("Discard the unsent ticket entry and its selected files to continue?");
  }

  function mayLeave() {
    return !hasDraft() || allowDiscard();
  }

  window.vrTicketDraft = { mayLeave: mayLeave, hasDraft: hasDraft };

  // Keep Note options when switching modes and send them only with a note.
  document.addEventListener("formdata", function (event) {
    if (event.target === composer() && event.formData.get("kind") !== "note") {
      event.formData.delete("mentions");
      event.formData.delete("handover");
    }
  }, true);
  document.addEventListener("change", function (event) {
    var mode = event.target;
    if (mode.name === "kind" && mode.checked && mode.value !== "note" && mode.form === composer()) {
      var mentions = mode.form.elements.mentions;
      if (mentions && mentions.tomselect) mentions.tomselect.close();
    }
  });

  var leaving = false;
  window.addEventListener("beforeunload", function (event) {
    if (!leaving && hasDraft()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  window.addEventListener("pageshow", function () { leaving = false; });
  // The session ended and what was typed is kept (static/js/session.js, accounts/kept.py): the
  // page goes to the sign-in page without asking (chosen files are never kept).
  // Only when the composer's own typing is among what was kept.
  document.addEventListener("vr:typing-kept", function (event) {
    var forms = event.detail && event.detail.forms;
    if (Array.isArray(forms) && forms.indexOf(composer()) !== -1) {
      leaving = true;
    }
  });
  // Discard on a form given back what was typed opens the page again (static/js/kept-typing.js).
  document.addEventListener("vr:typing-discarded", function () { leaving = true; });

  function nativePost(form) {
    return form.method === "post" && !form.hasAttribute("hx-post");
  }

  // Ask before native actions such as Take it, before the shared double-submit guard
  // marks the form busy. Declining keeps both the draft and the action button usable.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form !== composer() && nativePost(form) && !mayLeave()) {
      event.preventDefault();
      event.stopPropagation();
    }
  }, true);
  document.addEventListener("submit", function (event) {
    if (nativePost(event.target) && !event.defaultPrevented) {
      leaving = true;
    }
  });

  // A dialog save may redirect the whole page. A refused save or an inline operation
  // such as revealing a key must keep the draft, its files, and navigation protection.
  var confirmed = new WeakSet();
  document.addEventListener("htmx:beforeRequest", function (event) {
    var request = event.detail;
    if (request.requestConfig.verb !== "post" ||
        (request.target.id !== "vr-form-content" && request.target.id !== "ticket-content")) {
      return;
    }
    if (request.elt === composer() || mayLeave()) {
      confirmed.add(request.xhr);
    } else {
      event.preventDefault();
      event.stopPropagation();
    }
  }, true);
  document.addEventListener("htmx:beforeOnLoad", function (event) {
    var xhr = event.detail.xhr;
    if (confirmed.has(xhr) && xhr.getResponseHeader("HX-Redirect")) {
      leaving = true;
    }
  });
})();
