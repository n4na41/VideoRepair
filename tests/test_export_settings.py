"""Independent export-contract tests, including real FFmpeg output inspection.

The tests use tiny one-second clips and check decoded media behavior. Existing
local-compositing tests live in test_engine.py and remain unchanged here.
"""

from __future__ import annotations

from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from export_options import ExportSettingsError, normalize_export_settings  # noqa: E402
import repair_engine as engine  # noqa: E402
from tools.verify_export_settings import (  # noqa: E402
    decode_video,
    decoded_audio,
    generate_source,
    h264_encoder_settings,
    h264_hrd_metadata,
    inspect_media,
)


TARGET_INFO = {
    "name": "source.mkv", "width": 96, "height": 64, "fps": 24.0,
    "frames": 24, "duration": 1.0, "has_audio": True,
}


def repair_config(settings=None):
    return {
        "regions": [{"x": 8, "y": 8, "width": 16, "height": 12}],
        "offset_seconds": 0, "scale": 1, "shift_x": 0, "shift_y": 0,
        "feather": 0, "color_match": False, "quality": "high", "edge_mode": "hold",
        "start_time": 0, "end_time": None, "export_settings": settings,
    }


@pytest.fixture(scope="module")
def sources(tmp_path_factory):
    directory = tmp_path_factory.mktemp("export-source")
    source = directory / "source.mkv"
    no_audio = directory / "silent-source.mkv"
    frames = generate_source(source)
    generate_source(no_audio, audio=False)
    return {"source": source, "no_audio": no_audio, "frames": frames, "directory": directory}


def export_case(tmp_path, sources, settings, extension, *, source_key="source"):
    output = tmp_path / f"result.{extension}"
    source = sources[source_key]
    stats = engine.export_video(str(source), str(source), str(output), repair_config(settings))
    assert output.is_file() and output.stat().st_size > 0
    metadata = inspect_media(output)
    return output, stats, metadata


def record_metadata(record_property, settings, metadata, **extra):
    record_property("settings", json.dumps(settings, ensure_ascii=True))
    record_property("actual_output", json.dumps(metadata, ensure_ascii=True))
    for key, value in extra.items():
        record_property(key, json.dumps(value, ensure_ascii=True))


def dominant_frequency(samples, sample_rate):
    centered = samples.astype(np.float64) - samples.mean()
    spectrum = np.abs(np.fft.rfft(centered * np.hanning(centered.size)))
    return np.fft.rfftfreq(centered.size, d=1 / sample_rate)[np.argmax(spectrum)]


def test_legacy_high_and_lossless_defaults_still_match_existing_export_behavior():
    high = normalize_export_settings(None, TARGET_INFO, quality="high")
    lossless = normalize_export_settings(None, TARGET_INFO, quality="lossless")

    assert high["container"] == "mp4"
    assert high["video_codec"] == "h264"
    assert high["rate_control"] == "crf"
    assert high["crf"] == 16
    assert lossless["container"] == "mkv"
    assert lossless["video_codec"] == "ffv1"
    assert lossless["audio_codec"] == "copy"
    assert lossless["sample_rate"] is None
    assert lossless["channels"] == 0


def test_normalization_does_not_mutate_caller_data_and_accepts_fractional_fps():
    raw = {"fps": "30000/1001", "sample_rate": None, "channels": 0, "pixel_aspect": "4:3"}
    before = json.loads(json.dumps(raw))

    settings = normalize_export_settings(raw, TARGET_INFO)

    assert raw == before
    assert float(Fraction(str(settings["fps"]))) == pytest.approx(30000 / 1001)
    assert settings["sample_rate"] is None
    assert settings["channels"] == 0
    assert Fraction(str(settings["pixel_aspect"]).replace(":", "/")) == Fraction(4, 3)


@pytest.mark.parametrize("raw", [
    {"container": "exe"},
    {"video_codec": "vp9"},
    {"width": 0},
    {"height": -8},
    {"fps": 0},
    {"fps": float("nan")},
    {"fps": float("inf")},
    {"fps": "invalid"},
    {"fps": "1/0"},
    {"field_order": "automatic"},
    {"pixel_aspect": "0:1"},
    {"pixel_aspect": "1:0"},
    {"pixel_aspect": "broken"},
    {"rate_control": "abr"},
    {"crf": -1},
    {"crf": 52},
    {"rate_control": "cbr", "video_bitrate_mbps": 0},
    {"rate_control": "vbr", "video_bitrate_mbps": 2, "max_bitrate_mbps": 1},
    {"encoder_preset": "not-a-preset"},
    {"audio_codec": "mp3"},
    {"channels": 3},
    {"sample_rate": 12345},
    {"audio_bitrate_kbps": 0},
    {"video_enabled": False, "audio_enabled": False},
    {"container": "mp4", "video_codec": "ffv1"},
    {"container": "mov", "video_codec": "ffv1"},
    {"container": "mp4", "audio_codec": "copy"},
    {"container": "mp4", "audio_codec": "pcm_s16le"},
    {"container": "mp4", "video_enabled": False},
    {"container": "m4a", "video_enabled": False, "audio_codec": "pcm_s16le"},
    {"container": "wav", "video_enabled": False, "audio_codec": "aac"},
])
def test_invalid_numbers_enums_and_mutually_exclusive_settings_are_rejected(raw):
    with pytest.raises(ExportSettingsError):
        normalize_export_settings(raw, TARGET_INFO)


def test_audio_only_requires_real_source_audio():
    with pytest.raises(ExportSettingsError):
        normalize_export_settings(
            {"video_enabled": False, "container": "m4a", "audio_codec": "aac"},
            {**TARGET_INFO, "has_audio": False},
        )


def test_copy_audio_normalizes_ignored_encoding_controls():
    settings = normalize_export_settings(
        {"container": "mkv", "audio_codec": "copy", "sample_rate": 44100, "channels": 1, "audio_bitrate_kbps": 128},
        TARGET_INFO,
    )

    assert settings["sample_rate"] is None
    assert settings["channels"] == 0


@pytest.mark.parametrize("codec,container", [("h264", "mp4"), ("hevc", "mp4"), ("ffv1", "mkv")])
def test_actual_video_codec_and_full_frame_count(tmp_path, sources, record_property, codec, container):
    settings = {"container": container, "video_codec": codec, "encoder_preset": "ultrafast"}
    output, stats, metadata = export_case(tmp_path, sources, settings, container)
    record_metadata(record_property, settings, metadata, stats=stats)

    assert metadata["video"]["codec_id"] == {"h264": "h264", "hevc": "hevc", "ffv1": "ffv1"}[codec]
    assert (metadata["video"]["width"], metadata["video"]["height"]) == (96, 64)
    assert metadata["video"]["fps"] == pytest.approx(24)
    assert len(decode_video(output)) == 24
    assert metadata["video"]["playable_duration_seconds"] == pytest.approx(1, abs=0.002)


def test_actual_resolution_frame_rate_and_pixel_aspect(tmp_path, sources, record_property):
    settings = {
        "width": 64, "height": 48, "fps": "12/1", "pixel_aspect": "4:3",
        "encoder_preset": "ultrafast", "audio_enabled": False,
    }
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    record_metadata(record_property, settings, metadata)

    assert (metadata["video"]["width"], metadata["video"]["height"]) == (64, 48)
    assert metadata["video"]["fps"] == pytest.approx(12)
    assert len(decode_video(output)) == 12
    assert Fraction(metadata["video"]["sar"].replace(":", "/")) == Fraction(4, 3)
    assert metadata["video"]["decoded_sample_aspects"]
    assert all(Fraction(value) == Fraction(4, 3) for value in metadata["video"]["decoded_sample_aspects"])
    assert "audio" not in metadata


def test_fractional_frame_rate_is_applied_to_real_video(tmp_path, sources, record_property):
    settings = {"fps": "30000/1001", "audio_enabled": False, "encoder_preset": "ultrafast"}
    output, stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    record_metadata(record_property, settings, metadata, stats=stats)

    assert metadata["video"]["fps"] == pytest.approx(30000 / 1001)
    assert len(decode_video(output)) == 30
    assert metadata["video"]["playable_duration_seconds"] == pytest.approx(1, abs=1001 / 30000)


@pytest.mark.parametrize("field_order,decoded_flag", [("progressive", "P"), ("tff", "T"), ("bff", "B")])
def test_actual_decoded_interlace_field_order(tmp_path, sources, record_property, field_order, decoded_flag):
    settings = {"field_order": field_order, "encoder_preset": "fast", "audio_enabled": False}
    _output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    record_metadata(record_property, settings, metadata)

    assert metadata["video"]["decoded_field_orders"]
    assert set(metadata["video"]["decoded_field_orders"]) == {decoded_flag}


@pytest.mark.parametrize("sample_rate,channels", [(44100, 1), (48000, 2), (32000, 1)])
def test_aac_resampling_and_channels_affect_real_decoded_audio(tmp_path, sources, record_property, sample_rate, channels):
    settings = {
        "sample_rate": sample_rate, "channels": channels, "audio_codec": "aac",
        "audio_bitrate_kbps": 128, "encoder_preset": "ultrafast",
    }
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    audio = decoded_audio(output)
    record_metadata(record_property, settings, metadata)

    assert metadata["audio"]["codec_id"] == "aac"
    assert audio["decoded_sample_rate"] == sample_rate
    assert audio["channels"] == channels
    assert audio["decoded_duration_seconds"] == pytest.approx(1, abs=0.06)
    assert np.max(np.abs(audio["samples"])) > 1000
    if channels == 2:
        assert dominant_frequency(audio["samples"][:, 0], sample_rate) == pytest.approx(440, abs=3)
        assert dominant_frequency(audio["samples"][:, 1], sample_rate) == pytest.approx(880, abs=3)
    else:
        spectrum = np.abs(np.fft.rfft(audio["samples"][:, 0] * np.hanning(audio["samples"].shape[0])))
        frequencies = np.fft.rfftfreq(audio["samples"].shape[0], d=1 / sample_rate)
        assert spectrum[np.argmin(np.abs(frequencies - 440))] > spectrum.max() * 0.25
        assert spectrum[np.argmin(np.abs(frequencies - 880))] > spectrum.max() * 0.25


@pytest.mark.parametrize("container,codec", [("m4a", "aac"), ("wav", "pcm_s16le")])
def test_audio_only_has_no_video_and_retains_actual_audio(tmp_path, sources, record_property, container, codec):
    settings = {
        "container": container, "video_enabled": False, "audio_enabled": True,
        "audio_codec": codec, "sample_rate": 44100, "channels": 1, "audio_bitrate_kbps": 128,
    }
    output, _stats, metadata = export_case(tmp_path, sources, settings, container)
    audio = decoded_audio(output)
    record_metadata(record_property, settings, metadata)

    assert "video" not in metadata
    assert metadata["audio"]["codec_id"] == codec
    assert audio["decoded_sample_rate"] == 44100
    assert audio["channels"] == 1
    assert audio["decoded_duration_seconds"] == pytest.approx(1, abs=0.06)
    assert np.max(np.abs(audio["samples"])) > 1000


def test_disabling_audio_removes_the_audio_stream(tmp_path, sources, record_property):
    settings = {"audio_enabled": False, "encoder_preset": "ultrafast"}
    _output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    record_metadata(record_property, settings, metadata)

    assert "video" in metadata
    assert "audio" not in metadata


def test_video_with_silent_source_exports_without_synthesizing_audio(tmp_path, sources, record_property):
    settings = {"audio_enabled": True, "encoder_preset": "ultrafast"}
    _output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4", source_key="no_audio")
    record_metadata(record_property, settings, metadata)

    assert "video" in metadata
    assert "audio" not in metadata


def test_audio_copy_preserves_samples_and_default_lossless_pixels(tmp_path, sources, record_property):
    settings = {"container": "mkv", "video_codec": "ffv1", "audio_codec": "copy"}
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mkv")
    record_metadata(record_property, settings, metadata)

    actual_frames = decode_video(output)
    assert len(actual_frames) == 24
    for expected, actual in zip(sources["frames"], actual_frames):
        np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(decoded_audio(output)["samples"], decoded_audio(sources["source"])["samples"])


def test_crf_controls_actual_file_size_and_decoded_error(tmp_path, sources, record_property):
    outputs = []
    for crf in (15, 40):
        directory = tmp_path / f"crf-{crf}"
        directory.mkdir()
        settings = {"crf": crf, "rate_control": "crf", "audio_enabled": False, "encoder_preset": "veryfast"}
        output, _stats, metadata = export_case(directory, sources, settings, "mp4")
        actual = np.stack(decode_video(output)).astype(np.float64)
        expected = np.stack(sources["frames"]).astype(np.float64)
        assert actual.shape == expected.shape
        outputs.append({"crf": crf, "bytes": output.stat().st_size, "mse": float(np.mean((actual - expected) ** 2)), "metadata": metadata})
    record_property("crf_results", json.dumps(outputs))

    assert outputs[0]["bytes"] > outputs[1]["bytes"] * 1.3
    assert outputs[0]["mse"] < outputs[1]["mse"]


def test_cbr_is_signaled_in_actual_h264_bitstream(tmp_path, sources, record_property):
    settings = {
        "rate_control": "cbr", "video_bitrate_mbps": 0.5,
        "max_bitrate_mbps": 0.5, "audio_enabled": False, "encoder_preset": "veryfast",
    }
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    hrd = h264_hrd_metadata(output)
    sei = h264_encoder_settings(output)
    record_metadata(record_property, settings, metadata, h264_hrd=hrd, encoder_sei=sei)

    assert metadata["video"]["codec_id"] == "h264"
    assert hrd["nal_hrd_parameters_present_flag"] == 1
    assert hrd["cbr_flag[0]"] == 1
    assert hrd["signaled_bitrate_bps"] == pytest.approx(500_000, rel=0.001)
    assert hrd["signaled_buffer_bits"] == pytest.approx(1_000_000, rel=0.001)
    assert sei["rc"] == "cbr"
    assert float(sei["bitrate"]) == pytest.approx(500)
    assert len(decode_video(output)) == 24


def test_hevc_progressive_cbr_is_signaled_in_actual_bitstream(tmp_path, sources, record_property):
    settings = {
        "video_codec": "hevc", "field_order": "progressive", "rate_control": "cbr",
        "video_bitrate_mbps": 0.5, "max_bitrate_mbps": 0.5,
        "audio_enabled": False, "encoder_preset": "ultrafast",
    }
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    hrd = h264_hrd_metadata(output)
    record_metadata(record_property, settings, metadata, hevc_hrd=hrd)

    assert metadata["video"]["codec_id"] == "hevc"
    assert set(metadata["video"]["decoded_field_orders"]) == {"P"}
    assert hrd["nal_hrd_parameters_present_flag"] == 1
    assert hrd["cbr_flag[0]"] == 1
    assert hrd["signaled_bitrate_bps"] == pytest.approx(500_000, rel=0.001)
    assert hrd["signaled_buffer_bits"] == pytest.approx(1_000_000, rel=0.001)
    assert len(decode_video(output)) == 24


@pytest.mark.parametrize("field_order", ["tff", "bff"])
def test_hevc_interlace_is_rejected_with_an_explicit_h264_alternative(record_property, field_order):
    settings = {
        "video_codec": "hevc", "field_order": field_order,
        "audio_enabled": False, "encoder_preset": "ultrafast",
    }
    with pytest.raises(ExportSettingsError) as caught:
        normalize_export_settings(settings, TARGET_INFO)

    record_property("rejected_combination", str(caught.value))
    assert "H.264" in str(caught.value)


def test_vbr_encodes_real_video_under_the_requested_vbv_cap(tmp_path, sources, record_property):
    settings = {
        "rate_control": "vbr", "video_bitrate_mbps": 0.3,
        "max_bitrate_mbps": 0.5, "audio_enabled": False, "encoder_preset": "veryfast",
    }
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    hrd = h264_hrd_metadata(output)
    sei = h264_encoder_settings(output)
    record_metadata(record_property, settings, metadata, h264_hrd=hrd, encoder_sei=sei)

    assert metadata["video"]["codec_id"] == "h264"
    assert len(decode_video(output)) == 24
    assert len(set(metadata["video"]["packet_sizes"])) > 3
    assert sei["rc"] == "abr"
    assert float(sei["bitrate"]) == pytest.approx(300)
    assert float(sei["vbv_maxrate"]) == pytest.approx(500)
    assert float(sei["vbv_bufsize"]) == pytest.approx(1000)
    # The encoder may omit optional VUI HRD signaling for VBR. Its real packet
    # payload still has to fit the 1-second maxrate plus the 2*maxrate VBV.
    assert metadata["video"]["packet_payload_bytes"] * 8 <= 500_000 + 1_000_000
    assert hrd.get("cbr_flag[0]", 0) == 0


@pytest.mark.parametrize("preset", ["ultrafast", "veryfast", "fast", "medium", "slow"])
def test_encoder_preset_combinations_remain_decodable(tmp_path, sources, record_property, preset):
    settings = {"encoder_preset": preset, "audio_enabled": False}
    output, _stats, metadata = export_case(tmp_path, sources, settings, "mp4")
    sei = h264_encoder_settings(output)
    record_metadata(record_property, settings, metadata, encoder_sei=sei)

    assert len(decode_video(output)) == 24
    assert metadata["video"]["codec_id"] == "h264"
    assert int(sei["subme"]) == {"ultrafast": 0, "veryfast": 2, "fast": 6, "medium": 7, "slow": 8}[preset]


def test_export_refuses_existing_output_without_changing_it(tmp_path, sources):
    output = tmp_path / "already-exists.mp4"
    output.write_bytes(b"original contents, must remain intact")
    before = hashlib.sha256(output.read_bytes()).hexdigest()

    with pytest.raises(ValueError):
        engine.export_video(str(sources["source"]), str(sources["source"]), str(output), repair_config())

    assert hashlib.sha256(output.read_bytes()).hexdigest() == before


class QueuedCalls:
    def __init__(self):
        self.calls = []

    def submit(self, callback, *args):
        self.calls.append((callback, args))


@pytest.fixture
def api_client(tmp_path, sources, monkeypatch):
    from fastapi.testclient import TestClient
    import app as api

    queue = QueuedCalls()
    monkeypatch.setattr(api, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(api, "PROJECTS", {})
    monkeypatch.setattr(api, "JOBS", {})
    monkeypatch.setattr(api, "EXPORT_POOL", queue)
    with TestClient(api.app) as client:
        response = client.post("/api/projects", json={
            "target_path": str(sources["source"]),
            "reference_path": str(sources["source"]),
        })
        assert response.status_code == 200, response.text
        yield client, api, response.json()["id"], queue


@pytest.mark.parametrize("name", [
    "../escape", "folder/file", "folder\\file", "C:\\escape", "bad:name", "bad*name",
    "bad?name", "bad<name", 'bad"name', "bad|name", "bad\nname", " ", "ending.",
    "CON", "con.mp4", "NUL.wav", "AUX", "COM1", "LPT9.txt",
])
def test_api_rejects_path_traversal_invalid_windows_names_and_reserved_names(api_client, name):
    client, _api, project_id, queue = api_client
    body = {**repair_config(), "output_name": name}

    response = client.post(f"/api/projects/{project_id}/jobs", json=body)

    assert response.status_code == 400, response.text
    assert not queue.calls


@pytest.mark.parametrize("directory_kind", ["relative", "missing", "file"])
def test_api_rejects_invalid_output_directories(api_client, tmp_path, directory_kind):
    client, _api, project_id, queue = api_client
    directories = {
        "relative": "relative-folder",
        "missing": str(tmp_path / "not-created"),
        "file": str(tmp_path / "file.mp4"),
    }
    Path(directories["file"]).write_bytes(b"This is a file, not a folder")
    body = {**repair_config(), "output_name": "output", "output_dir": directories[directory_kind]}

    response = client.post(f"/api/projects/{project_id}/jobs", json=body)

    assert response.status_code == 400, response.text
    assert not queue.calls


@pytest.mark.parametrize("name,settings,expected", [
    ("clip.mp4", {"container": "mkv", "video_codec": "ffv1"}, "clip.mkv"),
    ("clip.custom", None, "clip.custom.mp4"),
    ("局部修复 成品", None, "局部修复 成品.mp4"),
])
def test_api_output_basename_and_extension_follow_selected_container(api_client, tmp_path, name, settings, expected):
    client, _api, project_id, queue = api_client
    body = {**repair_config(settings), "output_name": name, "output_dir": str(tmp_path)}

    response = client.post(f"/api/projects/{project_id}/jobs", json=body)

    assert response.status_code == 200, response.text
    job = response.json()
    assert job["output_name"] == expected
    assert Path(job["output_path"]) == tmp_path / expected
    assert len(queue.calls) == 1


def test_api_default_output_is_inside_local_data_directory(api_client):
    client, api, project_id, _queue = api_client

    response = client.post(f"/api/projects/{project_id}/jobs", json=repair_config())

    assert response.status_code == 200, response.text
    output = Path(response.json()["output_path"])
    assert output.parent == api.DATA_ROOT / "outputs"
    assert output.suffix == ".mp4"


def test_api_refuses_existing_and_already_queued_output_names(api_client, tmp_path):
    client, _api, project_id, queue = api_client
    existing = tmp_path / "existing.mp4"
    existing.write_bytes(b"Keep existing file exactly")
    body = {**repair_config(), "output_name": "existing", "output_dir": str(tmp_path)}

    response = client.post(f"/api/projects/{project_id}/jobs", json=body)

    assert response.status_code == 409, response.text
    assert existing.read_bytes() == b"Keep existing file exactly"
    assert not queue.calls
    body["output_name"] = "queued"
    first = client.post(f"/api/projects/{project_id}/jobs", json=body)
    second = client.post(f"/api/projects/{project_id}/jobs", json=body)
    assert first.status_code == 200, first.text
    assert second.status_code == 409, second.text
    assert len(queue.calls) == 1


def test_api_refuses_source_path_even_with_matching_codec_and_extension(api_client, sources):
    client, _api, project_id, queue = api_client
    before = hashlib.sha256(sources["source"].read_bytes()).hexdigest()
    body = {
        **repair_config({"container": "mkv", "video_codec": "ffv1", "audio_codec": "copy"}),
        "output_name": sources["source"].name,
        "output_dir": str(sources["source"].parent),
    }

    response = client.post(f"/api/projects/{project_id}/jobs", json=body)

    assert response.status_code == 400, response.text
    assert not queue.calls
    assert hashlib.sha256(sources["source"].read_bytes()).hexdigest() == before


def test_api_audio_only_job_with_empty_regions_exports_real_downloadable_m4a(api_client, tmp_path, record_property):
    client, _api, project_id, queue = api_client
    settings = {
        "video_enabled": False, "audio_enabled": True, "container": "m4a",
        "audio_codec": "aac", "sample_rate": 44100, "channels": 1,
    }
    body = {**repair_config(settings), "regions": [], "output_name": "only-audio", "output_dir": str(tmp_path)}

    response = client.post(f"/api/projects/{project_id}/jobs", json=body)
    assert response.status_code == 200, response.text
    assert len(queue.calls) == 1
    callback, arguments = queue.calls[0]
    callback(*arguments)
    completed = client.get(f"/api/jobs/{response.json()['id']}")
    assert completed.status_code == 200
    job = completed.json()
    assert job["status"] == "completed", job
    metadata = inspect_media(Path(job["output_path"]))
    record_metadata(record_property, settings, metadata)

    assert "video" not in metadata
    assert metadata["audio"]["codec_id"] == "aac"
    assert metadata["audio"]["decoded_sample_rate"] == 44100
    assert metadata["audio"]["channels"] == 1
    download = client.get(job["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "audio/mp4"
    assert download.content == Path(job["output_path"]).read_bytes()


def test_api_video_export_requires_at_least_one_repair_region(api_client):
    client, _api, project_id, queue = api_client

    response = client.post(f"/api/projects/{project_id}/jobs", json={**repair_config(), "regions": []})

    assert response.status_code == 400, response.text
    assert not queue.calls


def test_export_presets_roundtrip_across_clients_with_different_local_ports(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app as api

    monkeypatch.setattr(api, "DATA_ROOT", tmp_path)
    body = {"presets": [{
        "id": "preset-portrait-1", "name": "手机竖屏 高清", "settings": {
            "container": "mp4", "video_codec": "h264", "width": 1080, "height": 1920,
            "fps": "30000/1001", "audio_codec": "aac", "sample_rate": 44100,
            "channels": 2, "preset_name": "手机竖屏 高清",
        },
    }]}
    with TestClient(api.app, base_url="http://127.0.0.1:49101") as first:
        assert first.get("/api/export-presets").json() == {"presets": []}
        response = first.put("/api/export-presets", json=body)
        assert response.status_code == 200, response.text
        assert response.json() == body
    saved = tmp_path / "export-presets.json"
    assert json.loads(saved.read_text(encoding="utf-8")) == body
    assert not saved.with_suffix(".tmp").exists()

    with TestClient(api.app, base_url="http://127.0.0.1:59202") as restarted:
        response = restarted.get("/api/export-presets")
        assert response.status_code == 200, response.text
        assert response.json() == body
        assert restarted.put("/api/export-presets", json={"presets": []}).status_code == 200
    with TestClient(api.app, base_url="http://127.0.0.1:49303") as third:
        assert third.get("/api/export-presets").json() == {"presets": []}


def test_export_presets_duplicate_ids_rejected_without_overwriting_saved_data(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app as api

    monkeypatch.setattr(api, "DATA_ROOT", tmp_path)
    original = {"presets": [{"id": "keep", "name": "Keep preset", "settings": {"crf": 18}}]}
    with TestClient(api.app) as client:
        assert client.put("/api/export-presets", json=original).status_code == 200
        saved = tmp_path / "export-presets.json"
        before = saved.read_bytes()
        response = client.put("/api/export-presets", json={"presets": [
            {"id": "duplicate", "name": "First", "settings": {"crf": 16}},
            {"id": "duplicate", "name": "Second", "settings": {"crf": 20}},
        ]})

        assert response.status_code == 400, response.text
        assert saved.read_bytes() == before
        assert client.get("/api/export-presets").json() == original


def test_export_presets_corrupt_file_returns_error_and_preserves_recovery_data(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app as api

    monkeypatch.setattr(api, "DATA_ROOT", tmp_path)
    saved = tmp_path / "export-presets.json"
    original_bytes = b'{"presets": [{"id": "recover", "name": "Unfinished'
    saved.write_bytes(original_bytes)
    with TestClient(api.app) as client:
        response = client.get("/api/export-presets")

    assert response.status_code == 500, response.text
    assert "presets" not in response.json()
    assert saved.read_bytes() == original_bytes
