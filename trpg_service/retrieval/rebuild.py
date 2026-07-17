import json

from trpg_service.config import Settings
from trpg_service.retrieval.index import MemoryIndexStore
from trpg_service.storage.db import create_sqlite_engine, create_tables


def main() -> None:
    settings = Settings()
    engine = create_sqlite_engine(settings.trpg_db_url)
    create_tables(engine)
    report = MemoryIndexStore(engine, settings.trpg_artifact_root).rebuild()
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
