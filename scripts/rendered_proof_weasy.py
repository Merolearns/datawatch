"""Track AP WeasyPrint print-to-PDF proof step.

Run with a Python that has weasyprint and pypdf installed (the
workspace WeasyPrint venv). The main harness renders run and share
HTML to files, then calls this script with a JSON manifest of
{label, html_path, base_url, pdf_path, expect: [strings]} entries.
Each page is rendered to PDF, text is extracted, and every expected
string must appear (whitespace-normalized). Prints one JSON document
on stdout; exits nonzero when any expectation is missing.
"""

import json
import re
import sys


def normalize(text):
    return re.sub(r"\s+", " ", text).strip()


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
        })
    print(json.dumps({"results": results}))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
