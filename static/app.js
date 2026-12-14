// Shared page behavior, served as a static file so responses
// stay byte-identical for identical requests (no per-response
// nonce in the body).
(function () {
  // Busy feedback: the clicked submit button dims and shows a
  // progress cursor until the next page loads. Runs after
  // native validation, so invalid forms stay usable.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      // Logging out clears builder drafts so the next person on
      // this browser cannot restore them.
      if ((form.getAttribute("action") || "").indexOf("logout") !== -1 &&
          window.localStorage) {
        Object.keys(window.localStorage)
          .filter(function (k) {
            return k.indexOf("datawatch-builder-draft:") === 0;
          })
          .forEach(function (k) { window.localStorage.removeItem(k); });
      }
      var btn = form.querySelector(
        'button[type="submit"], input[type="submit"]');
      if (btn) {
        btn.setAttribute("aria-busy", "true");
      }
    });
  });
})();
