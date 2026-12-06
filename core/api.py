from ninja import Router, Schema
from ninja.errors import HttpError

from .forms import ShortLinkForm
from .models import ShortLink
from .zipline import ZiplineError, configured, create_short_link, public_short_url

router = Router(tags=["links"])


class ShortLinkIn(Schema):
    destination: str
    vanity: str = ""
    note: str = ""


class ShortLinkOut(Schema):
    id: int
    short_url: str
    destination: str
    vanity: str
    note: str
    views: int


@router.post(
    "/",
    response={201: ShortLinkOut, 400: dict, 503: dict},
    summary="Create a Zipline short link; it appears in the Links list",
)
def create_link_api(request, payload: ShortLinkIn):
    if not configured():
        raise HttpError(503, "Zipline is not configured.")
    form = ShortLinkForm(payload.model_dump())
    if not form.is_valid():
        messages = [str(err) for errs in form.errors.values() for err in errs]
        raise HttpError(400, " ".join(messages) or "Check the link fields.")
    try:
        created = create_short_link(
            form.cleaned_data["destination"], form.cleaned_data["vanity"]
        )
    except ZiplineError as exc:
        raise HttpError(502, str(exc)) from exc
    link = ShortLink.objects.create(
        zipline_id=created["id"],
        code=created.get("code") or "",
        vanity=created.get("vanity") or "",
        destination=form.cleaned_data["destination"],
        short_url=public_short_url(created["url"]),
        note=form.cleaned_data["note"],
        views=int(created.get("views") or 0),
        created_by=None,
    )
    return 201, ShortLinkOut(
        id=link.pk,
        short_url=link.short_url,
        destination=link.destination,
        vanity=link.vanity,
        note=link.note,
        views=link.views,
    )
