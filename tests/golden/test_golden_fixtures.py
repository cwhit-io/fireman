import copy
import json

import pytest

from scripts import golden_fixtures


def test_golden_harness_generate_capture_and_compare(tmp_path):
    samples_dir = tmp_path / "samples"
    spec_path = golden_fixtures.generate_samples(samples_dir)
    assert spec_path.is_file()

    manifest = golden_fixtures.capture_fixtures(spec_path, include_render=False)
    fixtures = manifest["fixtures"]
    assert set(fixtures) == {
        "business_card_exact_trim",
        "business_card_clean_bleed",
        "postcard_canva_crop_margin",
        "flyer_rotated_landscape",
    }

    assert "R1" in fixtures["business_card_exact_trim"]["preflight"]["rules_triggered"]
    assert "R2" in fixtures["business_card_clean_bleed"]["preflight"]["rules_triggered"]
    assert (
        "R3" in fixtures["postcard_canva_crop_margin"]["preflight"]["rules_triggered"]
    )
    assert (
        "R5_ROTATED"
        in fixtures["flyer_rotated_landscape"]["preflight"]["rules_triggered"]
    )

    # Comparing a manifest against itself reports zero diffs
    assert golden_fixtures.compare_manifests(manifest, manifest) == []

    # Mutating a preflight rule must be caught as a regression
    mutated = copy.deepcopy(manifest)
    mutated["fixtures"]["business_card_clean_bleed"]["preflight"]["rules_triggered"] = [
        "R1"
    ]
    diffs = golden_fixtures.compare_manifests(manifest, mutated)
    assert len(diffs) == 1
    assert "business_card_clean_bleed.preflight" in diffs[0]


def test_golden_harness_cli_roundtrip(tmp_path, capsys):
    out_dir = tmp_path / "cli"
    baseline = tmp_path / "baseline.json"

    assert golden_fixtures.main(["generate-samples", "--out-dir", str(out_dir)]) == 0
    gen_out = json.loads(capsys.readouterr().out)
    assert gen_out["ok"] is True

    spec_path = out_dir / "spec.json"
    assert (
        golden_fixtures.main(
            [
                "capture",
                "--spec",
                str(spec_path),
                "--output",
                str(baseline),
                "--skip-render",
            ]
        )
        == 0
    )
    cap_out = json.loads(capsys.readouterr().out)
    assert cap_out["ok"] is True
    assert baseline.is_file()

    assert (
        golden_fixtures.main(
            [
                "compare",
                "--spec",
                str(spec_path),
                "--baseline",
                str(baseline),
                "--skip-render",
            ]
        )
        == 0
    )
    cmp_out = json.loads(capsys.readouterr().out)
    assert cmp_out["ok"] is True


def test_golden_harness_handles_missing_pdftoppm(tmp_path, monkeypatch):
    samples_dir = tmp_path / "samples"
    spec_path = golden_fixtures.generate_samples(samples_dir)
    monkeypatch.setattr(golden_fixtures.shutil, "which", lambda _name: None)

    manifest = golden_fixtures.capture_fixtures(spec_path, include_render=True)
    render_info = manifest["fixtures"]["business_card_clean_bleed"]["render"]
    assert render_info["available"] is False
    assert render_info["pages"] == []


@pytest.mark.parametrize("bad_field", ["metadata", "preflight"])
def test_compare_detects_missing_fixture(tmp_path, bad_field):
    samples_dir = tmp_path / "samples"
    spec_path = golden_fixtures.generate_samples(samples_dir)
    manifest = golden_fixtures.capture_fixtures(spec_path, include_render=False)

    shrunk = copy.deepcopy(manifest)
    del shrunk["fixtures"]["business_card_exact_trim"]
    diffs = golden_fixtures.compare_manifests(manifest, shrunk)
    assert any("missing in current capture" in d for d in diffs)
