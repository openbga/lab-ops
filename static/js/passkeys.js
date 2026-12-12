// One key action per page. allauth handles the browser prompt and posts the result.
(() => {
  "use strict";
  const button = document.querySelector("[data-vr-key]");
  if (!button) return;

  const notice = document.getElementById("key-notice");
  function explain(message) {
    notice.hidden = false;
    notice.querySelector("[data-vr-notice-text]").textContent = message;
  }

  const forms = window.allauth?.webauthn?.forms;
  if (!window.PublicKeyCredential || !navigator.credentials || !window.webauthnJSON || !forms) {
    explain("Keys need a secure connection and a compatible browser. Try another browser or choose another option.");
    return;
  }

  const action = button.dataset.vrKey;
  const fields = button.form.elements;
  const ids = { [action]: button.id, credential: fields.credential.id };
  if (action !== "login") ids.data = "key-options";
  if (fields.passwordless) ids.passwordless = fields.passwordless.id;

  document.addEventListener("allauth.error", (event) => {
    if (!event.detail.tags.includes("webauthn")) return;
    event.preventDefault();
    button.disabled = false;
    explain(event.detail.exception.name === "InvalidStateError"
      ? "This key may already be registered. Try a different key."
      : "The key request did not finish. Try again or choose another option.");
    button.focus();
  });
  button.addEventListener("click", (event) => {
    // Enter in the name field must start registration too. Only allauth submits the form.
    event.preventDefault();
    button.disabled = true;
    notice.hidden = true;
  });
  forms[action + "Form"]({ ids });
  button.disabled = false;
})();
