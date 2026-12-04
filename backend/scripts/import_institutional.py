"""Validate and import authorized institutional JSONL into the shared PostgreSQL instance."""
import argparse
import asyncio
from pathlib import Path

from app.schemas.institutional import Edge, EDBPoint, Record, Report
from app.services import institutional_store as store, research_center_macro as macro


TYPES = {"records": Record, "edges": Edge, "reports": Report, "edb": EDBPoint}


def read_input(path, model):
    with path.open(encoding="utf-8") as source:
        result = [model.model_validate_json(line) for line in source if line.strip()]
    if any(row.source not in store.approved() for row in result):
        raise PermissionError("Input contains a source missing from RESEARCH_CENTER_SOURCES")
    return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--kind", choices=TYPES)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--embed", action="store_true", help="Generate authorized report embeddings")
    args = parser.parse_args()
    if bool(args.kind) != bool(args.file) or args.embed and args.kind != "reports" or not (args.kind or args.migrate):
        parser.error("Use --migrate, or give both --kind and --file. --embed applies only to reports.")
    if args.migrate:
        await asyncio.to_thread(store.migrate)
    if not args.kind:
        print("Institutional schema ready")
        return
    rows = read_input(args.file, TYPES[args.kind])
    if args.kind == "edb":
        sources = sorted({(row.indicator_code, row.source) for row in rows})
        if len(dict(sources)) != len(sources):
            raise ValueError("Each indicator code must reference exactly one source")
        descriptors = [(code, item["title"], item["title"], item["theme"], item["unit"], item["frequency"], source)
                       for code, source in sources if (item := macro.descriptor(code))]
        await asyncio.to_thread(store.insert_edb, rows, descriptors)
    elif args.kind == "reports":
        await store.insert_reports(rows, args.embed)
    else:
        await asyncio.to_thread(store.insert_records if args.kind == "records" else store.insert_edges, rows)
    print(f"Validated {len(rows)} {args.kind}")


if __name__ == "__main__":
    asyncio.run(main())
