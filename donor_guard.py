"""Conservative, local screening of reference patches before compositing.

``detect_degraded_reference(target, aligned_reference, candidate_mask, config)``
returns an unsafe boolean mask plus JSON-serializable diagnostics. Both images
must be uint8 BGR frames with identical geometry. The reference must already be
aligned in space and time. Only pixels in candidate_mask can become unsafe.
The caller must set its replacement alpha to ZERO at unsafe pixels, including
the feathered edge; it must keep the target pixels there. This module never
generates pixels, removes mosaics, modifies inputs, or selects replacement areas.

Defaults: enabled=True, threshold=0.65, block_size=16. A higher threshold accepts
more uncertain donors. block_size controls the screening/protection tiles, not
an assumed pixelation period. Several possible source block periods are checked.
The tile window has a small context halo. No full-frame image feature maps are
computed: only the supplied boolean mask is scanned to find candidate tiles.

Two kinds of evidence are used:
* Regular source gradient peaks in BOTH axes, flat block interiors and repeated
  grid boundaries suggest a block mosaic.
* A substantial loss of distributed source detail relative to the target
  suggests a smooth/blurred donor. Changed near-white lettering and its nearby
  outline are excluded from this comparison so a subtitle alone does not imply
  that a plain reference background is degraded.

This is a single-frame heuristic, not proof that a donor is safe. Small mosaics,
unusual block periods, compression, perspective, real tiled objects, alignment
errors, colored/large lettering and content changes can cause misses or false
alarms. White-letter suppression can hide real highlight detail. Unobservable
detail underneath text cannot be recovered or certified. Manual protected areas
and preview remain necessary for sensitive material. False positives deliberately
leave target text/watermarks in place. Excessive candidate coverage or tile count
fails closed (all those candidates are unsafe) instead of scanning the full image.
"""

from __future__ import annotations

import math
import time
from typing import Any

import cv2
import numpy as np


_METHOD = "local-reference-grid-and-detail-v1"
_MAX_TILES = 2048
_MAX_CANDIDATE_FRACTION = 0.25


def _configuration(config: dict[str, Any] | None) -> tuple[bool, float, int]:
    values = config or {}
    if not isinstance(values, dict):
        raise ValueError("donor guard config must be an object")
    enabled = values.get("enabled", True)
    if not isinstance(enabled, (bool, np.bool_)):
        raise ValueError("donor guard enabled must be boolean")
    threshold = values.get("threshold", 0.65)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError("donor guard threshold must be a finite number from 0 to 1")
    threshold = float(threshold)
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("donor guard threshold must be a finite number from 0 to 1")
    block_size = values.get("block_size", 16)
    if isinstance(block_size, bool) or not isinstance(block_size, (int, float)):
        raise ValueError("donor guard block_size must be an integer from 8 to 64")
    if not math.isfinite(float(block_size)) or int(block_size) != block_size or not 8 <= block_size <= 64:
        raise ValueError("donor guard block_size must be an integer from 8 to 64")
    return bool(enabled), threshold, int(block_size)


def _validate_frames(target: np.ndarray, reference: np.ndarray, mask: np.ndarray) -> None:
    if (
        not isinstance(target, np.ndarray)
        or not isinstance(reference, np.ndarray)
        or target.dtype != np.uint8
        or reference.dtype != np.uint8
        or target.ndim != 3
        or target.shape[2] != 3
        or target.shape != reference.shape
        or min(target.shape[:2]) < 1
    ):
        raise ValueError("target and aligned_reference must be equally sized uint8 BGR frames")
    if not isinstance(mask, np.ndarray) or mask.dtype != np.bool_ or mask.shape != target.shape[:2]:
        raise ValueError("candidate_mask must be a boolean HxW array matching the frames")


def _unit(value: float) -> float:
    return float(np.clip(value, 0.0, 1.0))


def _axis_grid(profile: np.ndarray, periods: tuple[int, ...]) -> float:
    """Repeated sharp boundaries at the same phase, not just one straight edge."""
    if profile.size < 10:
        return 0.0
    energy = np.maximum(profile.astype(np.float32) - 0.8, 0.0)
    total = float(np.sum(energy))
    if total < 3.0:
        return 0.0
    best = 0.0
    coordinates = np.arange(len(energy))
    for period in periods:
        if period < 4 or len(energy) < period * 2.5:
            continue
        phase_energy = np.bincount(coordinates % period, weights=energy, minlength=period)
        # Two adjacent phases tolerate mild resampling / codec ringing around
        # a block edge. The null distribution is two columns out of period.
        shares = (phase_energy + np.roll(phase_energy, -1)) / total
        phase = int(np.argmax(shares))
        excess = _unit((float(shares[phase]) - 2.0 / period) / (1.0 - 2.0 / period))
        starts = np.arange(phase, len(energy), period)
        repeated = np.maximum(energy[starts], energy[np.minimum(starts + 1, len(energy) - 1)])
        active_edges = int(np.count_nonzero(repeated > 1.2))
        # At least three independently visible boundaries are needed. One
        # window edge or a subtitle baseline cannot satisfy this rule.
        if active_edges < 3:
            continue
        repeat_support = min(1.0, active_edges / max(3, len(repeated) * 0.6))
        best = max(best, excess * repeat_support)
    return best


def _tile_evidence(target: np.ndarray, reference: np.ndarray, block_size: int) -> dict[str, float]:
    tgray = cv2.cvtColor(target, cv2.COLOR_BGR2GRAY).astype(np.float32)
    rgray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY).astype(np.float32)
    raw_difference = np.max(cv2.absdiff(target, reference), axis=2)
    chroma = np.max(target, axis=2).astype(np.int16) - np.min(target, axis=2).astype(np.int16)
    lettering = (tgray >= 205) & (chroma <= 38) & (tgray - rgray >= 16)
    # Suppress anti-aliasing and a thin dark outline around changed white
    # letters. Unchanged white image areas are retained as usable context.
    lettering = cv2.dilate(lettering.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    comparable = ~lettering
    comparable_changed = float(np.mean(raw_difference[comparable] > 10)) if np.any(comparable) else 0.0
    rdx, rdy = np.abs(np.diff(rgray, axis=1)), np.abs(np.diff(rgray, axis=0))
    tdx, tdy = np.abs(np.diff(tgray, axis=1)), np.abs(np.diff(tgray, axis=0))
    vx, vy = comparable[:, :-1] & comparable[:, 1:], comparable[:-1, :] & comparable[1:, :]
    target_gradients = np.concatenate((tdx[vx], tdy[vy]))
    reference_gradients = np.concatenate((rdx[vx], rdy[vy]))
    all_reference_gradients = np.concatenate((rdx.reshape(-1), rdy.reshape(-1)))
    reference_flatness = float(np.mean(all_reference_gradients <= 2.5)) if all_reference_gradients.size else 1.0
    target_detail = float(np.mean(np.minimum(target_gradients, 40))) if target_gradients.size else 0.0
    reference_detail = float(np.mean(np.minimum(reference_gradients, 40))) if reference_gradients.size else 0.0
    target_spread = float(np.mean(target_gradients > 4)) if target_gradients.size else 0.0
    ratio = reference_detail / max(target_detail, 0.1)
    periods = tuple(sorted({4, 6, 8, 10, 12, 16, 20, 24, 32, block_size, block_size // 2}))
    horizontal_grid = _axis_grid(np.mean(rdx, axis=0), periods) if rdx.size else 0.0
    vertical_grid = _axis_grid(np.mean(rdy, axis=1), periods) if rdy.size else 0.0
    grid_score = math.sqrt(horizontal_grid * vertical_grid) * _unit((reference_flatness - 0.40) / 0.45)
    # An actual tiled/window-grid object can be present in both clips. Its
    # unchanged regular edges are not evidence of a newly degraded donor.
    # Require distributed differences outside the changed lettering halo.
    if comparable_changed < 0.06:
        grid_score = 0.0
    detail_score = 0.0
    enough_context = target_gradients.size >= max(32, target.shape[0] * target.shape[1] * 0.15)
    if enough_context and target_detail >= 2.6 and target_spread >= 0.16 and ratio < 0.68 and reference_flatness >= 0.45:
        detail_score = (
            0.35 * _unit((0.75 - ratio) / 0.55)
            + 0.25 * _unit((target_detail - 1.8) / 4.0)
            + 0.20 * _unit((target_spread - 0.08) / 0.24)
            + 0.20 * _unit((reference_flatness - 0.35) / 0.45)
        )
    return {
        "grid_score": float(grid_score),
        "detail_loss_score": float(detail_score),
        "reference_flatness": reference_flatness,
        "target_detail": target_detail,
        "reference_detail": reference_detail,
        "target_detail_spread": target_spread,
        "suppressed_letter_fraction": float(np.mean(lettering)),
        "changed_fraction": float(np.mean(raw_difference > 8)),
        "nonletter_changed_fraction": comparable_changed,
    }


def detect_degraded_reference(
    target: np.ndarray,
    aligned_reference: np.ndarray,
    candidate_mask: np.ndarray,
    config: dict[str, Any] | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Return suspected-degraded donor pixels, always a subset of candidates.

    Inputs are never modified. ``diagnostics`` is JSON serializable and its
    confidence scores are heuristic evidence scores, not calibrated probabilities.
    Empty or disabled screening returns an all-false unsafe mask. Tiny/hidden
    differences may be inconclusive; an empty unsafe mask is not a safety claim.
    """
    started = time.perf_counter()
    _validate_frames(target, aligned_reference, candidate_mask)
    enabled, threshold, block_size = _configuration(config)
    height, width = target.shape[:2]
    unsafe = np.zeros((height, width), dtype=bool)
    candidate_pixels = int(np.count_nonzero(candidate_mask))
    diagnostics: dict[str, Any] = {
        "enabled": enabled,
        "method": _METHOD,
        "threshold": threshold,
        "block_size": block_size,
        "candidate_pixels": candidate_pixels,
        "checked_tiles": 0,
        "protected_tiles": 0,
        "unsafe_pixels": 0,
        "unsafe_fraction": 0.0,
        "analysis_limited": False,
        "regions": [],
        "message": "启发式取材保护仅提示疑似劣化，未检出不代表素材已获安全认证；请结合手动保护区和预览。",
    }
    if not enabled or not candidate_pixels:
        diagnostics["decision"] = "disabled" if not enabled else "no_candidates"
        diagnostics["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return unsafe, diagnostics
    ys, xs = np.nonzero(candidate_mask)
    tiles_per_row = (width + block_size - 1) // block_size
    tile_keys = np.unique((ys // block_size) * tiles_per_row + xs // block_size)
    if len(tile_keys) > _MAX_TILES or (height * width >= 256 * 256 and candidate_pixels > height * width * _MAX_CANDIDATE_FRACTION):
        unsafe[candidate_mask] = True
        diagnostics.update({
            "analysis_limited": True,
            "decision": "candidate_limit_keep_target",
            "unsafe_pixels": candidate_pixels,
            "unsafe_fraction": 1.0,
            "message": "候选范围过大，保守取材保护保留这些目标像素；请缩小文字选区或拆分选区。",
        })
        diagnostics["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return unsafe, diagnostics
    # Four screening tiles of context are enough to observe repeated mosaic
    # boundaries. Every extracted image patch is bounded independently of the
    # full image dimensions or distant disjoint candidate regions.
    halo = max(16, min(48, block_size * 3 // 2))
    records = []
    evidence_cache: dict[tuple[int, int], dict[str, float]] = {}
    for key in tile_keys:
        tile_y, tile_x = divmod(int(key), tiles_per_row)
        x0, y0 = tile_x * block_size, tile_y * block_size
        x1, y1 = min(width, x0 + block_size), min(height, y0 + block_size)
        local_candidates = candidate_mask[y0:y1, x0:x1]
        target_core = target[y0:y1, x0:x1]
        reference_core = aligned_reference[y0:y1, x0:x1]
        # Equal donors, including a mosaic already present identically in both
        # clips, cannot degrade the candidate and need no feature extraction.
        core_difference = np.max(cv2.absdiff(target_core, reference_core), axis=2)
        diagnostics["checked_tiles"] += 1
        if float(np.mean(core_difference[local_candidates] > 6)) < 0.02:
            continue
        # Adjacent 2x2 protection tiles share one bounded feature window. This
        # reduces duplicate work while protection remains clipped per tile.
        cache_key = (tile_y // 2, tile_x // 2)
        evidence = evidence_cache.get(cache_key)
        if evidence is None:
            gx0, gy0 = (tile_x // 2) * block_size * 2, (tile_y // 2) * block_size * 2
            px0, py0 = max(0, gx0 - halo), max(0, gy0 - halo)
            px1, py1 = min(width, gx0 + 2 * block_size + halo), min(height, gy0 + 2 * block_size + halo)
            evidence = _tile_evidence(target[py0:py1, px0:px1], aligned_reference[py0:py1, px0:px1], block_size)
            evidence_cache[cache_key] = evidence
        score = max(evidence["grid_score"], evidence["detail_loss_score"])
        if score <= 0.0 or score < threshold:
            continue
        # This assignment, including a suspected block's edge, never grows the
        # supplied candidate mask. The caller's feather must also be zero here.
        unsafe[y0:y1, x0:x1] |= local_candidates
        diagnostics["protected_tiles"] += 1
        if len(records) < 64:
            records.append({
                "x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
                "score": round(score, 4),
                "reason": "block_grid" if evidence["grid_score"] >= evidence["detail_loss_score"] else "detail_loss",
                **{name: round(value, 4) for name, value in evidence.items()},
            })
    unsafe &= candidate_mask
    unsafe_pixels = int(np.count_nonzero(unsafe))
    diagnostics.update({
        "unsafe_pixels": unsafe_pixels,
        "feature_windows": len(evidence_cache),
        "unsafe_fraction": unsafe_pixels / candidate_pixels,
        "regions": records,
        "regions_truncated": diagnostics["protected_tiles"] > len(records),
        "decision": "keep_target_on_suspected_damage" if unsafe_pixels else "no_damage_detected_not_certified",
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    })
    return unsafe, diagnostics
