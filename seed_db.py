"""Seed the configured catalogue and optionally import a legacy calendar backup."""
import argparse
import db

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--import-calendars", metavar="SQLITE_BACKUP")
    args = parser.parse_args()
    if args.import_calendars and not db.MONGO_ENABLED:
        parser.error("--import-calendars requires MONGODB_URI")
    print("Subjects:", db.seed_from_csv())
    if args.import_calendars:
        from integrations.mongo_catalog import import_calendars
        import_calendars(args.import_calendars)
