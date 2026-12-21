"""Shared source-note parsing and provenance helpers for P1 clinical text."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Note:
    def __init__(self):
        self.text = ""
        self.spans: list[dict] = []

    def add(self, paragraph: str, refs: list[str] | None = None) -> None:
        start = len(self.text)
        paragraph = paragraph.strip()
        self.text += paragraph + "\n\n"
        if refs:
            self.spans.append({"start": start, "end": start + len(paragraph),
                               "source_rows": refs})

    def add_joined(self, sentences: list[tuple[str, list[str]]]) -> None:
        """Put several sourced sentences in one paragraph, retaining exact spans."""
        for i, (sentence, refs) in enumerate(sentences):
            if i:
                self.text += " "
            start = len(self.text)
            self.text += sentence.strip()
            self.spans.append({"start": start, "end": len(self.text),
                               "source_rows": refs})
        self.text += "\n\n"


def parse(text: str, spans: list[dict]) -> dict:
    parts: dict = {}
    for span in spans:
        s = text[span["start"]:span["end"]].strip()
        refs = span["source_rows"]
        if s.startswith("Patient ID: "):
            m = re.fullmatch(r"Patient ID: ([\w-]+)\s+Age: (\d+)\s+Sex: (\w+)\s+Date of service: (\d{4}-\d{2}-\d{2})", s)
            if not m:
                raise ValueError(f"Unexpected header: {s}")
            parts["header"] = (*m.groups(), refs)
        elif s.startswith("Admission: "):
            m = re.fullmatch(r"Admission: (\d{4}-\d{2}-\d{2})\. Discharge: (\d{4}-\d{2}-\d{2})\. The admission record describes (.+)\.", s)
            if not m:
                raise ValueError(f"Unexpected admission: {s}")
            parts["encounter"] = ("inpatient", *m.groups(), refs)
        elif s.startswith("This "):
            m = re.fullmatch(r"This ([\w-]+) visit was documented as (.+)\.", s)
            if not m:
                raise ValueError(f"Unexpected visit: {s}")
            parts["encounter"] = ("visit", *m.groups(), refs)
        elif s.startswith("Charted conditions at this encounter include "):
            parts["conditions"] = (s.removeprefix("Charted conditions at this encounter include ").removesuffix("."), refs)
        elif s.startswith("At registration, the recorded primary insurance response was '"):
            m = re.fullmatch(r"At registration, the recorded primary insurance response was '(.+)'\.", s)
            if not m:
                raise ValueError(f"Unexpected insurance: {s}")
            parts["insurance"] = (m.group(1), refs)
        elif s.startswith("Measurements recorded on this encounter include "):
            parts["measurements"] = (s.removeprefix("Measurements recorded on this encounter include ").removesuffix("."), refs)
        elif s.startswith("Medication orders associated with this encounter include "):
            parts["medications"] = (s.removeprefix("Medication orders associated with this encounter include ").removesuffix("."), refs)
        elif s.startswith("The procedure record includes "):
            parts["procedures"] = (s.removeprefix("The procedure record includes ").removesuffix("."), refs)
        elif s.startswith("During the admission, recorded procedures include "):
            parts["procedures"] = (s.removeprefix("During the admission, recorded procedures include ").removesuffix("."), refs)
        else:
            raise ValueError(f"Unrecognized source paragraph: {s}")
    if not {"header", "encounter"} <= parts.keys():
        raise ValueError("Missing patient header or encounter context")
    return parts


def natural_list(payload: str) -> str:
    """Vary list prose without changing any clinical term or measurement."""
    items = payload.split("; ")
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"
