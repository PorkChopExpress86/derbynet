"""`GET /events?topics=race,kiosk`: tells a kiosk page that something it polls
for changed, so it can poll at once (ADR-15, #818). It carries no data of the
race: the page still reads that from its polls, which stay as they are
(ADR-02). `server/README.md`, "The event stream", describes the replies."""

from django.http import HttpResponse, HttpResponseBadRequest, StreamingHttpResponse
from django.views.decorators.http import require_safe

from kiosks.stream import Stream
from kiosks.topics import TOPICS
from ui.responses import active_event

CONTENT_TYPE = "text/event-stream"


@require_safe
def event_stream(request):
    """Open to anyone, as the kiosk polls are (D5)."""
    names = dict.fromkeys(request.GET.get("topics", "").split(","))
    if not names.keys() <= set(TOPICS):
        return HttpResponseBadRequest(
            f"topics must name one or more of: {', '.join(TOPICS)}",
            content_type="text/plain",
        )
    active_event(request)
    if not request.META.get("wsgi.multithread"):
        # A stream would hold this worker, and every other request with it. The
        # browser gives up on a 204, and the page polls on and asks again 5 to
        # 10 s later (kiosk.js `listen()`).
        return HttpResponse(status=204)
    if request.method == "HEAD":
        response = HttpResponse(content_type=CONTENT_TYPE)
    else:
        stream = Stream.open(tuple(names))
        if stream is None:
            return HttpResponse(
                "Too many event streams are open.",
                status=503,
                content_type="text/plain",
            )
        response = StreamingHttpResponse(stream, content_type=CONTENT_TYPE)
    response["Cache-Control"] = "no-store"
    # nginx buffers a reply unless it says not to.
    response["X-Accel-Buffering"] = "no"
    return response
