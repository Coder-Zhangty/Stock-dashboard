"""Bounded local extraction; this process does not read credentials or call a model."""
import csv
from contextlib import closing
from io import BytesIO, StringIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

MAX_BYTES = 8_000_000
MAX_TOTAL_TEXT = 250_000
MAX_LOCATORS = 160
MAX_SCAN_PAGES = 10


def limit_resources():
    try:
        import resource
    except ImportError:
        return
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (24, 24))


def text(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def source(data, extension):
    if extension == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            return "unsupported", []
        pages = len(reader.pages)
        chunks = [(f"p.{i+1}", reader.pages[i].extract_text() or "") for i in range(min(pages, MAX_LOCATORS))]
        return ("partial" if pages > MAX_LOCATORS else "ready") if any(value.strip() for _, value in chunks) else "needs_ocr", chunks
    if extension == ".docx":
        from docx import Document

        with ZipFile(BytesIO(data)) as zip_file:
            entries = zip_file.infolist()
            if len(entries) > 1000 or sum(item.file_size for item in entries) > MAX_BYTES * 4:
                return "unsupported", []
        doc = Document(BytesIO(data))
        sections = [(f"paragraph {i}", part.text) for i, part in enumerate(doc.paragraphs, 1) if part.text.strip()]
        for i, table in enumerate(doc.tables, 1):
            sections.extend((f"table {i}, row {j}", " | ".join(cell.text for cell in row.cells)) for j, row in enumerate(table.rows, 1))
        return "ready", sections
    if extension == ".csv":
        return "ready", [(f"row {index}", " | ".join(row)) for index, row in enumerate(csv.reader(StringIO(text(data))), 1)]
    if extension in {".txt", ".md"}:
        return "ready", [(f"block {index//25+1}", "\n".join(lines[index:index+25]))
                         for lines in (text(data).splitlines(),) for index in range(0, len(lines), 25)]
    return "unsupported", []


def recognize_pdf(data, entries, executable, languages):
    from pypdfium2 import PdfDocument

    chunks = {}
    with closing(PdfDocument(data)) as pdf:
        for i, (label, body) in enumerate(entries):
            if body.strip() or len(chunks) >= MAX_SCAN_PAGES:
                continue
            with closing(pdf[i]) as page:
                width, height = page.get_size()
                if min(width, height) <= 0:
                    continue
                with closing(page.render(scale=min(2.5, 1750/max(width, height)))) as bitmap:
                    with BytesIO() as png:
                        bitmap.to_pil().save(png, format="PNG")
                        raw = png.getvalue()
            try:
                output = subprocess.run([executable, "stdin", "stdout", "-l", languages, "--psm", "3", "tsv"],
                                        input=raw, check=True, timeout=5, capture_output=True)
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
                continue
            words = []
            confs = []
            for row in csv.DictReader(StringIO(output.stdout.decode("utf-8")), delimiter="\t", quoting=csv.QUOTE_NONE):
                word = (row.get("text") or "").strip()
                try:
                    confidence = float(row.get("conf") or -1)
                except ValueError:
                    continue
                if word and 0 <= confidence <= 100:
                    words.append(word)
                    confs.append(confidence)
            # Count attempted pages too, so poor scans cannot extend the work unboundedly.
            chunks[label] = (" ".join(words), round(sum(confs)/len(confs)) if confs else None)
    return chunks


def extract(data, extension, executable=None, languages="eng"):
    status, entries = source(data, extension)
    recognized = recognize_pdf(data, entries, executable, languages) if executable and extension == ".pdf" else {}
    used_ocr = any(body for body, _ in recognized.values())
    if used_ocr:
        if any(not body.strip() and not recognized.get(label, ("",))[0] for label, body in entries) or status == "partial":
            status = "partial"
        else:
            status = "ready"
    used, locators = 0, []
    for label, body in entries:
        extraction, confidence = "text", None
        if label in recognized and recognized[label][0]:
            body, confidence = recognized[label]
            extraction = "ocr"
        body = body.replace("\x00", "").strip()
        if not body:
            continue
        if len(locators) >= MAX_LOCATORS or used >= MAX_TOTAL_TEXT:
            status = "partial"
            break
        if len(body) > MAX_TOTAL_TEXT-used:
            body = body[:MAX_TOTAL_TEXT-used]
            status = "partial"
        used += len(body)
        for i in range(0, len(body), 1800):
            if len(locators) >= MAX_LOCATORS:
                return {"status": "partial", "chunks": locators, "extraction": "ocr" if used_ocr else "text"}
            locators.append({"label": label if i == 0 else f"{label} · {i//1800+1}", "body": body[i:i+1800],
                             "extraction": extraction, "confidence": confidence, "start_offset": i,
                             "end_offset": min(i+1800, len(body))})
    return {"status": status, "chunks": locators, "extraction": "ocr" if used_ocr else "text"}


if __name__ == "__main__":
    limit_resources()
    incoming = sys.stdin.buffer.read(MAX_BYTES+1)
    if not incoming or len(incoming) > MAX_BYTES:
        sys.exit(2)
    try:
        output = extract(incoming, *sys.argv[1:])
    except (ValueError, RuntimeError, OSError, UnicodeError, MemoryError, ImportError):
        sys.exit(3)
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8"))
