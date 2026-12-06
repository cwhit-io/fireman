from django.template.loader import render_to_string


def test_logo_is_the_still_png_only():
    html = render_to_string("partials/_brand_logo.html")

    assert "ember-logo.png" in html
    assert "webp" not in html
    assert "<source" not in html
    assert "<picture" not in html


def test_logo_keeps_the_class_passed_in():
    html = render_to_string("partials/_brand_logo.html", {"logo_class": "ember-logo"})

    assert 'class="ember-logo"' in html
