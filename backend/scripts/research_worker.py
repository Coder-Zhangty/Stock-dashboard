"""Run or migrate the opt-in research workflow. Use a separate migration role."""
import argparse
import asyncio
import os

from app.services.research_workflow import store, worker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("migrate", "work"))
    command = parser.parse_args()
    if command.action == "migrate":
        dsn = os.environ.get("RESEARCH_WORKFLOW_MIGRATION_DATABASE_URL")
        if not dsn:
            parser.error("Set RESEARCH_WORKFLOW_MIGRATION_DATABASE_URL for the migration role.")
        store.migrate(dsn)
    else:
        asyncio.run(worker.serve())


if __name__ == "__main__":
    main()
