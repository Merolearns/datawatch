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
      // A restored draft box takes focus after the
      // restore reload (track DK), so keyboard and
      // screen-reader users land in the box that
      // changed, with the status beside it naming the
      // version. The marker comes from a one-time
      // server flash set only by the restore POST, so
      // ordinary loads never steal focus.
      var restoreBox = document.querySelector(
        "[data-restore-focus]");
      // Track DM: the visible status text is server
      // rendered, but role=status present at first
      // render may not announce. An empty live region
      // beside it is populated after load, which is
      // the change screen readers announce. In a
      // background tab both focus and announcement
      // wait until the tab is seen again; focus then
      // lands only if nothing was interacted with.
      var restoreLive = document.querySelector(
        "[data-restore-live]");
      var restoreInteracted = false;
      var restoreApplied = false;
      var restoreLoadedAt = Date.now();
      var applyRestore = function (deferred) {
        if (restoreApplied) { return; }
        restoreApplied = true;
        var restoreFocused = false;
        if (restoreBox && !restoreInteracted &&
            Date.now() - restoreLoadedAt <= 120000 &&
            (!document.activeElement ||
             document.activeElement === document.body)) {
          restoreBox.focus();
          restoreFocused =
            document.activeElement === restoreBox;
          if (restoreFocused && window.performance) {
            restoreBox.setAttribute(
              "data-restore-focused-at",
              String(window.performance.now()));
          }
          try {
            var end = restoreBox.value.length;
            restoreBox.setSelectionRange(end, end);
          } catch (err) { /* ignore */ }
        }
        if (restoreLive && !(deferred &&
            (restoreInteracted ||
             Date.now() - restoreLoadedAt > 120000))) {
          var sourceId = restoreLive.id.replace(
            "restore-live-", "restore-focus-status-");
          var source = document.getElementById(sourceId);
          var text = source ?
            source.textContent.trim() : "";
          // Track DO: announce only after focus has
          // settled (two animation frames, then a short
          // delay), so the live-region change is not
          // coalesced with the focus move and lost.
          var interactedBefore = restoreInteracted;
          var announce = function () {
            window.setTimeout(function () {
              // Pending announcement is cancelled if
              // the operator interacted, hid the tab,
              // or the restore went stale meanwhile.
              if ((restoreInteracted &&
                   !interactedBefore) ||
                  document.visibilityState !== "visible" ||
                  Date.now() - restoreLoadedAt > 120000) {
                return;
              }
              restoreLive.textContent = text;
              if (window.performance) {
                restoreLive.setAttribute(
                  "data-restore-announced-at",
                  String(window.performance.now()));
              }
            }, 100);
          };
          if (window.requestAnimationFrame) {
            window.requestAnimationFrame(function () {
              window.requestAnimationFrame(announce);
            });
          } else {
            announce();
          }
        }
      };
      if (restoreBox || restoreLive) {
        var markInteracted = function (event) {
          // Our own focus move is not interaction.
          if (event && event.type === "focusin" &&
              event.target === restoreBox) { return; }
          restoreInteracted = true;
        };
        document.addEventListener(
          "pointerdown", markInteracted, true);
        document.addEventListener(
          "keydown", markInteracted, true);
        document.addEventListener(
          "focusin", markInteracted, true);
        document.addEventListener(
          "wheel", markInteracted, true);
        document.addEventListener(
          "touchmove", markInteracted, true);
        // No scroll listener here: the focus move
        // itself can scroll the box into view, and
        // that must not cancel the announcement.
        // Wheel and touchmove cover user scrolling.
        if (document.visibilityState === "visible") {
          applyRestore();
        } else {
          document.addEventListener(
            "visibilitychange", function onVisible() {
              if (document.visibilityState !==
                  "visible") { return; }
              document.removeEventListener(
                "visibilitychange", onVisible);
              applyRestore(true);
            });
        }
      }
      var notice = document.querySelector("[data-notice-focus]");
      if (notice && !restoreBox) {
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
  // Cross-tab clear (track CD): clearing a preserve
  // field in one tab clears identical text in other
  // tabs, so a stale tab cannot resurrect cleared text
  // on submit. Only a salted hash of the cleared text
  // crosses tabs, never the text itself, and the signal
  // removes itself moments later. Different text is
  // untouched, matching the identical-only rule within
  // a page. The per-session salt (track CM) is rendered
  // only on the admin support page and never stored
  // with the signal, so a short paste cannot be guessed
  // back from the hash alone. Without a salt there is
  // no sync and no plaintext fallback.
  var CARRY_CLEAR_KEY = "datawatch-carry-clear";
  var carryClearSaltMeta = document.querySelector(
    'meta[name="carry-clear-salt"]');
  var carryClearSalt = carryClearSaltMeta
    ? carryClearSaltMeta.getAttribute("content") : "";
  if (!/^[0-9a-f]{32}$/.test(carryClearSalt || "")) {
    carryClearSalt = "";
  }
  // A signal left behind by a tab that closed before
  // its cleanup timer ran is stale: drop it on load.
  try {
    if (window.localStorage) {
      window.localStorage.removeItem(CARRY_CLEAR_KEY);
    }
  } catch (err) { /* ignore */ }
  function carryTextHash(conversation, kind, text) {
    if (!carryClearSalt || !window.crypto ||
        !window.crypto.subtle) {
      return Promise.resolve(null);
    }
    return window.crypto.subtle.digest(
      "SHA-256",
      // Conversation and kind are bound into the hash
      // (track CM review), so a copied signal cannot be
      // retargeted to another conversation or kind.
      new TextEncoder().encode(
        carryClearSalt + "\0" + conversation +
        "\0" + kind + "\0" + text.trim())
    ).then(function (buf) {
      return Array.prototype.map.call(
        new Uint8Array(buf), function (b) {
          return ("0" + b.toString(16)).slice(-2);
        }).join("");
    }).catch(function () { return null; });
  }
  // Salt fingerprint (track CO): a tab left open across
  // a re-sign-in holds the old salt, so its hashes never
  // match a fresh tab and clears silently do nothing
  // there. The signal carries a short hash of the salt
  // itself (never the salt), so a receiving tab can tell
  // "different sign-in" apart from "different text" and
  // say to reload instead of staying silent. The salt
  // is 128 random bits, so its hash fingerprint cannot
  // be guessed back to the salt.
  var carrySaltFpPromise = null;
  function carrySaltFingerprint() {
    if (!carryClearSalt || !window.crypto ||
        !window.crypto.subtle) {
      return Promise.resolve(null);
    }
    if (!carrySaltFpPromise) {
      carrySaltFpPromise = window.crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(
          "carry-clear-salt-fp\0" + carryClearSalt)
      ).then(function (buf) {
        return Array.prototype.map.call(
          new Uint8Array(buf).slice(0, 8), function (b) {
            return ("0" + b.toString(16)).slice(-2);
          }).join("");
      }).catch(function () { return null; });
    }
    return carrySaltFpPromise;
  }
  function broadcastCarryClear(carry, kind, text) {
    var host = carry.closest
      ? carry.closest("[data-conversation]") : null;
    if (!host || !text || !text.trim()) return;
    var conversation = host.getAttribute(
      "data-conversation");
    Promise.all([
      carryTextHash(conversation, kind, text),
      carrySaltFingerprint(),
    ]).then(function (parts) {
      var hash = parts[0];
      var saltFp = parts[1];
      if (!hash) {
        // Never fall back to plaintext, and never fail
        // silently: the operator should know other tabs
        // may still hold the cleared text.
        var form = carry.closest("form");
        var status = form
          ? form.querySelector("[data-carry-status]")
          : null;
        if (status) {
          status.textContent = "Cleared here, but the " +
            "clear could not be synced to other tabs; " +
            "check them before continuing.";
        }
        return;
      }
      if (!window.localStorage) return;
      var nonce = String(Date.now()) + "-" +
        Math.random().toString(36).slice(2);
      try {
        window.localStorage.setItem(CARRY_CLEAR_KEY,
          JSON.stringify({ conversation: conversation,
            kind: kind, hash: hash, nonce: nonce,
            salt_fp: saltFp || "", at: Date.now() }));
      } catch (err) { return; }
      window.setTimeout(function () {
        try {
          var current = window.localStorage.getItem(
            CARRY_CLEAR_KEY);
          if (current &&
              JSON.parse(current).nonce === nonce) {
            window.localStorage.removeItem(
              CARRY_CLEAR_KEY);
          }
        } catch (err) { /* ignore */ }
      }, 500);
    });
  }
  // Undo for a cross-tab clear (track CG): the status
  // line that reports the clear carries an Undo button
  // for as long as the line stands (30 seconds, or
  // until another status replaces it). Undo restores
  // the cleared text only into fields still empty, so
  // text typed since the clear is never overwritten.
  function offerCarryUndo(status, carry, value, kind) {
    if (!status) return;
    var prior = status.querySelector("[data-carry-undo]");
    if (prior) prior.remove();
    var button = document.createElement("button");
    button.type = "button";
    button.setAttribute("data-carry-undo", "");
    button.textContent = "Undo clear";
    button.setAttribute("aria-label",
      "Undo the cross-tab clear of the " + kind +
      " preserve text in this section");
    status.appendChild(document.createTextNode(" "));
    status.appendChild(button);
    var timer = window.setTimeout(function () {
      button.remove();
    }, 30000);
    // Reading or tabbing to the button pauses its
    // expiry, so it cannot vanish mid-decision.
    ["mouseenter", "focus"].forEach(function (name) {
      button.addEventListener(name, function () {
        window.clearTimeout(timer);
      });
    });
    ["mouseleave", "blur"].forEach(function (name) {
      button.addEventListener(name, function () {
        window.clearTimeout(timer);
        timer = window.setTimeout(function () {
          button.remove();
        }, 30000);
      });
    });
    button.addEventListener("click", function () {
      window.clearTimeout(timer);
      button.remove();
      if (carry.value) {
        status.textContent = "Undo skipped: this " +
          "field has new text, so the cleared " + kind +
          " text was not put back over it. Nothing " +
          "was changed.";
        return;
      }
      carry.value = value;
      carry.dispatchEvent(
        new Event("input", { bubbles: true }));
      status.textContent = "Clear undone: the " + kind +
        " text is back in this section. Other tabs " +
        "that cleared it stay cleared.";
    });
  }
  var staleSaltHintShown = new Set();
  var seenCarryNonces = {};
  function showStaleSaltHint(signal) {
    // Once per conversation section (track CQ), and
    // only where that conversation is actually on the
    // page: a crafted signal cannot spam the hint or
    // reach other conversations, and a second stale
    // conversation still gets its own hint. Nothing
    // is cleared.
    if (staleSaltHintShown.has(signal.conversation) ||
        staleSaltHintShown.size >= 5) return;
    var sections = document.querySelectorAll(
      '[data-conversation="' + signal.conversation + '"]');
    for (var i = 0; i < sections.length; i++) {
      var carry = sections[i].querySelector(
        '[data-current-body="' + signal.kind + '"], ' +
        '[data-other-body="' + signal.kind + '"]');
      var form = carry ? carry.closest("form") : null;
      var status = form
        ? form.querySelector("[data-carry-status]")
        : null;
      // Only warn where preserved text is actually
      // held; a tab merely viewing the conversation
      // has nothing stale to reload for.
      if (!status || !carry.value.trim()) continue;
      staleSaltHintShown.add(signal.conversation);
      status.textContent = "A clear from another tab " +
        "could not be checked here because this tab " +
        "may be using an older sign-in. Copy the text " +
        "below first if you need it, then reload this " +
        "tab, " +
        "then check the " + signal.kind + " text in " +
        "this section before continuing.";
      return;
    }
  }
  window.addEventListener("storage", function (event) {
    if (event.key !== CARRY_CLEAR_KEY ||
        !event.newValue) return;
    var signal;
    try {
      signal = JSON.parse(event.newValue);
    } catch (err) { return; }
    if (!signal ||
        (signal.kind !== "reply" &&
         signal.kind !== "note") ||
        !/^[0-9]+$/.test(String(signal.conversation)) ||
        !/^[0-9a-f]{64}$/.test(signal.hash || "") ||
        typeof signal.at !== "number" ||
        Math.abs(Date.now() - signal.at) > 10000) {
      // Malformed or stale signal (a frozen tab thawing
      // late must not clear text re-entered since).
      return;
    }
    if (signal.nonce) {
      // A re-broadcast signal must not clear text
      // re-entered after the first delivery.
      if (seenCarryNonces[signal.nonce]) return;
      seenCarryNonces[signal.nonce] = true;
    }
    if (/^[0-9a-f]{16}$/.test(signal.salt_fp || "")) {
      // Salt fingerprint present (track CO): a mismatch
      // means the sending tab signed in separately, so
      // no hash here can ever match. Say so once
      // instead of silently keeping cleared text.
      carrySaltFingerprint().then(function (fp) {
        if (fp !== signal.salt_fp) {
          showStaleSaltHint(signal);
          return;
        }
        handleCarryClearSignal(signal);
      });
      return;
    }
    handleCarryClearSignal(signal);
  });
  function handleCarryClearSignal(signal) {
    document.querySelectorAll(
      '[data-conversation="' + signal.conversation + '"]'
    ).forEach(function (section) {
      section.querySelectorAll(
        '[data-current-body="' + signal.kind + '"], ' +
        '[data-other-body="' + signal.kind + '"]'
      ).forEach(function (carry) {
        if (!carry.value.trim()) return;
        var snapshot = carry.value;
        carryTextHash(signal.conversation, signal.kind, snapshot).then(function (hash) {
          if (hash !== signal.hash) return;
          // Edited while hashing: the snapshot verdict
          // no longer describes the field.
          if (carry.value !== snapshot) return;
          var form2 = carry.closest("form");
          var status2 = form2
            ? form2.querySelector("[data-carry-status]")
            : null;
          if (document.activeElement === carry) {
            // Never pull text from under the operator's
            // cursor; say what happened instead.
            if (status2) {
              status2.textContent = "The same " +
                signal.kind + " text was cleared in " +
                "another tab. This field was left " +
                "alone because you are editing it; " +
                "clear it too if you meant to remove it.";
            }
            return;
          }
          carry.value = "";
          // Fire the same input path as a manual clear
          // so sibling fields and dirty state agree.
          carry.dispatchEvent(
            new Event("input", { bubbles: true }));
          var form = carry.closest("form");
          var status = form
            ? form.querySelector("[data-carry-status]")
            : null;
          if (status) {
            status.textContent = "Cleared here too " +
              "because you cleared the same " +
              signal.kind + " text in another tab.";
            offerCarryUndo(status, carry, snapshot,
              signal.kind);
          }
        });
      });
    });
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
      // An intentional clear wins (track BW review), but
      // only over identical text (track CB, compared
      // trimmed because the server strips anyway, so a
      // trailing-newline variant cannot resurrect cleared
      // text): emptying one
      // preserve field clears the same kind's fields
      // across the conversation when they hold the same
      // paste, so the submit-time sync cannot resurrect
      // stale text. A different paste in another section
      // is the operator's separate text and survives,
      // with a status line saying it was kept.
      if (!carry.value && lastCarryValue) {
        var keptDifferent = false;
        var clearedIdentical = false;
        conversationCarries(carry, kind).forEach(
          function (other) {
            if (other === carry) return;
            if (other.value.trim() ===
                lastCarryValue.trim()) {
              if (other.value) clearedIdentical = true;
              other.value = "";
            } else if (other.value.trim()) {
              keptDifferent = true;
            }
          });
        var clearForm = carry.closest("form");
        var clearStatus = clearForm
          ? clearForm.querySelector(
            "[data-carry-status]") : null;
        if (clearStatus && keptDifferent) {
          clearStatus.textContent =
            "Different " + kind + " text in another " +
            "section is still there and will be saved " +
            "as its own version when you continue.";
        } else if (clearStatus && clearedIdentical) {
          clearStatus.textContent =
            "Identical " + kind + " text in another " +
            "section was also cleared.";
        }
        broadcastCarryClear(carry, kind, lastCarryValue);
      }
      lastCarryValue = carry.value;
    });
    box.addEventListener("input", function () {
      // Only clear an unchanged paste: text the operator
      // edited after pasting is theirs to keep.
      if (!box.value.trim() && pastedWhileBoxHadText &&
          carry.value === pastedValue && carry.value) {
        broadcastCarryClear(carry, kind, pastedValue);
        carry.value = "";
        pastedWhileBoxHadText = false;
        var form = carry.closest("form");
        var status = form
          ? form.querySelector("[data-carry-status]") : null;
        if (status) {
          status.textContent = "Paste cleared because " +
            "the " + kind + " box was cleared.";
          // A different paste in another section survives
          // this clear too; say so at the moment of
          // clearing, not only on preserve-field clears.
          var siblingKept = conversationCarries(
            carry, kind).some(function (other) {
              return other !== carry &&
                other.value.trim() &&
                other.value.trim() !==
                  pastedValue.trim();
            });
          if (siblingKept) {
            status.textContent += " Different " + kind +
              " text in another section is still there " +
              "and will be saved as its own version " +
              "when you continue.";
          }
        }
      }
    });
  });
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      // A repeated submit (back button, double click)
      // must not stack another set of extra fields.
      form.querySelectorAll("[data-extra-carry]").forEach(
        function (stale) { stale.remove(); });
      var section = form.closest("section");
      ["current", "other"].forEach(function (which) {
        var carry = form.querySelector(
          "[data-" + which + "-body]");
        if (!carry) return;
        var kind = carry.getAttribute(
          "data-" + which + "-body");
        var box = draftBox(section, kind);
        // Distinct paste rescue (track CB): every
        // different text the operator left for this kind
        // must reach the server, not just one of them.
        // The box text wins the carry field itself; a
        // different paste in this field, or in another
        // form's preserve field for the same conversation
        // (Cross-form sync (track BW)), rides along as an
        // extra field the server parks as its own
        // version, so no distinct paste is stranded or
        // overwritten.
        // Provenance (track CD): each candidate names
        // the section it came from, so the parked
        // version can say where it was rescued from.
        // The server accepts only its own source codes
        // and renders its own wording.
        function carrySource(sourceCarry) {
          var owner = sourceCarry.closest("form");
          var action = owner
            ? (owner.getAttribute("action") || "") : "";
          if (action.indexOf("draft-undiscard") !== -1) {
            return "discarded";
          }
          if (owner && owner !== form) return "older";
          return "preserve";
        }
        var candidates = [];
        var seen = {};
        function addCandidate(sourceCarry) {
          var value = sourceCarry.value;
          var text = (value || "").trim();
          if (text && !seen[text]) {
            seen[text] = true;
            candidates.push({ value: value,
              source: carrySource(sourceCarry) });
          }
        }
        addCandidate(carry);
        if (section) {
          conversationCarries(carry, kind).forEach(
            function (other) {
              if (other !== carry) {
                addCandidate(other);
              }
            });
        }
        var boxWins = !!(box && box.value.trim());
        var finalValue = boxWins
          ? box.value
          : (candidates.length ? candidates[0].value : "");
        carry.value = finalValue;
        // Name where the main text came from (track
        // CG): the main box, or the preserve section
        // whose paste won the field when the box was
        // empty, so the parked version is labeled
        // truthfully instead of always as main-box text.
        if (finalValue.trim()) {
          var mainSource = document.createElement("input");
          mainSource.type = "hidden";
          mainSource.name = which + "_body_source";
          mainSource.setAttribute("data-extra-carry", "");
          mainSource.value = boxWins
            ? "main" : candidates[0].source;
          form.appendChild(mainSource);
        }
        candidates.forEach(function (candidate) {
          if (candidate.value.trim() ===
              finalValue.trim()) return;
          var extra = document.createElement("input");
          extra.type = "hidden";
          extra.name = "extra_" + which + "_body";
          extra.setAttribute("data-extra-carry", "");
          extra.value = candidate.value;
          form.appendChild(extra);
          var source = document.createElement("input");
          source.type = "hidden";
          source.name = "extra_" + which + "_body_source";
          source.setAttribute("data-extra-carry", "");
          source.value = candidate.source;
          form.appendChild(source);
        });
      });
      // Logging out clears builder drafts so the next person on
      // this browser cannot restore them.
      if ((form.getAttribute("action") || "").indexOf("logout") !== -1 &&
          window.localStorage) {
        Object.keys(window.localStorage)
          .filter(function (k) {
            return k.indexOf("datawatch-builder-draft:") === 0 ||
              k === CARRY_CLEAR_KEY;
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
  // Transitions kit (track ED): skeleton handoff,
  // button-to-progress, origin-aware menu, hold-to-confirm,
  // tab pill glide. Transform and opacity only. Reduced
  // motion makes every change instant via the stylesheet;
  // focus, Escape, and aria-live carry the meaning.
  var reducedMotion = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)");

  function showSkeleton() {
    var skeleton = document.querySelector("[data-skeleton]");
    var main = document.getElementById("main");
    if (!skeleton) return;
    skeleton.classList.add("is-active");
    if (main) main.setAttribute("aria-busy", "true");
    window.setTimeout(hideSkeleton, 15000);
  }
  function hideSkeleton() {
    var skeleton = document.querySelector("[data-skeleton]");
    var main = document.getElementById("main");
    if (skeleton) skeleton.classList.remove("is-active");
    if (main) main.removeAttribute("aria-busy");
  }
  window.addEventListener("pageshow", hideSkeleton);
  document.addEventListener("click", function (event) {
    var link = event.target.closest
      ? event.target.closest("a[href]") : null;
    if (!link || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey) return;
    var href = link.getAttribute("href") || "";
    if (href.charAt(0) === "#" || href.indexOf("http") === 0 &&
        link.host !== window.location.host) return;
    if (link.hasAttribute("download")) return;
    showSkeleton();
  });

  // Button-to-progress: reserve the button width so nothing
  // shifts, add the gliding bar, announce once.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      var btn = form.querySelector(
        'button[type="submit"], input[type="submit"]');
      if (btn && btn.tagName === "BUTTON" &&
          !btn.querySelector(".btn-progress-bar")) {
        btn.style.minWidth = btn.offsetWidth + "px";
        btn.classList.add("btn-progress");
        var bar = document.createElement("span");
        bar.className = "btn-progress-bar";
        bar.setAttribute("aria-hidden", "true");
        btn.appendChild(bar);
      }
      var live = document.querySelector("[data-progress-live]");
      if (live) live.textContent = "Working, please wait.";
      showSkeleton();
    });
  });

  // Origin-aware menu: scale and fade from the opening
  // button, Escape closes and returns focus, arrows move.
  document.querySelectorAll("[data-menu]").forEach(
    function (wrap) {
      var button = wrap.querySelector("[data-menu-button]");
      var panel = wrap.querySelector("[data-menu-panel]");
      if (!button || !panel) return;
      wrap.classList.add("menu-js");
      var items = Array.prototype.slice.call(
        panel.querySelectorAll("a[href]"));
      function close(returnFocus) {
        panel.classList.remove("is-open");
        button.setAttribute("aria-expanded", "false");
        if (returnFocus) button.focus();
      }
      function open() {
        var rect = button.getBoundingClientRect();
        panel.style.transformOrigin =
          Math.round(rect.width / 2) + "px 0";
        panel.classList.add("is-open");
        button.setAttribute("aria-expanded", "true");
        if (items.length) items[0].focus();
      }
      button.addEventListener("click", function () {
        if (panel.classList.contains("is-open")) close(false);
        else open();
      });
      wrap.addEventListener("keydown", function (event) {
        if (event.key === "Escape" &&
            panel.classList.contains("is-open")) {
          event.preventDefault();
          close(true);
        }
        if ((event.key === "ArrowDown" ||
             event.key === "ArrowUp") &&
            panel.classList.contains("is-open")) {
          event.preventDefault();
          var index = items.indexOf(document.activeElement);
          var next = event.key === "ArrowDown"
            ? Math.min(index + 1, items.length - 1)
            : Math.max(index - 1, 0);
          if (items[next]) items[next].focus();
        }
      });
      document.addEventListener("click", function (event) {
        if (panel.classList.contains("is-open") &&
            !wrap.contains(event.target)) close(false);
      });
    });

  // Hold-to-confirm: destructive only. Holding fills the bar;
  // releasing early cancels. The checkbox plus submit button
  // beside it is the keyboard alternative and always works.
  document.querySelectorAll("[data-hold-confirm]").forEach(
    function (button) {
      var form = button.closest("form");
      var bar = button.querySelector("[data-hold-bar]");
      if (!form || !bar) return;
      var timer = null;
      var started = 0;
      var HOLD_MS = 1200;
      function cancel() {
        if (!timer) return;
        window.cancelAnimationFrame(timer);
        timer = null;
        bar.style.transform = "scaleX(0)";
        var live = document.querySelector(
          "[data-progress-live]");
        if (live) {
          live.textContent =
            "Hold released early, nothing was deleted.";
        }
      }
      function tick(now) {
        var fraction = Math.min((now - started) / HOLD_MS, 1);
        bar.style.transform = "scaleX(" + fraction + ")";
        if (fraction >= 1) {
          timer = null;
          var alternative = form.querySelector(
            "[data-hold-alternative]");
          if (alternative) alternative.checked = true;
          if (form.requestSubmit) form.requestSubmit();
          else form.submit();
          return;
        }
        timer = window.requestAnimationFrame(tick);
      }
      function start(event) {
        if (event.type === "pointerdown" &&
            event.button !== 0) return;
        event.preventDefault();
        started = performance.now();
        if (reducedMotion && reducedMotion.matches) {
          bar.style.transform = "scaleX(1)";
        }
        timer = window.requestAnimationFrame(tick);
      }
      button.addEventListener("pointerdown", start);
      button.addEventListener("pointerup", cancel);
      button.addEventListener("pointerleave", cancel);
      button.addEventListener("pointercancel", cancel);
      button.addEventListener("blur", cancel);
      button.addEventListener("contextmenu", function (event) {
        event.preventDefault();
        cancel();
      });
      button.addEventListener("keydown", function (event) {
        if ((event.key === "Enter" || event.key === " ") &&
            !event.repeat && !timer) start(event);
      });
      button.addEventListener("keyup", function (event) {
        if (event.key === "Enter" || event.key === " ") cancel();
      });
    });

  // Tab pill glide: one pill glides behind the hovered,
  // focused, or current section link by transform only.
  document.querySelectorAll("[data-tab-pill]").forEach(
    function (nav) {
      var pill = nav.querySelector("[data-tab-pill-indicator]");
      var links = Array.prototype.slice.call(
        nav.querySelectorAll("a[href]"));
      if (!pill || !links.length) return;
      function move(link) {
        pill.style.width = link.offsetWidth + "px";
        pill.style.height = link.offsetHeight + "px";
        pill.style.transform =
          "translate(" + link.offsetLeft + "px," +
          link.offsetTop + "px)";
        pill.style.opacity = "1";
      }
      function current() {
        var hash = window.location.hash;
        var match = links.filter(function (link) {
          return link.getAttribute("href") === hash;
        })[0] || links[0];
        links.forEach(function (link) {
          if (link === match) {
            link.setAttribute("aria-current", "true");
          } else {
            link.removeAttribute("aria-current");
          }
        });
        move(match);
      }
      links.forEach(function (link) {
        link.addEventListener("mouseenter", function () {
          move(link);
        });
        link.addEventListener("focus", function () {
          move(link);
        });
        link.addEventListener("click", function () {
          links.forEach(function (other) {
            other.removeAttribute("aria-current");
          });
          link.setAttribute("aria-current", "true");
          move(link);
        });
      });
      nav.addEventListener("mouseleave", current);
      window.addEventListener("resize", current);
      current();
    });
})();
