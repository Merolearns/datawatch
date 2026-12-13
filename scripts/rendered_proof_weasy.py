"""Track AP WeasyPrint print-to-PDF proof step.

Run with a Python that has weasyprint and pypdf installed (the
workspace WeasyPrint venv). The main harness renders run and share
HTML to files, then calls this script with a JSON manifest of
{label, html_path, base_url, pdf_path, expect: [strings]} entries.
Each page is rendered to PDF, text is extracted, and every expected
string must appear (whitespace-normalized). Track AV also returns
positioned text runs per page (pypdf visitor: text-matrix origin
transformed by the current transformation matrix) with each page's
MediaBox, so the harness can assert identity text is placed inside
the page box, not merely present in the file. Prints one JSON
document on stdout; exits nonzero when any expectation is missing.
"""

import json
import re
import sys


def normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def positioned_pages(reader):
    """Per-page positioned runs and MediaBox through pypdf."""
    pages = []
    for page in reader.pages:
        runs = []

        def visitor(text, cm, tm, _font, _size):
            if not text or not text.strip():
                return
            # User-space origin: text matrix translation carried
            # through the current transformation matrix.
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            runs.append({"text": text,
                         "x": round(float(x), 2),
                         "y": round(float(y), 2)})

        page.extract_text(visitor_text=visitor)
        # Viewers and printers honor CropBox over MediaBox.
        box = page.cropbox
        pages.append({
            "mediabox": [float(box.lower_left[0]),
                         float(box.lower_left[1]),
                         float(box.upper_right[0]),
                         float(box.upper_right[1])],
            "runs": runs,
        })
    return pages


def main():
    manifest = json.load(open(sys.argv[1]))
    from pypdf import PdfReader
    from weasyprint import HTML

    results = []
    failed = False
    for entry in manifest:
        HTML(filename=entry["html_path"],
             base_url=entry["base_url"]).write_pdf(entry["pdf_path"])
        reader = PdfReader(entry["pdf_path"])
        text = normalize("\n".join(
            page.extract_text() or "" for page in reader.pages))
        missing = [s for s in entry["expect"]
                   if normalize(s) not in text]
        if missing:
            failed = True
        results.append({
            "label": entry["label"],
            "pages": len(reader.pages),
            "missing": missing,
            "text_chars": len(text),
            "positioned": positioned_pages(reader),
        })
    print(json.dumps({"results": results}))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
