// Contract builder draft safety: unsaved-work warning plus a
// browser-local draft that survives navigation and session expiry.
//
// The draft lives only in this browser (localStorage), keyed by the
// builder path, so /datasets/new and each dataset edit keep separate
// drafts. It is cleared only after the server accepts a
// save (a one-time server flash names the draft key on
// the next page), never on the submit click itself: a
// rejected submit
// (stale form token, validation) must not destroy the only
// copy of the typed work. Nothing is
// sent to the server until the owner saves. On return, a banner
// offers Restore or Discard; restoring never happens silently,
// because the server-rendered form may hold a newer saved version.
(function () {
  var form = document.getElementById("contract-builder");
  if (!form || !window.localStorage) {
    return;
  }
  var KEY = "datawatch-builder-draft:" +
    (form.getAttribute("data-draft-user") || "anon") + ":" +
    window.location.pathname;
  var submitting = false;
  var clearedElsewhere = false;

  function fields() {
    return Array.prototype.filter.call(
      form.querySelectorAll("input[name], select[name], textarea[name]"),
      function (el) {
        return el.name !== "csrf_token" &&
          el.name !== "create_token" && el.type !== "file" &&
          el.type !== "submit" && el.type !== "button";
      });
  }

  function snapshot() {
    var data = {};
    fields().forEach(function (el) {
      var value = (el.type === "checkbox" || el.type === "radio")
        ? (el.checked ? el.value : null)
        : el.value;
      if (!data[el.name]) {
        data[el.name] = [];
      }
      data[el.name].push(value);
    });
    return data;
  }

  var initial = JSON.stringify(snapshot());

  function isDirty() {
    return JSON.stringify(snapshot()) !== initial;
  }

  var saveTimer = null;
  function queueSave() {
    if (clearedElsewhere) { return; }
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(function () {
      try {
        if (isDirty()) {
          window.localStorage.setItem(KEY, JSON.stringify({
            saved_at: new Date().toISOString(),
            fields: snapshot()
          }));
        } else {
          window.localStorage.removeItem(KEY);
        }
      } catch (err) {
        // Storage full or blocked: the beforeunload warning below
        // still protects the work in this tab.
      }
    }, 400);
  }

  form.addEventListener("input", queueSave);
  form.addEventListener("change", queueSave);
  // Another tab logging out, saving, or discarding removes
  // the draft. Stop autosaving here so this tab does not
  // resurrect a draft the user just cleared.
  window.addEventListener("storage", function (event) {
    if (event.key === KEY && event.newValue === null) {
      clearedElsewhere = true;
      window.clearTimeout(saveTimer);
    }
  });
  form.addEventListener("submit", function () {
    // Keep the draft: the server deletes it via a one-time
    // flash after a successful save. A rejected submit
    // (stale form token, validation) must not destroy the
    // only copy of the typed work.
    submitting = true;
  });

  window.addEventListener("beforeunload", function (event) {
    if (!submitting && isDirty()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  function restore(data) {
    // Grow column rows first so every drafted column has a home.
    var wanted = (data.col_name || []).length;
    var addCol = document.getElementById("add-col");
    var guard = 0;
    while (addCol && guard < 250 &&
           form.querySelectorAll('[name="col_name"]').length < wanted) {
      addCol.click();
      guard += 1;
    }
    var seen = {};
    fields().forEach(function (el) {
      var index = seen[el.name] || 0;
      seen[el.name] = index + 1;
      var values = data[el.name];
      if (!values || index >= values.length) {
        return;
      }
      if (el.type === "checkbox" || el.type === "radio") {
        el.checked = values[index] !== null && values[index] === el.value;
      } else {
        el.value = values[index] === null ? "" : values[index];
      }
      el.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  var raw = null;
  try {
    raw = window.localStorage.getItem(KEY);
  } catch (err) { /* ignore */ }
  if (!raw) {
    return;
  }
  var draft;
  try {
    draft = JSON.parse(raw);
  } catch (err) {
    return;
  }
  if (!draft || !draft.fields ||
      JSON.stringify(draft.fields) === initial) {
    return;
  }

  var banner = document.createElement("section");
  banner.className = "note";
  banner.setAttribute("aria-label", "Unsaved builder draft");
  // Drafts expire after 48 hours so client details do not linger
  // on a shared computer.
  var age = draft.saved_at
    ? Date.now() - Date.parse(draft.saved_at) : Infinity;
  if (!(age >= 0 && age <= 48 * 3600 * 1000)) {
    try {
      window.localStorage.removeItem(KEY);
    } catch (err) { /* ignore */ }
    return;
  }
  var text = document.createElement("p");
  var when = " from " +
    draft.saved_at.replace("T", " ").slice(0, 16) + " UTC";
  var name = draft.fields.dataset_name &&
    draft.fields.dataset_name[0];
  var until = new Date(
    Date.parse(draft.saved_at) + 48 * 3600 * 1000)
    .toISOString().replace("T", " ").slice(0, 16) + " UTC";
  text.textContent = "An unsaved builder draft" +
    (name ? " for \"" + name + "\"" : "") + " was saved on this " +
    "computer" + when + ", when you left or your session " +
    "expired. It is kept until " + until + ", then deletes " +
    "itself. Restoring replaces what the form shows now with " +
    "your typed entries; an uploaded file is not restored. " +
    "Drafts are stored only in this browser and are deleted " +
    "when you log out. On a shared computer, discard it " +
    "instead: anyone using this browser could restore it.";
  var restoreBtn = document.createElement("button");
  restoreBtn.type = "button";
  restoreBtn.className = "btn";
  restoreBtn.textContent = "Restore draft";
  var discardBtn = document.createElement("button");
  discardBtn.type = "button";
  discardBtn.className = "btn";
  discardBtn.textContent = "Discard draft";
  function focusFormStart() {
    // Removing the banner would drop keyboard focus to the top
    // of the page; land in the form instead.
    var target = document.getElementById("dataset_name") ||
      form.querySelector("input[name], select[name], textarea[name]");
    if (target) {
      target.focus();
    }
  }
  restoreBtn.addEventListener("click", function () {
    restore(draft.fields);
    banner.remove();
    queueSave();
    focusFormStart();
  });
  discardBtn.addEventListener("click", function () {
    try {
      window.localStorage.removeItem(KEY);
    } catch (err) { /* ignore */ }
    banner.remove();
    focusFormStart();
  });
  banner.appendChild(text);
  banner.appendChild(restoreBtn);
  banner.appendChild(discardBtn);
  form.parentNode.insertBefore(banner, form);
})();
