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
    } else {
      // A replay notice (already saved, no duplicate made)
      // takes focus the same way, so keyboard and
      // screen-reader users hear why they landed here
      // instead of tabbing from the top to find it.
      var notice = document.querySelector("[data-notice-focus]");
      if (notice) {
        notice.focus();
        // Drop the notice parameter so a refresh does not
        // steal focus back to a notice already read.
        try {
          var url = new URL(window.location.href);
          if (url.searchParams.has("notice")) {
            url.searchParams.delete("notice");
            window.history.replaceState(
              null, "", url.pathname + url.search + url.hash);
          }
        } catch (err) { /* ignore */ }
      }
    }
  }
  // Builder draft cleanup: a successful builder save
  // leaves a one-time server flash naming the draft key,
  // rendered on the next page. Only then is the draft
  // deleted; a rejected submit (stale form token) keeps
  // it for restore. Server-side, so no crafted link can
  // trigger the deletion.
  try {
    var savedDraft = document.body &&
      document.body.getAttribute("data-builder-saved");
    if (savedDraft && window.localStorage) {
      window.localStorage.removeItem(savedDraft);
    }
  } catch (err) { /* ignore */ }
  // Busy feedback: the clicked submit button dims and shows a
  // progress cursor until the next page loads. Runs after
  // native validation, so invalid forms stay usable.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      // Draft restore/undo displacement guard (track BQ):
      // send the text currently in the matching reply or
      // note box so the server can park it before the
      // restored version replaces it.
      var carry = form.querySelector("[data-current-body]");
      if (carry) {
        var kind = carry.getAttribute("data-current-body");
        var section = form.closest("section");
        if (section) {
          var boxes = section.querySelectorAll("textarea");
          for (var i = 0; i < boxes.length; i++) {
            // The carry field itself is a textarea in this
            // section; never treat it as the reply/note box.
            if (boxes[i] === carry ||
                boxes[i].name === "current_body") continue;
            var owner = boxes[i].closest("form");
            var action = owner
              ? (owner.getAttribute("action") || "") : "";
            var isNote = action.indexOf("/note") !== -1;
            if ((kind === "note") === isNote) {
              // Only overwrite when the box has text, so a
              // manually pasted carry field survives.
              if (boxes[i].value.trim()) carry.value = boxes[i].value;
              break;
            }
          }
        }
      }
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
