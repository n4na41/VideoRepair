"""Behavioral tests for moving repair tracks, text masks and clear-target safety.

Expected schedules, glyphs and protected scene pixels come from a separately
constructed fixture. These tests do not duplicate the production mask/guard.
"""

from __future__ import annotations

import copy
import base64
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import repair_engine as engine  # noqa: E402
from timed_regions import normalize_tracks, regions_at_time  # noqa: E402
from tools.verify_dynamic_repair import (  # noqa: E402
    FPS, FRAME_COUNT, HEIGHT, WIDTH, PERSON_REGION, SUBTITLE_REGION,
    decoded_frames, dynamic_tracks, expected_active_regions, fixture_config,
    mosaic_guard_frames, moving_region, rectangle_mask, synthetic_frames, track,
    write_lossless,
)


@pytest.fixture(scope="module")
def frames():
    return synthetic_frames()


@pytest.fixture(scope="module")
def media(tmp_path_factory, frames):
    directory = tmp_path_factory.mktemp("dynamic-repair-source")
    target = directory / "target.mkv"
    reference = directory / "reference.mkv"
    write_lossless(target, frames["target"])
    write_lossless(reference, frames["reference"])
    return {"target": target, "reference": reference}


def record_stats(record_property, stats):
    record_property("frame_reports", json.dumps(stats, ensure_ascii=True))


def normalized_config(tracks, *, regions=None, **overrides):
    return fixture_config(regions=regions or [], tracks=normalize_tracks(tracks, WIDTH, HEIGHT, 2.0), **overrides)


def test_linear_track_interpolates_position_and_size_without_mutating_input():
    tracks = [track("linear", "replace", {}, start=0.25, end=1.75, keyframes=[
        {"time": 0.5, "x": 10, "y": 10, "width": 20, "height": 16},
        {"time": 1.5, "x": 50, "y": 30, "width": 40, "height": 24},
    ])]
    before = copy.deepcopy(tracks)
    settings = normalized_config(tracks)

    replacements, protection = regions_at_time(settings, 1.0, WIDTH, HEIGHT)

    assert replacements == [{"x": 30, "y": 20, "width": 30, "height": 20}]
    assert protection == []
    assert tracks == before


@pytest.mark.parametrize("time,expected_x", [
    (0.25, 10), (0.5, 10), (0.999, 10), (1.0, 50), (1.5, 50), (1.749, 50),
])
def test_hold_track_keeps_previous_keyframe_only_inside_active_interval(time, expected_x):
    tracks = [track("hold", "replace", {}, start=0.25, end=1.75, interpolation="hold", keyframes=[
        {"time": 0.5, "x": 10, "y": 10, "width": 20, "height": 16},
        {"time": 1.0, "x": 50, "y": 10, "width": 20, "height": 16},
    ])]

    replacements, protection = regions_at_time(normalized_config(tracks), time, WIDTH, HEIGHT)

    assert replacements == [{"x": expected_x, "y": 10, "width": 20, "height": 16}]
    assert protection == []


@pytest.mark.parametrize("time", [0.0, 0.24999, 1.75, 1.99])
def test_keyframes_never_extend_track_outside_start_inclusive_end_exclusive(time):
    tracks = [track("short", "replace", {"x": 20, "y": 10, "width": 30, "height": 20}, start=0.25, end=1.75)]

    replacements, protection = regions_at_time(normalized_config(tracks), time, WIDTH, HEIGHT)

    assert replacements == []
    assert protection == []


def test_linear_track_holds_first_and_last_keyframes_inside_activation():
    tracks = [track("held-ends", "replace", {}, start=0.25, end=1.75, keyframes=[
        {"time": 0.5, "x": 10, "y": 10, "width": 20, "height": 16},
        {"time": 1.5, "x": 50, "y": 30, "width": 40, "height": 24},
    ])]
    settings = normalized_config(tracks)

    assert regions_at_time(settings, 0.25, WIDTH, HEIGHT)[0] == [{"x": 10, "y": 10, "width": 20, "height": 16}]
    assert regions_at_time(settings, 1.74, WIDTH, HEIGHT)[0] == [{"x": 50, "y": 30, "width": 40, "height": 24}]


@pytest.mark.parametrize("change", [
    {"mode": "erase"}, {"interpolation": "cubic"}, {"start_time": -0.1},
    {"start_time": 1.0, "end_time": 0.5},
    {"keyframes": []},
    {"keyframes": [{"time": 0, "x": -1, "y": 2, "width": 20, "height": 16}]},
    {"keyframes": [{"time": 0, "x": 245, "y": 2, "width": 20, "height": 16}]},
    {"keyframes": [{"time": float("nan"), "x": 1, "y": 2, "width": 20, "height": 16}]},
])
def test_invalid_tracks_fail_before_media_processing(change):
    raw = track("invalid", "replace", {"x": 10, "y": 10, "width": 20, "height": 16})
    raw.update(change)

    with pytest.raises(ValueError):
        normalize_tracks([raw], WIDTH, HEIGHT, 2.0)


def test_protection_wins_over_static_and_moving_replacement_union(record_property):
    rng = np.random.default_rng(101)
    target = rng.integers(0, 256, (HEIGHT, WIDTH, 3), dtype=np.uint8)
    reference = 255 - target
    static = {"x": 8, "y": 10, "width": 40, "height": 30}
    moving = {"x": 30, "y": 10, "width": 40, "height": 30}
    protection = {"x": 25, "y": 20, "width": 30, "height": 10}
    settings = normalized_config([
        track("moving", "replace", moving), track("protect", "protect", protection),
    ], regions=[static])
    selected = rectangle_mask(target.shape, [static, moving])
    protected = rectangle_mask(target.shape, [protection]) & selected
    expected = target.copy()
    expected[selected & ~protected] = reference[selected & ~protected]

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=0.75)

    np.testing.assert_array_equal(repaired, expected)
    assert stats["selected_pixels"] == int(selected.sum())
    assert stats["protected_pixels"] == int(protected.sum())
    assert stats["candidate_pixels"] == int((selected & ~protected).sum())
    assert stats["replaced_pixels"] == int((selected & ~protected).sum())
    assert stats["unsafe_pixels"] == stats["unresolved_pixels"] == 0
    record_stats(record_property, stats)


@pytest.mark.parametrize("time", [0.0, 0.2499, 1.75, 1.99])
def test_inactive_tracks_return_unmodified_target_with_zero_counts(time):
    rng = np.random.default_rng(919)
    target = rng.integers(0, 256, (HEIGHT, WIDTH, 3), dtype=np.uint8)
    reference = 255 - target
    settings = normalized_config([
        track("inactive", "replace", {"x": 8, "y": 8, "width": 40, "height": 24}, start=0.25, end=1.75),
    ])

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=time)

    np.testing.assert_array_equal(repaired, target)
    for name in ("selected_pixels", "replaced_pixels", "protected_pixels", "unsafe_pixels", "unresolved_pixels"):
        assert stats[name] == 0


def test_compatibility_wrapper_uses_current_time_and_never_mutates_frames(frames):
    settings = fixture_config(current_time=0.75)
    target, reference = frames["target"][9].copy(), frames["reference"][9].copy()
    target_before, reference_before = target.copy(), reference.copy()

    wrapped = engine.composite_frame(target, reference, settings)
    direct, _stats = engine.composite_frame_report(target, reference, settings, time=0.75)

    np.testing.assert_array_equal(wrapped, direct)
    np.testing.assert_array_equal(target, target_before)
    np.testing.assert_array_equal(reference, reference_before)


@pytest.mark.parametrize("mask_mode", ["rectangle", "difference"])
@pytest.mark.parametrize("guard_enabled", [False, True])
def test_controlled_motion_subtitles_and_clear_person_are_preserved_per_frame(frames, record_property, mask_mode, guard_enabled):
    settings = fixture_config(mask_mode=mask_mode, unsafe_policy="keep_target",
                              donor_guard={"enabled": guard_enabled, "threshold": 0.65, "block_size": 16})
    protected = rectangle_mask((HEIGHT, WIDTH), [PERSON_REGION])
    reports = []
    for index in range(FRAME_COUNT):
        target, reference = frames["target"][index], frames["reference"][index]
        selected = rectangle_mask(target.shape, expected_active_regions(index))
        safe = selected & ~protected

        repaired, stats = engine.composite_frame_report(target, reference, settings, time=index / FPS)

        np.testing.assert_array_equal(repaired[~selected], target[~selected])
        np.testing.assert_array_equal(repaired[protected], target[protected])
        if guard_enabled:
            # Screening can conservatively reject subtitle candidates near a
            # protected mosaic. Every requested pixel must then be either the
            # original clear target or its known clean donor, never fabricated.
            same_target = np.all(repaired == target, axis=2)
            same_clean = np.all(repaired == frames["clean"][index], axis=2)
            assert np.all((same_target | same_clean)[safe])
            assert stats["replaced_pixels"] + stats["unsafe_pixels"] == stats["candidate_pixels"]
            assert stats["unresolved_pixels"] == stats["unsafe_pixels"]
        else:
            np.testing.assert_array_equal(repaired[safe], frames["clean"][index][safe])
            assert stats["unsafe_pixels"] == stats["unresolved_pixels"] == 0
        assert stats["selected_pixels"] == int(selected.sum())
        assert stats["protected_pixels"] == int((selected & protected).sum())
        reports.append({"frame": index, "glyph_pixels": int(frames["text_masks"][index].sum()), **stats})
    record_stats(record_property, reports)


def text_difference_case():
    rng = np.random.default_rng(524)
    reference = rng.integers(30, 100, (80, 128, 3), dtype=np.uint8)
    target = reference + 4
    glyph = np.zeros((80, 128), dtype=np.uint8)
    cv2.putText(glyph, "WM", (20, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 255, 2, cv2.LINE_8)
    target[glyph > 0] = 250
    region = {"x": 8, "y": 12, "width": 108, "height": 48}
    return target, reference, glyph > 0, region


def test_difference_repairs_text_but_leaves_distant_candidate_background_unchanged(record_property):
    target, reference, glyph, region = text_difference_case()
    settings = fixture_config(regions=[region], tracks=[], mask_mode="difference", difference_threshold=18)
    selected = rectangle_mask(target.shape, [region])
    distance = cv2.distanceTransform((~glyph).astype(np.uint8), cv2.DIST_L2, 3)
    far_background = selected & (distance > 5)

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=0)

    np.testing.assert_array_equal(repaired[glyph], reference[glyph])
    np.testing.assert_array_equal(repaired[far_background], target[far_background])
    np.testing.assert_array_equal(repaired[~selected], target[~selected])
    assert 0 < stats["replaced_pixels"] < selected.sum() * 0.5
    assert stats["selected_pixels"] == int(selected.sum())
    record_stats(record_property, stats)


def test_difference_threshold_changes_real_pixels_and_never_leaks_outside_candidate():
    target, reference, glyph, region = text_difference_case()
    selected = rectangle_mask(target.shape, [region])
    settings = fixture_config(regions=[region], tracks=[], mask_mode="difference", difference_threshold=18)
    high, high_stats = engine.composite_frame_report(target, reference, settings, time=0)
    low, low_stats = engine.composite_frame_report(target, reference, {**settings, "difference_threshold": 2}, time=0)

    np.testing.assert_array_equal(low[selected], reference[selected])
    np.testing.assert_array_equal(low[~selected], target[~selected])
    np.testing.assert_array_equal(high[glyph], reference[glyph])
    assert low_stats["replaced_pixels"] > high_stats["replaced_pixels"]


def test_difference_manual_protection_keeps_text_and_counts_explicit_intent(record_property):
    target, reference, glyph, region = text_difference_case()
    protection = {"x": 18, "y": 18, "width": 24, "height": 32}
    settings = fixture_config(regions=[region], tracks=[track("protect-first-letter", "protect", protection)],
                              mask_mode="difference", unsafe_policy="error",
                              donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16})
    protected = rectangle_mask(target.shape, [protection])

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=0)

    np.testing.assert_array_equal(repaired[protected], target[protected])
    assert np.any(glyph & protected)
    assert stats["protected_pixels"] > 0
    assert stats["unresolved_pixels"] == stats["unsafe_pixels"] == 0
    record_stats(record_property, stats)


def test_manual_protection_prevents_mosaic_donor_in_strict_mode(record_property):
    target, reference, region = mosaic_guard_frames()
    settings = fixture_config(
        regions=[region], tracks=[track("protect-clear-person", "protect", region)],
        donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16}, unsafe_policy="error",
    )

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=0)

    np.testing.assert_array_equal(repaired, target)
    assert stats["selected_pixels"] == stats["protected_pixels"] == region["width"] * region["height"]
    assert stats["replaced_pixels"] == stats["candidate_pixels"] == 0
    assert stats["unresolved_pixels"] == stats["unsafe_pixels"] == 0
    record_stats(record_property, stats)


def test_automatic_guard_keeps_clear_target_pixels_when_reference_has_coarse_mosaic(record_property):
    target, reference, region = mosaic_guard_frames()
    settings = fixture_config(regions=[region], tracks=[],
                              donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16})

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=0)

    selected = rectangle_mask(target.shape, [region])
    np.testing.assert_array_equal(repaired[~selected], target[~selected])
    assert stats["unsafe_pixels"] > 0, "Controlled, visibly blocky reference was never flagged"
    assert stats["unresolved_pixels"] == stats["unsafe_pixels"]
    assert stats["replaced_pixels"] < stats["candidate_pixels"]
    unchanged_inside = np.all(repaired == target, axis=2) & selected
    assert unchanged_inside.sum() >= stats["unsafe_pixels"]
    assert stats["guard_diagnostics"]
    record_stats(record_property, stats)


def test_automatic_guard_strict_policy_rejects_unprotected_unsafe_donor():
    target, reference, region = mosaic_guard_frames()
    settings = fixture_config(regions=[region], tracks=[], unsafe_policy="error",
                              donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16})

    with pytest.raises(ValueError):
        engine.composite_frame_report(target, reference, settings, time=0)


def test_guard_disabled_preserves_legacy_exact_reference_replacement():
    target, reference, region = mosaic_guard_frames()
    settings = fixture_config(regions=[region], tracks=[], donor_guard={"enabled": False, "threshold": 0.65, "block_size": 16})
    selected = rectangle_mask(target.shape, [region])

    repaired, stats = engine.composite_frame_report(target, reference, settings, time=0)

    np.testing.assert_array_equal(repaired[selected], reference[selected])
    np.testing.assert_array_equal(repaired[~selected], target[~selected])
    assert stats["unsafe_pixels"] == stats["unresolved_pixels"] == 0


@pytest.mark.parametrize("mask_mode", ["rectangle", "difference"])
def test_lossless_export_follows_absolute_tracks_and_preserves_clear_target_person(tmp_path, media, frames, record_property, mask_mode):
    settings = fixture_config(mask_mode=mask_mode)
    output = tmp_path / f"dynamic-{mask_mode}.mkv"
    before = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in media.items()}

    stats = engine.export_video(str(media["target"]), str(media["reference"]), str(output), settings)

    actual = decoded_frames(output)
    assert len(actual) == FRAME_COUNT
    protected = rectangle_mask((HEIGHT, WIDTH), [PERSON_REGION])
    for index, repaired in enumerate(actual):
        selected = rectangle_mask(repaired.shape, expected_active_regions(index))
        safe = selected & ~protected
        np.testing.assert_array_equal(repaired[~selected], frames["target"][index][~selected])
        np.testing.assert_array_equal(repaired[protected], frames["target"][index][protected])
        np.testing.assert_array_equal(repaired[safe], frames["clean"][index][safe])
    assert {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in media.items()} == before
    assert stats["frames"] == FRAME_COUNT
    assert stats["repair_complete"] is True
    assert stats["unresolved_frames"] == 0
    assert stats["unresolved_ranges"] == []
    assert stats["protected_frames"] == FRAME_COUNT
    record_stats(record_property, stats)


def test_cropped_export_does_not_reset_track_time(tmp_path, media, frames):
    output = tmp_path / "cropped.mkv"

    engine.export_video(str(media["target"]), str(media["reference"]), str(output),
                        fixture_config(start_time=0.5, end_time=1.5))

    actual = decoded_frames(output)
    assert len(actual) == 12
    protected = rectangle_mask((HEIGHT, WIDTH), [PERSON_REGION])
    for local_index, repaired in enumerate(actual):
        target_index = local_index + 6
        selected = rectangle_mask(repaired.shape, expected_active_regions(target_index))
        safe = selected & ~protected
        np.testing.assert_array_equal(repaired[safe], frames["clean"][target_index][safe])
        np.testing.assert_array_equal(repaired[~safe], frames["target"][target_index][~safe])


def test_strict_negative_offset_requires_reference_only_during_active_track(tmp_path, frames, record_property):
    target_path, reference_path = tmp_path / "target.mkv", tmp_path / "short-reference.mkv"
    references = [
        np.full((HEIGHT, WIDTH, 3), (25 + index * 24, 180 - index * 15, 60 + index * 17), dtype=np.uint8)
        for index in range(6)
    ]
    write_lossless(target_path, frames["target"])
    write_lossless(reference_path, references)
    region = {"x": 12, "y": 16, "width": 48, "height": 20}
    settings = fixture_config(
        regions=[], tracks=[track("late-active-repair", "replace", region, start=1.0, end=1.25)],
        offset_seconds=-0.75, edge_mode="error",
    )
    output = tmp_path / "full-video-late-track.mkv"

    stats = engine.export_video(str(target_path), str(reference_path), str(output), settings)

    actual = decoded_frames(output)
    assert len(actual) == FRAME_COUNT
    selected = rectangle_mask((HEIGHT, WIDTH), [region])
    for index, repaired in enumerate(actual):
        if 12 <= index < 15:
            # The source is only 0.5s long. At absolute target times 1..1.25s,
            # a -0.75s offset maps these three frames to source frames 3,4,5.
            np.testing.assert_array_equal(repaired[selected], references[index - 9][selected])
            np.testing.assert_array_equal(repaired[~selected], frames["target"][index][~selected])
        else:
            # Both the negative source-time prefix and the exhausted-source
            # suffix are irrelevant when the track does not request pixels.
            np.testing.assert_array_equal(repaired, frames["target"][index])
    assert stats["clamped_frames"] == 0
    assert stats["selected_pixels"] == stats["replaced_pixels"] == 3 * region["width"] * region["height"]
    assert stats["unresolved_frames"] == 0
    assert stats["repair_complete"] is True
    record_stats(record_property, stats)


def test_strict_guard_export_failure_removes_unfinished_video_and_temporary_file(tmp_path):
    target, reference, region = mosaic_guard_frames()
    target_path, reference_path = tmp_path / "clear-target.mkv", tmp_path / "mosaic-reference.mkv"
    write_lossless(target_path, [target] * 6, fps=6)
    write_lossless(reference_path, [reference] * 6, fps=6)
    output = tmp_path / "must-not-exist.mkv"
    hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in (target_path, reference_path)]
    settings = fixture_config(regions=[region], tracks=[], unsafe_policy="error",
                              donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16})

    with pytest.raises(ValueError):
        engine.export_video(str(target_path), str(reference_path), str(output), settings)

    assert not output.exists()
    assert not list(tmp_path.glob(".repair-*"))
    assert [hashlib.sha256(path.read_bytes()).hexdigest() for path in (target_path, reference_path)] == hashes


def test_tracks_only_configuration_is_a_valid_video_repair(media):
    config = fixture_config(regions=[], tracks=[track("moving-only", "replace", moving_region(3), start=0.25, end=1.75)])

    validated = engine.validate_config(config, engine.probe_video(media["target"]), engine.probe_video(media["reference"]))

    assert validated["regions"] == []
    assert len(validated["tracks"]) == 1


def test_export_unresolved_ranges_follow_known_bad_donor_times_without_claiming_completion(tmp_path, record_property):
    target, mosaic, region = mosaic_guard_frames()
    target_path, reference_path = tmp_path / "target.mkv", tmp_path / "reference.mkv"
    bad_frames = {0, 1, 4, 5}
    references = [mosaic if index in bad_frames else target for index in range(6)]
    write_lossless(target_path, [target] * 6, fps=6)
    write_lossless(reference_path, references, fps=6)
    output = tmp_path / "kept-target-with-unresolved.mkv"
    settings = fixture_config(regions=[region], tracks=[], unsafe_policy="keep_target",
                              donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16})

    stats = engine.export_video(str(target_path), str(reference_path), str(output), settings)

    assert len(decoded_frames(output)) == 6
    assert stats["repair_complete"] is False
    assert stats["unresolved_frames"] == 4
    assert stats["protected_frames"] == 0
    assert stats["unsafe_pixels"] == stats["unresolved_pixels"] > 0
    assert stats["selected_pixels"] == 6 * region["width"] * region["height"]
    assert stats["unresolved_ranges"] == [
        {"start_time": 0.0, "end_time": 2 / 6},
        {"start_time": 4 / 6, "end_time": 1.0},
    ]
    assert {example["frame"] for example in stats["unresolved_examples"]} == bad_frames
    assert all(example["unsafe_pixels"] > 0 for example in stats["unresolved_examples"])
    assert stats["guard_is_heuristic"] is True
    record_stats(record_property, stats)


def test_strict_export_manual_protection_is_expected_preservation_not_unresolved_damage(tmp_path, record_property):
    target, reference, region = mosaic_guard_frames()
    target_path, reference_path = tmp_path / "target.mkv", tmp_path / "reference.mkv"
    write_lossless(target_path, [target] * 6, fps=6)
    write_lossless(reference_path, [reference] * 6, fps=6)
    output = tmp_path / "strict-manually-protected.mkv"
    settings = fixture_config(regions=[region], tracks=[track("manual-person", "protect", region, end=1.0)],
                              unsafe_policy="error", donor_guard={"enabled": True, "threshold": 0.65, "block_size": 16})

    stats = engine.export_video(str(target_path), str(reference_path), str(output), settings)

    frames = decoded_frames(output)
    assert len(frames) == 6
    for frame in frames:
        np.testing.assert_array_equal(frame, target)
    assert stats["protected_frames"] == 6
    assert stats["protected_pixels"] == stats["selected_pixels"] == 6 * region["width"] * region["height"]
    assert stats["replaced_pixels"] == stats["unresolved_pixels"] == 0
    assert stats["unresolved_frames"] == 0
    assert stats["unresolved_ranges"] == stats["unresolved_examples"] == []
    assert stats["repair_complete"] is True
    record_stats(record_property, stats)


def test_preview_report_api_decodes_to_expected_dynamic_repair_and_protection(tmp_path, monkeypatch, media, frames, record_property):
    from fastapi.testclient import TestClient
    import app as api

    monkeypatch.setattr(api, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(api, "PROJECTS", {})
    with TestClient(api.app) as client:
        created = client.post("/api/projects", json={
            "target_path": str(media["target"]), "reference_path": str(media["reference"]),
        })
        assert created.status_code == 200, created.text
        project_id = created.json()["id"]
        response = client.post(f"/api/projects/{project_id}/preview-report", json={
            **fixture_config(mask_mode="difference"), "time": 0.75,
        })

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["image_url"].startswith("data:image/png;base64,")
    payload = base64.b64decode(report["image_url"].split(",", 1)[1])
    decoded = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
    np.testing.assert_array_equal(decoded, frames["clean"][9])
    stats = report["stats"]
    selected = rectangle_mask(decoded.shape, expected_active_regions(9))
    protected = rectangle_mask(decoded.shape, [PERSON_REGION])
    assert stats["selected_pixels"] == int(selected.sum())
    assert stats["protected_pixels"] == int((selected & protected).sum())
    assert stats["replaced_pixels"] > 0
    assert stats["unsafe_pixels"] == stats["unresolved_pixels"] == 0
    record_stats(record_property, stats)


def test_tracking_api_follows_known_moving_text_and_stops_before_disappearance(tmp_path, monkeypatch, record_property):
    from fastapi.testclient import TestClient
    import app as api

    generated = []
    for index in range(18):
        image = np.full((HEIGHT, WIDTH, 3), 45, dtype=np.uint8)
        if index < 12:
            cv2.putText(image, "WM", (19 + 4 * index, 42),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (245, 245, 245), 2, cv2.LINE_8)
        generated.append(image)
    source = tmp_path / "moving-then-cut.mkv"
    write_lossless(source, generated)
    monkeypatch.setattr(api, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(api, "PROJECTS", {})
    with TestClient(api.app) as client:
        created = client.post("/api/projects", json={"target_path": str(source), "reference_path": str(source)})
        assert created.status_code == 200, created.text
        response = client.post(f"/api/projects/{created.json()['id']}/track", json={
            "time": 5 / FPS, "start_time": 0, "end_time": 1.5,
            "region": {"x": 16 + 4 * 5, "y": 24, "width": 60, "height": 24},
            "mode": "replace", "name": "Moving letters before cut",
        })

    assert response.status_code == 200, response.text
    result = response.json()
    tracked = result["track"]
    assert result["confidence"] > 0.9
    assert result["partial"] is True
    assert result["sample_step_frames"] == 1
    assert result["failed_samples"]
    assert any(failure["frame"] == 12 for failure in result["failed_samples"])
    assert tracked["start_time"] == 0
    assert tracked["end_time"] == pytest.approx(1.0)
    assert len(tracked["keyframes"]) == 12
    for keyframe in tracked["keyframes"]:
        index = round(keyframe["time"] * FPS)
        assert index < 12
        assert abs(keyframe["x"] - (16 + 4 * index)) <= 1
        assert abs(keyframe["y"] - 24) <= 1
        assert (keyframe["width"], keyframe["height"]) == (60, 24)
    config = normalized_config([tracked])
    assert regions_at_time(config, 1.0, WIDTH, HEIGHT) == ([], [])
    assert regions_at_time(config, 1.4, WIDTH, HEIGHT) == ([], [])
    record_property("tracking_result", json.dumps(result, ensure_ascii=True))
