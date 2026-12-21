from io import BytesIO

from pypdf import PdfReader, PdfWriter

from .services import build_address_steprepeat, merge_postcards


def test_offset_artwork():
    w = PdfWriter()
    page = w.add_blank_page(400, 200)
    page.mediabox.lower_left = (20, 10)
    src, out = BytesIO(), BytesIO()
    w.write(src)
    merge_postcards(src, [{"name": "Ada"}], out, fields=["name"])
    assert b"-20.0000 -10.0000 cm" in PdfReader(out).pages[0].get_contents().get_data()


def test_rotated_address():
    out = BytesIO()
    build_address_steprepeat(
        [{"name": "Ada"}], 400, 200, 1, 1, 200, 400, 50, 50, out, fields=["name"]
    )
    data = PdfReader(out).pages[0].get_contents().get_data()
    assert b"0 -1 1 0" in data and b"Ada" in data
