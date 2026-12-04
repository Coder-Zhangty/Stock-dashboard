"""Classify approved bilingual text batches using local financial classifier models."""
import argparse
from itertools import islice
import json
from pathlib import Path
import re

from app.schemas.institutional import Record
from app.services.institutional_store import approved


LABELS = {"positive": "positive", "negative": "negative", "neutral": "neutral",
          "正向": "positive", "负向": "negative", "中性": "neutral"}
TAGS = {
    "earnings": re.compile(r"\bearnings\b|\bguidance\b|财报|业绩", re.I),
    "stake_reduction": re.compile(r"\bstake sale\b|\binsider sale\b|减持", re.I),
    "policy": re.compile(r"\bpolicy\b|\bpolicy rate\b|政策|降息", re.I),
}


def score(classification, aliases):
    points = {aliases.get(item["label"].strip().lower()): item["score"] for item in classification}
    if points.keys() != {"positive", "neutral", "negative"}:
        raise ValueError("Classifier must expose three mapped probability labels")
    return {f"prob_{key}": value for key, value in points.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--en-model", default="ProsusAI/finbert")
    parser.add_argument("--zh-model", help="Approved local three-class Chinese finance model directory")
    parser.add_argument("--zh-labels", default="{}", help="JSON mapping from model label to positive/neutral/negative")
    args = parser.parse_args()
    from transformers import pipeline

    aliases = dict(LABELS, **{key.lower(): value for key, value in json.loads(args.zh_labels).items()})
    models = {}
    sources = set(approved())
    with args.input.open(encoding="utf-8") as file:
        while batch := list(islice((json.loads(line) for line in file if line.strip()), 24)):
            if any(row.get("lang") not in {"en", "zh"} for row in batch):
                raise ValueError("Input lang must be en or zh")
            for language, model in (("en", args.en_model), ("zh", args.zh_model)):
                rows = [row for row in batch if row["lang"] == language]
                if not rows:
                    continue
                if not model or any(row["source"] not in sources or not 1 <= len(row["text"]) <= 3000 for row in rows):
                    raise ValueError("Unapproved source, unsupported text length, or missing bilingual model")
                if language not in models:
                    models[language] = pipeline("text-classification", model=model, trust_remote_code=False,
                                                truncation=True, max_length=512, device=-1)
                predictions = models[language]([row["text"] for row in rows], top_k=None, batch_size=12)
                for row, output in zip(rows, predictions, strict=True):
                    numbers = score(output, aliases if language == "zh" else LABELS)
                    numbers["weight"] = row.get("weight", 1)
                    tag = next((name for name, pattern in TAGS.items() if pattern.search(row["text"])), "other")
                    evidence = {key: row[key] for key in ("source", "scope", "url", "available_at", "record_id")}
                    labels = {"language": language, "tag": tag, "model": model[-120:]}
                    if row.get("canonical_id"):
                        labels["canonical_id"] = row["canonical_id"]
                    record = Record(**evidence, name=row.get("title", tag), dataset="social", numbers=numbers, labels=labels)
                    print(record.model_dump_json())


if __name__ == "__main__":
    main()
