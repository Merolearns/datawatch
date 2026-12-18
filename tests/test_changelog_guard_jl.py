"""Track JL: changelog concatenation guard.

Landing unions repeatedly merged two tracks' changelog items into
one string, truncating the first item where the second began. These
pins fail on that pattern without flagging legitimate long items:
a known item label appearing twice or away from the start, an item
starting lowercase (its label was lost), an exact duplicate
inside one entry (one repeated closing line is allowlisted), or
one item containing another same-entry item's full text. Merges
happen within an entry, so containment stays scoped there. Two
unlabelled plain items merged cleanly remain a known gap: no
rule here can tell that from one legitimate two-sentence item.
"""

import changelog

LABELS = (
    "Internal maintenance:",
    "Easier to read:",
    "Reliability:",
    "Safety:",
    "Polish:",
    "Pilot:",
    "Visibility:",
    "Accessibility:",
    "Operator safety:",
    "Agents:",
)


REPEATED_OK = (
    "Internal maintenance only. No change to your file checks, "
    "and no action needed."
)


def _defects(entries):
    defects = []
    for entry in entries:
        seen = set()
        for item in entry["items"]:
            if item in seen and item != REPEATED_OK:
                defects.append(f"duplicate in {entry['date']}: {item}")
            seen.add(item)
            if item[:1].islower():
                defects.append(f"lowercase start: {item}")
            for label in LABELS:
                count = item.count(label)
                if count > 1 or (count == 1 and not item.startswith(label)):
                    defects.append(f"label {label!r} merged into: {item}")
            for other in entry["items"]:
                if other is not item and other != item and len(other) >= 40:
                    if other in item:
                        defects.append(f"item contains another item: {item}")
                        break
    return defects


def test_real_changelog_has_no_merged_items():
    assert _defects(changelog.ENTRIES) == []


def test_guard_flags_two_items_merged_into_one():
    merged = [
        {
            "date": "2026-12-17",
            "title": "Tidier under the hood",
            "items": [
                "Internal maintenance: the first thing moved into "
                "its own focused module, with behavior "
                "Internal maintenance: the second thing moved into "
                "its own focused module, with behavior unchanged.",
                "Internal maintenance: a separate item, with "
                "behavior unchanged.",
            ],
        }
    ]
    defects = _defects(merged)
    assert len(defects) == 1
    assert "merged into" in defects[0]


def test_guard_flags_lost_label_and_contained_item():
    entries = [
        {
            "date": "2026-12-17",
            "title": "Tidier under the hood",
            "items": [
                "acknowledgement queues moved into their own "
                "focused module, with behavior unchanged.",
                "A long item that repeats a whole other item. "
                "Internal maintenance only. No change to your "
                "file checks, and no action needed.",
                "Internal maintenance only. No change to your "
                "file checks, and no action needed.",
            ],
        }
    ]
    defects = _defects(entries)
    assert any("lowercase start" in defect for defect in defects)
    assert any("contains another item" in defect for defect in defects)
    duplicated = [
        {
            "date": "2026-12-17",
            "title": "Tidier under the hood",
            "items": [
                "Internal maintenance: one thing moved, with "
                "behavior unchanged.",
                "Internal maintenance: one thing moved, with "
                "behavior unchanged.",
            ],
        }
    ]
    assert any("duplicate" in defect for defect in _defects(duplicated))


def test_guard_passes_legitimate_long_items():
    entries = [
        {
            "date": "2026-12-15",
            "title": "Safety",
            "items": [
                "Safety: webhook deliveries can now be signed. "
                "Generate a per-dataset signing secret and each "
                "delivery carries a timestamp and signature your "
                "receiver can verify. Rotating asks for your "
                "password and can keep the old secret signing "
                "beside the new one for an overlap window you "
                "choose, so your receiver can switch without a "
                "gap; revoking also asks for your password and "
                "takes effect at once.",
                "Internal maintenance only. No change to your "
                "file checks, and no action needed.",
            ],
        },
        {
            "date": "2026-12-14",
            "title": "Safety",
            "items": [
                "Internal maintenance only. No change to your "
                "file checks, and no action needed.",
            ],
        },
    ]
    assert _defects(entries) == []
