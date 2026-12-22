from ninja import Router, Schema

router = Router(tags=["cutter"])


class CutterProfileOut(Schema):
    """Cutter profile details returned by the API."""

    id: int
    name: str
    duplo_code: str
    active: bool
    notes: str = ""

    class Config:
        from_attributes = True


class CutterProfileIn(Schema):
    """Fields required to create a cutter profile."""

    name: str
    duplo_code: str = ""
    notes: str = ""


@router.get(
    "/profiles", response=list[CutterProfileOut], summary="List active cutter profiles"
)
def list_profiles(request):
    """Return all active cutter profiles."""
    from apps.cutter.models import CutterProfile

    return list(CutterProfile.objects.filter(active=True))


@router.post("/profiles", response=CutterProfileOut, summary="Create a cutter profile")
def create_profile(request, data: CutterProfileIn):
    """Create and persist a new cutter profile."""
    from apps.cutter.models import CutterProfile

    return CutterProfile.objects.create(**data.dict())
