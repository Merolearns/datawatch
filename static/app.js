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
  // Draft restore/undo displacement guard (tracks BQ/BU):
  // send the text currently in the reply and note boxes so
  // the server can park both before the page reloads.
  // Carry sync is scoped by conversation, not DOM
  // section (track BW review): discarded-draft panels are
  // separate sections from the conversation they belong
  // to, and text must never cross between conversations.
  function conversationSections(el) {
    var host = el && el.closest
      ? el.closest("[data-conversation]") : null;
    if (!host) {
      var section = el && el.closest
        ? el.closest("section") : null;
      return section ? [section] : [];
    }
    var id = host.getAttribute("data-conversation");
    return Array.prototype.slice.call(
      document.querySelectorAll(
        '[data-conversation="' + id + '"]'));
  }
  function conversationCarries(el, kind) {
    var found = [];
    conversationSections(el).forEach(function (section) {
      section.querySelectorAll(
        '[data-current-body="' + kind + '"], ' +
        '[data-other-body="' + kind + '"]'
      ).forEach(function (carry) { found.push(carry); });
    });
    return found;
  }
  function draftBox(section, kind) {
    if (!section) return null;
    var boxes = [];
    conversationSections(section).forEach(
      function (part) {
        part.querySelectorAll("textarea").forEach(
          function (box) { boxes.push(box); });
      });
    for (var i = 0; i < boxes.length; i++) {
      // Carry fields are textareas in this section too;
      // never treat one as the reply/note box.
      if (boxes[i].name === "current_body" ||
          boxes[i].name === "other_body") continue;
      var owner = boxes[i].closest("form");
      var action = owner
        ? (owner.getAttribute("action") || "") : "";
      var isNote = action.indexOf("/note") !== -1;
      if ((kind === "note") === isNote) return boxes[i];
    }
    return null;
  }
  // Stale paste guard (track BU): if the operator pastes
  // box text into a carry field and then clears the box,
  // the paste is stale and must not be parked again. A
  // paste made while the box was already empty is left
  // alone: it may be text from somewhere else.
  document.querySelectorAll(
    "[data-current-body], [data-other-body]"
  ).forEach(function (carry) {
    var kind = carry.getAttribute("data-current-body") ||
      carry.getAttribute("data-other-body");
    var section = carry.closest("section");
    var box = draftBox(section, kind);
    if (!box) return;
    var pastedWhileBoxHadText = false;
    var pastedValue = "";
    var lastCarryValue = carry.value;
    carry.addEventListener("input", function () {
      pastedWhileBoxHadText = !!box.value.trim();
      pastedValue = carry.value;
      // An intentional clear wins (track BW review):
      // emptying one preserve field clears the same
      // kind's fields across the conversation, so the
      // submit-time sync cannot resurrect stale text.
      if (!carry.value && lastCarryValue) {
        conversationCarries(carry, kind).forEach(
          function (other) {
            if (other !== carry) other.value = "";
          });
      }
      lastCarryValue = carry.value;
    });
    box.addEventListener("input", function () {
      // Only clear an unchanged paste: text the operator
      // edited after pasting is theirs to keep.
      if (!box.value.trim() && pastedWhileBoxHadText &&
          carry.value === pastedValue && carry.value) {
        carry.value = "";
        pastedWhileBoxHadText = false;
        var form = carry.closest("form");
        var status = form
          ? form.querySelector("[data-carry-status]") : null;
        if (status) {
          status.textContent = "Paste cleared because " +
            "the " + kind + " box was cleared.";
        }
      }
    });
  });
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      var section = form.closest("section");
      ["current", "other"].forEach(function (which) {
        var carry = form.querySelector(
          "[data-" + which + "-body]");
        if (!carry) return;
        var kind = carry.getAttribute(
          "data-" + which + "-body");
        var box = draftBox(section, kind);
        // Only overwrite when the box has text, so a
        // manually pasted carry field survives.
        if (box && box.value.trim()) carry.value = box.value;
        // Cross-form sync (track BW): text pasted into
        // another form's preserve field in this section
        // still counts when a different form is submitted,
        // so the paste is not stranded in the wrong form.
        if (!carry.value.trim() && section) {
          var others = conversationCarries(carry, kind);
          for (var i = 0; i < others.length; i++) {
            if (others[i] !== carry &&
                others[i].value.trim()) {
              carry.value = others[i].value;
              break;
            }
          }
        }
      });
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
