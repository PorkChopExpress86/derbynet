"""Tests for VersionedStaticFilesStorage and DERBYNET_STATIC_ROOT (#903)."""

import json
import re

import pytest
from django.core.management import call_command

from derbynet.staticfiles import VersionedStaticFilesStorage


def test_collectstatic_writes_manifest_and_versioned_urls(tmp_path):
    static_root = tmp_path / "collected"
    storage = VersionedStaticFilesStorage(location=str(static_root))
    # Write the file into static_root first, as collectstatic does.
    static_root.mkdir(parents=True, exist_ok=True)
    (static_root / "app.js").write_text("console.log('v1');\n")
    collected = list(storage.post_process({"app.js": (None, "app.js")}))
    assert collected == [("staticfiles.json", "staticfiles.json", True)]

    manifest = json.loads((static_root / "staticfiles.json").read_text())
    url1 = storage.url("app.js")
    assert re.fullmatch(r"/static/app\.js\?v=[0-9a-f]{12}", url1)
    assert manifest["paths"]["app.js"] == url1.partition("?v=")[2]

    # Updating the file changes the hash in ?v=...
    (static_root / "app.js").write_text("console.log('v2');\n")
    list(storage.post_process({"app.js": (None, "app.js")}))
    url2 = storage.url("app.js")
    assert re.fullmatch(r"/static/app\.js\?v=[0-9a-f]{12}", url2)
    assert url2 != url1


def test_collectstatic_command_and_url_prefix(tmp_path, settings):
    static_root = tmp_path / "collected"
    settings.STATIC_ROOT = str(static_root)
    settings.FORCE_SCRIPT_NAME = "/derbynet"
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "derbynet.staticfiles.VersionedStaticFilesStorage"},
    }
    call_command("collectstatic", interactive=False, verbosity=0)

    storage = VersionedStaticFilesStorage(
        location=str(static_root), base_url="/derbynet/static/"
    )
    url = storage.url("ui/app.js")
    assert re.fullmatch(r"/derbynet/static/ui/app\.js\?v=[0-9a-f]{12}", url)


def test_missing_manifest_entry_raises(tmp_path):
    static_root = tmp_path / "collected"
    static_root.mkdir()
    (static_root / "staticfiles.json").write_text('{"version": "1.0", "paths": {}}\n')
    storage = VersionedStaticFilesStorage(location=str(static_root))
    with pytest.raises(ValueError, match="Missing staticfiles manifest entry"):
        storage.url("ui/nonexistent.js")
