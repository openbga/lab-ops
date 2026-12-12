(() => {
  const secret = document.getElementById("inbound-issued-secret");
  const copy = document.getElementById("inbound-copy-token");
  const notice = document.getElementById("inbound-copy-status");

  if (navigator.clipboard?.writeText) {
    copy.hidden = false;
    copy.addEventListener("click", async function () {
      try {
        await navigator.clipboard.writeText(secret.textContent);
        notice.textContent = "Token copied.";
      } catch {
        notice.textContent = "Select the token value and copy it.";
      }
    });
  }

  // Keep a restored page from showing a credential again in the back/forward cache.
  window.addEventListener("pagehide", function () {
    secret.textContent = "";
    secret.remove();
    copy.hidden = true;
    document.getElementById("inbound-copy-instructions").hidden = true;
    notice.textContent = "This token value was shown once.";
  }, { once: true });
})();
