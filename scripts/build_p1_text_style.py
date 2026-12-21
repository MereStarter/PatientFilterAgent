"""Re-render the frozen P1 development notes with varied clinical-note prose.

The source notes, not an LLM, determine every patient fact. This is a style
augmentation for synthetic charts; it does not turn them into real records.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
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


def render(parts: dict, kind: str, style: str) -> Note:
    patient, age, sex, day, header_refs = parts["header"]
    n = Note()
    if kind == "discharge_summary":
        n.add("DISCHARGE SUMMARY" if style == "discharge_sections" else "HOSPITAL DISCHARGE NOTE")
    else:
        n.add({"visit_sections": "ENCOUNTER NOTE", "visit_narrative": "CLINICAL VISIT RECORD",
               "visit_compact": "OUTPATIENT NOTE"}[style])

    headers = {
        "visit_sections": f"Service date: {day} | Patient ID: {patient} | Age: {age} | Sex: {sex}",
        "visit_narrative": f"Patient {patient}, age {age}, sex {sex}; seen {day}.",
        "visit_compact": f"{day}  |  ID {patient}  |  {age} years  |  {sex}",
        "discharge_sections": f"Patient ID: {patient} | Age: {age} | Sex: {sex} | Admission date: {day}",
        "discharge_narrative": f"Patient {patient}, age {age}, sex {sex}; admitted {day}.",
    }
    narrative = style in ("visit_narrative", "discharge_narrative")
    pending: list[tuple[str, list[str]]] = []
    if narrative:
        pending.append((headers[style], header_refs))
    else:
        n.add(headers[style], header_refs)

    encounter = parts["encounter"]
    if kind == "discharge_summary":
        if encounter[0] != "inpatient":
            raise ValueError("Discharge summary does not have an inpatient source")
        _, admit, discharge, desc, refs = encounter
        context = (f"Hospital stay\nAdmitted {admit}; discharged {discharge}. Admission record: {desc}."
                   if style == "discharge_sections" else
                   f"The hospital record lists an admission on {admit} and discharge on {discharge}; "
                   f"the encounter was described as {desc}.")
    else:
        if encounter[0] != "visit":
            raise ValueError("Visit note does not have a visit source")
        _, encounter_class, desc, refs = encounter
        context = {
            "visit_sections": f"Encounter\nClass: {encounter_class}. Recorded description: {desc}.",
            "visit_narrative": f"The {encounter_class} encounter was recorded as {desc}.",
            "visit_compact": f"Encounter: {desc} ({encounter_class}).",
        }[style]
    if narrative:
        pending.append((context, refs))
    else:
        n.add(context, refs)

    def fact(name: str) -> None:
        if name not in parts:
            return
        payload, sources = parts[name]
        if style == "visit_sections":
            prefix = {"conditions": "Recorded conditions\n", "measurements": "Objective measurements\n",
                      "medications": "Medication orders\n", "procedures": "Procedure record\n",
                      "insurance": "Registration\nPrimary insurance response: "}[name]
            paragraph = prefix + payload + "."
        elif style == "visit_narrative":
            prefix = {"conditions": "The chart records these conditions: ",
                      "measurements": "Measurements from this encounter: ",
                      "medications": "Medication orders entered at this encounter: ",
                      "procedures": "Procedures listed for this encounter: ",
                      "insurance": "The recorded primary insurance response was "}[name]
            paragraph = prefix + (payload if name == "insurance" else natural_list(payload)) + "."
        elif style == "visit_compact":
            prefix = {"conditions": "Chart problems: ", "measurements": "Observed: ",
                      "medications": "Orders, medication: ", "procedures": "Procedure entries: ",
                      "insurance": "Registration field, primary insurance: "}[name]
            paragraph = prefix + payload + "."
        elif style == "discharge_sections":
            prefix = {"conditions": "Conditions documented during this stay\n",
                      "measurements": "Recorded measurements\n", "medications": "Medication orders\n",
                      "procedures": "Recorded procedures\n", "insurance": "Registration\nPrimary insurance response: "}[name]
            paragraph = prefix + payload + "."
        else:
            prefix = {"conditions": "The admission record lists ",
                      "measurements": "Recorded measurements include ",
                      "medications": "Medication orders associated with the stay include ",
                      "procedures": "The procedure record lists ",
                      "insurance": "The primary insurance response on file was "}[name]
            paragraph = prefix + (payload if name == "insurance" else natural_list(payload)) + "."
        if narrative:
            pending.append((paragraph, sources))
        else:
            n.add(paragraph, sources)

    order = {
        "visit_sections": ("conditions", "measurements", "medications", "procedures", "insurance"),
        "visit_narrative": ("conditions", "insurance", "measurements", "medications", "procedures"),
        "visit_compact": ("measurements", "conditions", "procedures", "medications", "insurance"),
        "discharge_sections": ("conditions", "measurements", "medications", "procedures", "insurance"),
        "discharge_narrative": ("conditions", "procedures", "medications", "measurements", "insurance"),
    }[style]
    for name in order:
        fact(name)
    if narrative:
        n.add_joined(pending[:3])
        if pending[3:]:
            n.add_joined(pending[3:])
    return n


def build(source_dir: Path, outdir: Path) -> dict:
    if outdir.exists() and any(outdir.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {outdir}")
    outdir.mkdir(parents=True, exist_ok=True)
    original = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    original_refs = json.loads((source_dir / "provenance.json").read_text(encoding="utf-8"))
    if original["version"] != "p1-text-dev-v1" or original["patient_count"] != 20:
        raise ValueError("Expected frozen 20-patient P1 text development set")
    notes = []
    provenance = {}
    styles = Counter()
    for i, item in enumerate(original["notes"]):
        note_id = item["note_id"]
        relative = Path(item["path"])
        path = source_dir / relative
        if sha(path) != item["sha256"]:
            raise ValueError(f"Source note hash mismatch: {relative}")
        raw = path.read_text(encoding="utf-8")
        parts = parse(raw, original_refs[note_id]["spans"])
        if item["kind"] == "discharge_summary":
            style = ("discharge_sections", "discharge_narrative")[i % 2]
        else:
            style = ("visit_sections", "visit_narrative", "visit_compact")[i % 3]
        rendered = render(parts, item["kind"], style)
        destination = outdir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(rendered.text.rstrip() + "\n", encoding="utf-8")
        notes.append({**item, "sha256": sha(destination), "style_id": style})
        provenance[note_id] = {"path": relative.as_posix(), "spans": rendered.spans}
        styles[style] += 1
    manifest = {k: v for k, v in original.items() if k != "notes"}
    manifest.update({"version": "p1-text-style-dev-v1", "source": "Re-rendered P1 text development notes; no new clinical facts",
                     "source_note_manifest_sha256": sha(source_dir / "manifest.json"),
                     "style_counts": dict(sorted(styles.items())), "notes": notes})
    (outdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (outdir / "provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"patients": manifest["patient_count"], "notes": manifest["note_count"], "styles": dict(styles)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", type=Path, default=Path("data/p1_text_dev"))
    ap.add_argument("--outdir", type=Path, default=Path("data/p1_text_style_dev"))
    args = ap.parse_args()
    print(json.dumps(build(args.source_dir, args.outdir), ensure_ascii=False, indent=2))
