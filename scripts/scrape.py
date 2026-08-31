import asyncio
import logging
import sys
from pathlib import Path

# Supports both `python -m scripts.scrape` and the convenient direct invocation
# `python scripts/scrape.py` from a source checkout or container shell.
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.database import ListingRepository
from app.scraper import Source, scrape_source


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    repository = ListingRepository(settings.database_path)
    repository.initialise()
    sources = [
        Source("dar_global", str(settings.darglobal_start_url)),
        Source("wasalt", str(settings.wasalt_start_url), "https://cdn.wasalt.sa/sitemap/product_sitemap_en_sa.xml.gz"),
    ]
    results = await asyncio.gather(*(scrape_source(source, repository, settings.scrape_user_agent) for source in sources), return_exceptions=True)
    for source, result in zip(sources, results):
        if isinstance(result, Exception):
            logging.error("%s failed: %s", source.name, result)
        else:
            logging.info("%s: %s records saved", source.name, result)


if __name__ == "__main__":
    asyncio.run(main())
