"""Verify JSON exports of the research audit chain against an independently saved head."""
import argparse
import hashlib
import json
from pathlib import Path

METHOD = "canonical-json-sha256-v1"


def verify(pages, anchor=None):
    sequence, digest = 0, None
    anchored = anchor is None
    for page in pages:
        if page.get("method") != METHOD:
            raise ValueError("unrecognized audit format")
        for row in page["entries"]:
            body = row["payload"]
            sequence += 1
            if (row["sequence"], body["sequence"], body.get("previous")) != (sequence, sequence, digest):
                raise ValueError(f"missing or mismatched audit link at sequence {sequence}")
            data = json.dumps(body, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            digest = hashlib.sha256(data).hexdigest()
            if row["sha256"] != digest:
                raise ValueError(f"invalid audit digest at sequence {sequence}")
            if anchor and sequence == anchor["sequence"]:
                if digest != anchor["sha256"]:
                    raise ValueError("saved audit head does not match the chain")
                anchored = True
    if not anchored:
        raise ValueError("saved audit head is outside the supplied pages")
    return {"sequence": sequence, "sha256": digest, "verified_against_saved_head": anchor is not None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pages", type=Path, nargs="+", help="JSON pages, starting at sequence 1 in ascending order")
    parser.add_argument("--anchor", type=Path, help="An earlier, independently saved audit digest export")
    args = parser.parse_args()
    try:
        pages = [json.loads(path.read_text(encoding="utf-8-sig")) for path in args.pages]
        anchor = json.loads(args.anchor.read_text(encoding="utf-8-sig"))["owner_audit_head"] if args.anchor else None
        if args.anchor and anchor is None:
            raise ValueError("the supplied anchor has no previous audit head")
        print(json.dumps(verify(pages, anchor), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
