/* Keep Django's selector-filter instructions in the input label, with a decorative icon. */
window.addEventListener("load", () => {
  // Django creates these labels in its own load handler.
  requestAnimationFrame(() => {
    for (const icon of document.querySelectorAll(".selector-filter label > .search-label-icon[aria-label]")) {
      const text = document.createElement("span");
      text.className = "visually-hidden";
      text.textContent = icon.getAttribute("aria-label");
      icon.after(text);
      icon.removeAttribute("aria-label");
      icon.setAttribute("aria-hidden", "true");
    }
  });
});
