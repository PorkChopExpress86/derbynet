"""Helpers for the importer tests: legacy fixtures, the command, and dumps."""

import io
import json
import shutil
import sqlite3
from pathlib import Path

from django.core.management import call_command

from core.models import RaceSettings, event_scoped_models
from transfer.legacy import embedded
from transfer.models import LegacyId

FIXTURES = Path(__file__).parent / "fixtures" / "legacy"
SNAPSHOT = FIXTURES / "v10.snapshot"


def legacy_folder(tmp_path, name, *, sql=(), folder=None, photos=True):
    """A legacy event folder holding fixture `name` as `derbynet.sqlite3`.

    `sql` statements run on the copy first. With `photos`, the folder also
    holds the v10 fixture's `racers/` and `cars/` folders, as an event folder
    does. Returns the database's path.
    """
    root = tmp_path / (folder or name)
    root.mkdir(parents=True)
    database = root / "derbynet.sqlite3"
    connection = sqlite3.connect(database)
    connection.executescript((FIXTURES / f"{name}.sql").read_text())
    for statement in sql:
        connection.execute(statement)
    connection.commit()
    connection.close()
    if photos:
        shutil.copytree(FIXTURES / "v10-photos", root, dirs_exist_ok=True)
    return database


def wal_source(tmp_path, name="derbynet.sqlite3"):
    """A v10 folder whose last write, car 101's name, lives only in its -wal."""
    database = legacy_folder(tmp_path, "v10", photos=False)
    writer = sqlite3.connect(database)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "UPDATE RegistrationInfo SET carname = 'From WAL' WHERE carnumber = 101"
    )
    writer.commit()
    # As a crashed PHP server leaves it: the -wal with no checkpoint, no -shm.
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    shutil.copyfile(database, frozen / name)
    shutil.copyfile(f"{database}-wal", frozen / f"{name}-wal")
    writer.close()
    return frozen / name


def crashed_source(tmp_path, name="derbynet.sqlite3"):
    """A v10 folder with an unfinished write, of every car's name, in its
    -journal."""
    database = legacy_folder(tmp_path, "v10", folder="live", photos=False)
    writer = sqlite3.connect(database, isolation_level=None)
    writer.execute("PRAGMA cache_size=1")
    writer.execute("BEGIN")
    # Big enough to spill the one-page cache, so the journal is hot.
    writer.execute("UPDATE RegistrationInfo SET carname = hex(randomblob(500))")
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    for suffix in ("", "-journal"):
        shutil.copyfile(f"{database}{suffix}", crashed / f"{name}{suffix}")
    writer.execute("ROLLBACK")
    writer.close()
    return crashed / name


def source_rows(database, sql):
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(sql)]
    finally:
        connection.close()


def run_import(source, *args, report_dir):
    """Run `import_derbynet`, returning its JSON report and its stdout."""
    Path(report_dir).mkdir(parents=True, exist_ok=True)
    report = Path(report_dir) / "report.json"
    out = io.StringIO()
    call_command(
        "import_derbynet",
        str(source),
        *args,
        "--report",
        str(report),
        "--force-report",
        stdout=out,
    )
    return json.loads(report.read_text()), out.getvalue()


def event_folder(event):
    """The folder that holds the event's photo folders."""
    return Path(RaceSettings.for_event(event).photo_directory).parent


def legacy_ids(event):
    """`{(model label, new id): legacy id}` for the event's imported rows."""
    return {
        (row.model, row.new_id): row.legacy_id
        for row in LegacyId.objects.filter(event=event)
    }


def legacy_dump(event, *, omit=(), tokens=False):
    """Every event-scoped row of `event`, with ids replaced by legacy ids.

    Two imports of the same rows give equal dumps, whatever ids they got.
    `omit` names fields to leave out, as `"<model label>.<field>"`. Paths
    into the event's folder name it `<event>`. A racer's voting token, which
    an import of a file without one makes at random (#206), shows as
    `<token>` unless `tokens` keeps it.
    """
    mapping = legacy_ids(event)
    folder = str(event_folder(event))
    dump = {}
    for model in event_scoped_models():
        model_label = model._meta.label_lower
        if model is LegacyId:
            continue
        rows = []
        for obj in model.objects.filter(event=event):
            row = {"legacy_id": mapping.get((model_label, obj.pk))}
            for field in model._meta.concrete_fields:
                if (
                    field.name in ("id", "event")
                    or f"{model_label}.{field.name}" in omit
                ):
                    continue
                value = getattr(obj, field.attname)
                if field.is_relation and value is not None:
                    target = field.related_model._meta.label_lower
                    value = (target, mapping.get((target, value), f"site:{value}"))
                elif field.name == "last_heat" and value is not None:
                    # A JSON reference: {"round_id", "heat", "results"}.
                    value = {
                        **value,
                        "round_id": mapping[("racing.round", value["round_id"])],
                    }
                elif field.name in ("params", "current_award_key"):
                    # Ids inside text, as the legacy ids (#231), and an id
                    # no row was imported for as `site:<id>`, as a relation
                    # shows it, so a dead id still tells two dumps apart.
                    def back(target, new_id):
                        return mapping.get((target, new_id), f"site:{new_id}")

                    value = (
                        embedded.kiosk_params(obj.page, value, back)
                        if field.name == "params"
                        else embedded.award_key(value, back)
                    ).text
                elif field.name == "voting_token" and not tokens:
                    value = "<token>"
                elif isinstance(value, str) and value.startswith(folder):
                    value = "<event>" + value[len(folder) :]
                row[field.name] = value
            rows.append(row)
        dump[model_label] = sorted(rows, key=repr)
    return dump
