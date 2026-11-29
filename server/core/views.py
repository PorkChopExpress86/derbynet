from pathlib import Path

from django.http import FileResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

# website/favicon.ico, at the root PHP serves website/ from
# (testing/docker/run-suite.sh:122 links /var/www/html as website/) (#554).
FAVICON = Path(__file__).resolve().parents[1] / "ui" / "static" / "ui" / "favicon.ico"


def health(request):
    return render(request, "core/health.html")


@require_safe
def favicon(request):
    """The icon a browser asks for at `/favicon.ico` when a page names none,
    as every page of PHP's and of the port does."""
    return FileResponse(FAVICON.open("rb"))
