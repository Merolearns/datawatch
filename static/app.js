// Shared page behavior, served as a static file so responses
// stay byte-identical for identical requests (no per-response
// nonce in the body).
(function () {
  // Error summary takes focus after a failed submit so
  // keyboard and screen-reader users land on the problem,
  // not the top of the page. The autofocus attribute alone
  // does not fire on a section element.
  var summary = document.getElementById("error-summary");
  if (summary) {
    summary.focus();
  } else {
    // Rejected-submit error pages (expired form) land focus
    // on the heading the same way, so the problem is
    // announced instead of leaving focus at the page top.
    // Plain not-found pages keep normal tab order.
    var heading = document.getElementById("error-heading");
    if (heading && heading.getAttribute("data-autofocus")) {
      heading.focus();
    }
  }
  // Builder draft cleanup: the save success redirect
  // carries builder_saved=1. Only then is the pending
  // draft deleted; a rejected submit (stale form token)
  // keeps it for restore. Strip the marker so a reload or
  // shared link does not repeat the cleanup.
  try {
    var params = new URLSearchParams(window.location.search);
    if (params.get("builder_saved") === "1" &&
        window.localStorage && window.sessionStorage) {
      var pending = window.sessionStorage.getItem(
        "datawatch-builder-pending");
      if (pending) {
        window.localStorage.removeItem(pending);
        window.sessionStorage.removeItem(
          "datawatch-builder-pending");
      }
      params.delete("builder_saved");
      var query = params.toString();
      window.history.replaceState(null, "",
        window.location.pathname +
        (query ? "?" + query : "") + window.location.hash);
    }
  } catch (err) { /* ignore */ }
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
