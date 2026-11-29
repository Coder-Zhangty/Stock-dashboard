"""Run from backend/: python -m scripts.import_knowledge --seed [--embed]."""
import argparse
import asyncio
from pathlib import Path

from app.schemas.knowledge import KnowledgeCard
from app.services.knowledge_catalog import seed_cards
from app.services.knowledge_store import import_cards, migrate


async def run(args):
    await migrate()
    if args.seed:
        cards = list(seed_cards())
    elif args.jsonl:
        with args.jsonl.open(encoding="utf-8-sig") as file:
            cards = [KnowledgeCard.model_validate_json(line) for line in file if line.strip()]
    else:
        print("Knowledge database migrated.")
        return
    count = await import_cards(cards, embed=args.embed, min_coverage=args.seed)
    indicators = sum(card.card_type == "INDICATOR" for card in cards)
    print(f"Validated and upserted {count} cards: {indicators} indicator, {count - indicators} pattern.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--seed", action="store_true")
    source.add_argument("--jsonl", type=Path)
    parser.add_argument("--embed", action="store_true", help="Use the configured 1536-dimensional embedding model.")
    asyncio.run(run(parser.parse_args()))
