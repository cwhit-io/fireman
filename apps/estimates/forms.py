from decimal import Decimal

from django import forms
from django.forms import formset_factory

from apps.cutter.models import CutterProfile
from apps.impose.forms import SizeSelect
from apps.impose.models import ImpositionTemplate, Product, ProductCategory

from .models import PaperStock
from .pricing import (
    BOOKLET_SIZES,
    DEFAULT_13X19_STOCK,
    DEFAULT_BOOKLET_SIZE,
    DEFAULT_COVER_STOCK,
    DEFAULT_SHEET_STOCK,
    _stock_by_key,
    active_stocks,
    parent_13x19_stocks,
    stock_choices,
    stock_size_for_sheet,
    stock_size_label,
)

MAX_LINES = 1  # one part per estimate

SELECT = {"class": "select select-bordered w-full"}
INPUT = {"class": "input input-bordered w-full"}

SPEC_KEYS = (
    "label",
    "finished_size",
    "job_type",
    "quantity",
    "category",
    "template",
    "product",
    "option",
    "stock_key",
    "custom_stock_name",
    "custom_price_per_m",
    "sides",
    "side1",
    "side2",
    "sheets_per_piece",
    "pieces_per_sheet",
    "spoilage_pct",
    "staples_each",
    "booklet_size",
    "inside_pages",
    "inside_stock_key",
    "inside_side1",
    "inside_side2",
    "cover_pages",
    "cover_stock_key",
    "cover_side1",
    "cover_side2",
    "cover_sides",
    "cover_custom_name",
    "cover_custom_price_per_m",
)

INK_CHOICES = (("color", "Color"), ("bw", "Black & white"))


class StockSelect(forms.Select):
    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        key = str(option["value"])
        stock = (getattr(self, "stock_meta", None) or {}).get(key)
        if stock is None and key and key != "custom":
            stock = _stock_by_key(key)
        if stock is not None:
            option["attrs"]["data-kind"] = stock.kind
            option["attrs"]["data-size"] = stock.size
        return option


class EstimateHeaderForm(forms.Form):
    title = forms.CharField(
        max_length=200,
        required=False,
        label="Estimate name",
        widget=forms.TextInput(attrs={**INPUT, "placeholder": "Easter letter, 200"}),
    )

    def clean(self):
        cleaned = super().clean()
        for key in ("title",):
            if isinstance(cleaned.get(key), str):
                cleaned[key] = cleaned[key].strip()
        return cleaned


class PaperStockAdminForm(forms.ModelForm):
    """Admin form for local paper identity + pricing (Fiery attrs are readonly)."""

    class Meta:
        model = PaperStock
        fields = [
            "key",
            "name",
            "kind",
            "active",
            "sheet_size",
            "core",
            "cmp_item",
            "carton",
            "price_per_m",
            "notes",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["key"].label = "Key / slug"
        self.fields[
            "key"
        ].help_text = "Stable key used by saved estimates. Do not change once used."
        self.fields[
            "kind"
        ].help_text = "Sheets need a press sheet size; envelopes leave it blank."
        self.fields["sheet_size"].widget = SizeSelect()
        self.fields["sheet_size"].widget.choices = self.fields["sheet_size"].choices
        self.fields["sheet_size"].label = "Sheet size"
        self.fields[
            "sheet_size"
        ].help_text = (
            "Press sheet geometry in points. Must match a paired cutter profile."
        )
        self.fields["price_per_m"].label = "Price per 1,000"
        self.fields[
            "price_per_m"
        ].help_text = "Local CMP carton price per 1,000. Leave blank when unknown."
        self.fields["carton"].widget.attrs.setdefault("step", "1")
        self.fields["price_per_m"].widget.attrs.setdefault("step", "0.01")
        self.fields["notes"].widget.attrs.setdefault("rows", 2)


DIM_TOLERANCE_PT = Decimal("0.01")


def map_template_to_product_option(template_pk):
    """Map a legacy ImpositionTemplate reference to ``(product_pk, cutter_pk)``.

    Saved estimate lines created before the Option A cutover reference an
    ImpositionTemplate in their ``template`` key. The template's paired cutter
    profile maps to the Product whose final dimensions equal the profile's cut
    dimensions (exact, then 0.01 pt tolerance), and to that profile as the
    derived option. Returns ``(None, cutter_pk)`` when no active Product
    matches (the caller keeps the legacy template path as fallback) and
    ``(None, None)`` when the template or its profile is gone.
    """
    from apps.impose.options import cutter_cut_dims

    template = (
        ImpositionTemplate.objects.select_related("cutter_profile__cut_size")
        .filter(pk=template_pk)
        .first()
    )
    if template is None or template.cutter_profile_id is None:
        return (None, None)
    profile = template.cutter_profile
    dims = cutter_cut_dims(profile)
    product = None
    if dims is not None:
        product = Product.objects.filter(
            is_active=True, final_width=dims[0], final_height=dims[1]
        ).first()
        if product is None:
            for candidate in Product.objects.filter(is_active=True):
                if (
                    abs(candidate.final_width - dims[0]) <= DIM_TOLERANCE_PT
                    and abs(candidate.final_height - dims[1]) <= DIM_TOLERANCE_PT
                ):
                    product = candidate
                    break
    return (product.pk if product is not None else None, profile.pk)


class EstimateLineForm(forms.Form):
    job_type = forms.ChoiceField(
        required=False,
        choices=(
            ("sheet", "Sheet, flyer, or card"),
            ("cut_9_5x13", "9.5×13 (2-up on 13×19)"),
            ("booklet", "6×9 booklet"),
            ("envelope", "Envelope"),
        ),
        initial="sheet",
        label="Kind",
    )
    # Type is a product category (like the upload form), or booklet/envelope.
    category = forms.ChoiceField(
        required=False,
        label="Type",
        widget=forms.Select(attrs={**SELECT, "x-model": "category"}),
    )
    # Size is a Product (one per final cut size); the layout option is one of
    # its derived cutter profiles. Together they set the copies per sheet.
    # Custom type only: how many finished pieces fit on one sheet, typed by hand.
    pieces_per_sheet = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=100,
        initial=1,
        label="Pieces per sheet",
        widget=forms.NumberInput(attrs={**INPUT, "min": 1, "max": 100}),
    )
    # Legacy Size select (ImpositionTemplate). Kept so saved lines created
    # before the Product cutover still resolve; new lines use product+option.
    template = forms.ChoiceField(
        required=False,
        label="Size",
        widget=forms.Select(attrs={**SELECT, "x-model": "size", "x-ref": "size"}),
    )
    product = forms.ChoiceField(
        required=False,
        label="Size",
        widget=forms.Select(attrs={**SELECT, "x-model": "product", "x-ref": "product"}),
    )
    option = forms.ChoiceField(
        required=False,
        label="Layout",
        widget=forms.Select(attrs={**SELECT, "x-model": "option", "x-ref": "option"}),
    )
    quantity = forms.IntegerField(
        min_value=1,
        max_value=1_000_000,
        initial=1,
        label="Quantity",
        widget=forms.NumberInput(attrs={**INPUT, "min": 1}),
    )
    stock_key = forms.ChoiceField(
        choices=(),
        required=False,
        initial=DEFAULT_SHEET_STOCK,
        label="Stock",
        widget=StockSelect(attrs={**SELECT, "x-model": "stock", "x-ref": "stock"}),
    )
    cut_stock_key = forms.ChoiceField(
        choices=(),
        required=False,
        initial=DEFAULT_13X19_STOCK,
        label="13×19 stock",
        widget=StockSelect(
            attrs={**SELECT, "x-model": "cutStock", "x-ref": "cutStock"}
        ),
    )
    custom_stock_name = forms.CharField(
        max_length=200,
        required=False,
        label="Unlisted stock name",
        widget=forms.TextInput(attrs=INPUT),
    )
    custom_price_per_m = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=8,
        decimal_places=2,
        label="Carton price per 1,000",
        widget=forms.NumberInput(
            attrs={**INPUT, "min": 0, "step": "0.01", "placeholder": "17.98"}
        ),
    )
    sides = forms.TypedChoiceField(
        choices=((1, "1 side"), (2, "2 sides")),
        coerce=int,
        initial=1,
        label="Printed sides",
        widget=forms.Select(attrs={**SELECT, "x-model": "sides"}),
    )
    side1 = forms.ChoiceField(
        choices=INK_CHOICES,
        initial="color",
        label="Side 1",
        widget=forms.Select(attrs=SELECT),
    )
    side2 = forms.ChoiceField(
        choices=INK_CHOICES,
        initial="color",
        label="Side 2",
        widget=forms.Select(attrs=SELECT),
    )
    spoilage_pct = forms.DecimalField(
        required=False,
        min_value=0,
        max_value=50,
        max_digits=4,
        decimal_places=2,
        initial=2,
        label="Spoilage %",
        widget=forms.NumberInput(
            attrs={**INPUT, "min": 0, "max": 50, "step": "0.1", "placeholder": "0"}
        ),
    )
    staples_each = forms.IntegerField(
        required=False,
        min_value=0,
        max_value=20,
        initial=0,
        label="Staples per piece",
        widget=forms.NumberInput(
            attrs={**INPUT, "min": 0, "max": 20, "x-ref": "staples"}
        ),
    )
    booklet_size = forms.ChoiceField(
        required=False,
        choices=(
            ("6x9", "6×9"),
            ("8x10", "8×10"),
            ("8.5x11", "8.5×11"),
            ("5x8", "5×8"),
        ),
        initial="6x9",
        label="Size",
        widget=forms.Select(
            attrs={**SELECT, "x-model": "bookletSize", "x-ref": "bookletSize"}
        ),
    )
    inside_pages = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=400,
        initial=8,
        label="Inside pages",
        widget=forms.NumberInput(attrs={**INPUT, "min": 1}),
    )
    inside_stock_key = forms.ChoiceField(
        choices=(),
        required=False,
        initial=DEFAULT_13X19_STOCK,
        label="Inside stock",
        widget=StockSelect(
            attrs={**SELECT, "x-model": "insideStock", "x-ref": "insideStock"}
        ),
    )
    inside_side1 = forms.ChoiceField(
        choices=INK_CHOICES,
        initial="color",
        label="Inside, one side",
        widget=forms.Select(attrs=SELECT),
    )
    inside_side2 = forms.ChoiceField(
        choices=INK_CHOICES,
        initial="color",
        label="Inside, other side",
        widget=forms.Select(attrs=SELECT),
    )
    cover_pages = forms.IntegerField(
        required=False,
        min_value=0,
        max_value=64,
        initial=4,
        label="Cover pages",
        widget=forms.NumberInput(
            attrs={**INPUT, "min": 0, "x-model.number": "coverPages"}
        ),
    )
    cover_stock_key = forms.ChoiceField(
        choices=(),
        required=False,
        initial=DEFAULT_COVER_STOCK,
        label="Cover stock",
        widget=StockSelect(
            attrs={**SELECT, "x-model": "coverStock", "x-ref": "coverStock"}
        ),
    )
    cover_side1 = forms.ChoiceField(
        choices=INK_CHOICES,
        initial="color",
        label="Cover, one side",
        widget=forms.Select(attrs=SELECT),
    )
    cover_side2 = forms.ChoiceField(
        choices=INK_CHOICES,
        initial="color",
        label="Cover, other side",
        widget=forms.Select(attrs=SELECT),
    )
    cover_sides = forms.TypedChoiceField(
        choices=((1, "1 side"), (2, "2 sides")),
        coerce=int,
        initial=2,
        required=False,
        label="Cover printed sides",
        widget=forms.Select(attrs=SELECT),
    )
    cover_custom_name = forms.CharField(
        max_length=200,
        required=False,
        label="Unlisted cover name",
        widget=forms.TextInput(attrs=INPUT),
    )
    cover_custom_price_per_m = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=8,
        decimal_places=2,
        label="Cover carton price per 1,000",
        widget=forms.NumberInput(
            attrs={**INPUT, "min": 0, "step": "0.01", "placeholder": "169.12"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        categories = ProductCategory.objects.order_by("name")
        self.fields["category"].choices = (
            [("", "Choose a type…")]
            + [(str(c.pk), c.name) for c in categories]
            + [
                ("booklet", "Booklet"),
                ("envelope", "Envelope"),
                ("cut_9_5x13", "9.5×13 cut (2-up on 13×19)"),
                ("custom", "Custom"),
            ]
        )
        self.fields["template"].choices = [("", "Choose a size…")] + [
            (str(t.pk), t.name) for t in ImpositionTemplate.objects.order_by("name")
        ]
        self.fields["product"].choices = [("", "Choose a size…")] + [
            (str(p.pk), p.name)
            for p in Product.objects.filter(is_active=True).order_by("name")
        ]
        self.fields["option"].choices = [("", "Choose a layout…")] + [
            (str(c.pk), c.name)
            for c in CutterProfile.objects.filter(active=True).order_by("name")
        ]
        active = active_stocks()
        self._stocks_by_key = {stock.key: stock for stock in active}
        self.fields["stock_key"].choices = stock_choices(active)
        parents = stock_choices(parent_13x19_stocks())
        self.fields["cut_stock_key"].choices = parents
        sheets = stock_choices([stock for stock in active if stock.kind == "sheet"])
        self.fields["inside_stock_key"].choices = sheets
        self.fields["cover_stock_key"].choices = sheets
        for field_name in (
            "stock_key",
            "cut_stock_key",
            "inside_stock_key",
            "cover_stock_key",
        ):
            widget = self.fields[field_name].widget
            if isinstance(widget, StockSelect):
                widget.stock_meta = self._stocks_by_key

    def clean_spoilage_pct(self):
        # Every part gets the standard 2% spoilage; the field is not shown.
        return Decimal("2")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("DELETE"):
            return cleaned
        category = cleaned.get("category") or ""
        if category in ("booklet", "envelope", "cut_9_5x13"):
            cleaned["job_type"] = category
        elif category:
            cleaned["job_type"] = "sheet"
        elif not cleaned.get("job_type"):
            cleaned["job_type"] = "sheet"
        job = cleaned.get("job_type")
        # Copies per sheet come from the product's layout option, from the
        # legacy template (saved lines), or from the typed count for Custom.
        is_custom = category == "custom"
        typed_pieces = cleaned.get("pieces_per_sheet") or 1
        cleaned["sheets_per_piece"] = 1
        cleaned["pieces_per_sheet"] = 1
        if is_custom:
            cleaned["template"] = ""
            cleaned["product"] = ""
            cleaned["option"] = ""
            cleaned["pieces_per_sheet"] = typed_pieces
        elif job == "sheet" and cleaned.get("product"):
            # Option A path: Product + derived layout option.
            cleaned["template"] = ""
            profile = self._resolve_product_option(
                cleaned.get("product"), cleaned.get("option")
            )
            if profile is not None:
                cleaned["option"] = str(profile.pk)
                self._apply_option_geometry(profile, cleaned)
        elif job == "sheet" and cleaned.get("template"):
            # Legacy fallback: saved lines that still reference a template.
            template = ImpositionTemplate.objects.filter(pk=cleaned["template"]).first()
            if template:
                from apps.impose.jobspec import resolve_geometry

                geometry, _warnings = resolve_geometry(
                    template, validate_fit=False, warn=False
                )
                cleaned["pieces_per_sheet"] = max(
                    1, int(geometry.columns) * int(geometry.rows)
                )
                self._validate_stock_fit(
                    geometry.sheet_width, geometry.sheet_height, cleaned
                )
        elif job == "sheet":
            self.add_error("product", "Pick a size. Copies per sheet come from it.")
        # Staples are set by the kind: a booklet is saddle-stitched with two.
        cleaned["staples_each"] = 2 if job == "booklet" else 0
        if job == "cut_9_5x13":
            cleaned["stock_key"] = cleaned.get("cut_stock_key") or ""
            cleaned["pieces_per_sheet"] = 2
            self._require_parent(cleaned.get("stock_key"), "cut_stock_key")
        elif job == "envelope":
            cleaned["pieces_per_sheet"] = 1
            cleaned["sheets_per_piece"] = 1
            self._require_kind(
                cleaned.get("stock_key"),
                "envelope",
                "stock_key",
                "Pick an envelope. Sheet stocks are for the sheet kind.",
            )
        elif job == "sheet":
            self._require_kind(
                cleaned.get("stock_key"),
                "sheet",
                "stock_key",
                "Pick a sheet stock. Envelopes have their own kind.",
            )
        elif job == "booklet":
            if not cleaned.get("inside_pages"):
                self.add_error("inside_pages", "Enter the inside page count.")
            size = BOOKLET_SIZES.get(
                cleaned.get("booklet_size") or DEFAULT_BOOKLET_SIZE
            )
            if size is None:
                self.add_error("booklet_size", "Pick a size.")
                return cleaned
            cleaned["booklet_size"] = (
                cleaned.get("booklet_size") or DEFAULT_BOOKLET_SIZE
            )
            self._require_sheet_size(
                cleaned.get("inside_stock_key"), "inside_stock_key", size
            )
            cover_pages = cleaned.get("cover_pages") or 0
            if cover_pages:
                self._require_sheet_size(
                    cleaned.get("cover_stock_key"), "cover_stock_key", size
                )
        return cleaned

    def _resolve_product_option(self, product_pk, option_pk):
        """Resolve the posted Product + layout option to a CutterProfile.

        The option must be one of the product's derived option groups (active
        cutter profile whose cut dimensions equal the product's final size and
        whose sheet has a matching active stock). When the product has exactly
        one group and no option was posted, that group is used.
        """
        from apps.impose.options import derive_option_groups

        product = Product.objects.filter(pk=product_pk, is_active=True).first()
        if product is None:
            self.add_error("product", "Pick a size from the list.")
            return None
        groups = derive_option_groups(product)
        if not groups:
            self.add_error(
                "product",
                "This size has no press layout with a matching stock. "
                "Choose Custom and type the pieces per sheet.",
            )
            return None
        if option_pk:
            try:
                option_id = int(option_pk)
            except (TypeError, ValueError):
                option_id = None
            for group in groups:
                if group.cutter_profile.pk == option_id:
                    return group.cutter_profile
            self.add_error("option", "That layout is not available for this size.")
            return None
        if len(groups) == 1:
            return groups[0].cutter_profile
        self.add_error("option", "Pick a layout. Copies per sheet come from it.")
        return None

    def _apply_option_geometry(self, profile, cleaned) -> None:
        """Set copies per sheet from a derived option's cutter profile."""
        from apps.impose.jobspec import resolve_profile_geometry

        geometry, _warnings = resolve_profile_geometry(
            profile, validate_fit=False, warn=False
        )
        cleaned["pieces_per_sheet"] = max(1, int(geometry.columns) * int(geometry.rows))
        self._validate_stock_fit(geometry.sheet_width, geometry.sheet_height, cleaned)

    def _validate_stock_fit(self, sheet_width, sheet_height, cleaned) -> None:
        """The chosen stock must match the press sheet the layout prints on."""
        fit = stock_size_for_sheet(sheet_width, sheet_height)
        stock = self._stocks_by_key.get(cleaned.get("stock_key") or "")
        if fit and stock is not None and stock.size != fit:
            self.add_error(
                "stock_key",
                f"This size prints on {fit.replace('x', '×')} stock. "
                "Pick a stock in that size.",
            )

    def _require_kind(self, key: str, kind: str, field: str, message: str) -> None:
        if not key or key == "custom":
            return
        stock = self._stocks_by_key.get(key)
        if stock is not None and stock.kind != kind:
            self.add_error(field, message)

    def _require_sheet_size(self, key: str, field: str, size) -> None:
        if not key:
            self.add_error(field, f"Pick a {stock_size_label(size.stock_size)} stock.")
            return
        if key == "custom":
            return
        stock = self._stocks_by_key.get(key)
        if stock is None or stock.size != size.stock_size or stock.kind != "sheet":
            self.add_error(
                field,
                f"{size.label} booklets print on {stock_size_label(size.stock_size)} "
                "stock. Pick one in that size.",
            )

    def _require_parent(self, key: str, field: str) -> None:
        if not key:
            self.add_error(field, "Pick a 13×19 stock.")
            return
        if key == "custom":
            return
        stock = self._stocks_by_key.get(key)
        if stock is None or stock.size != "13x19":
            self.add_error(field, "Pick a 13×19 stock. 9.5×13 is cut from that sheet.")


def spec_from_cleaned(cleaned: dict) -> dict:
    spec = {}
    for key in SPEC_KEYS:
        value = cleaned.get(key)
        if isinstance(value, Decimal):
            spec[key] = format(value, "f")
        elif value is None:
            spec[key] = ""
        else:
            spec[key] = value
    return spec


def initial_from_spec(spec: dict) -> dict:
    data = dict(spec)
    if not data.get("category") and data.get("job_type") in (
        "booklet",
        "envelope",
        "cut_9_5x13",
    ):
        data["category"] = data["job_type"]
    if data.get("job_type") == "cut_9_5x13":
        data["cut_stock_key"] = data.get("stock_key") or DEFAULT_13X19_STOCK
    # Saved lines from before the Product cutover reference a template; map it
    # through the derived options so the new Size/Layout selects show it. When
    # the mapped pairing is no longer a valid derived option (inactive profile,
    # missing stock), the legacy template select stays as the fallback.
    if not data.get("product") and data.get("template"):
        product_pk, cutter_pk = map_template_to_product_option(data["template"])
        if product_pk is not None and cutter_pk is not None:
            from apps.impose.options import derive_option_groups

            product = Product.objects.filter(pk=product_pk, is_active=True).first()
            groups = derive_option_groups(product) if product is not None else []
            if any(group.cutter_profile.pk == cutter_pk for group in groups):
                data["product"] = str(product_pk)
                data["option"] = str(cutter_pk)
    return data


LineFormSet = formset_factory(
    EstimateLineForm,
    extra=0,
    min_num=1,
    validate_min=False,
    max_num=MAX_LINES,
    validate_max=True,
    can_delete=False,
)
