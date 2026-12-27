"""Static file storage that appends each file's content hash as `?v=...`.

Collected static files in the Docker image are served by nginx from
``/opt/derbynet/static``. Appending ``?v=<12-hex>`` busts browser caches on
updates without renaming files on disk, so older URLs (for example from a page
that stayed open across an update) still answer 200 (#903).
"""

import hashlib
import json
from pathlib import Path

from django.contrib.staticfiles.storage import StaticFilesStorage


class VersionedStaticFilesStorage(StaticFilesStorage):
    """StaticFilesStorage with a collectstatic manifest mapping paths to
    content-hash query strings."""

    manifest_name = "staticfiles.json"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._manifest: dict[str, str] | None = None

    def _manifest_path(self) -> Path:
        return Path(self.location) / self.manifest_name

    def _load_manifest(self) -> dict[str, str]:
        if self._manifest is None:
            data = json.loads(self._manifest_path().read_text(encoding="utf-8"))
            self._manifest = data["paths"]
        return self._manifest

    def url(self, name: str | None) -> str:
        if name is None:
            raise ValueError("Missing staticfiles manifest entry for None")
        key = name.lstrip("/")
        manifest = self._load_manifest()
        if key not in manifest:
            raise ValueError(f"Missing staticfiles manifest entry for {name!r}")
        return f"{super().url(name)}?v={manifest[key]}"

    def post_process(self, paths, dry_run=False, **options):
        if dry_run:
            return
        manifest: dict[str, str] = {}
        for name in sorted(paths):
            if name == self.manifest_name:
                continue
            digest = hashlib.sha256(Path(self.path(name)).read_bytes()).hexdigest()[:12]
            manifest[name] = digest
        self._manifest_path().write_text(
            json.dumps({"version": "1.0", "paths": manifest}, sort_keys=True, indent=2)
            + "\n",
            encoding="utf-8",
        )
        self._manifest = manifest
        yield self.manifest_name, self.manifest_name, True
