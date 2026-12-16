"""Rate calibration for the PC continuous controller. World angles are in degrees."""

from __future__ import annotations

from math import ceil, isfinite

# One ordinary LOOK sample on this PC gives 0.75 degrees of yaw and 0.40 of
# pitch. With n calls in one game tick the measured multiplier is (n+1)/2.
REFERENCE_SAMPLES_PER_SECOND = 160
YAW_DPS = round(0.75 * REFERENCE_SAMPLES_PER_SECOND)
PITCH_DPS = round(0.40 * REFERENCE_SAMPLES_PER_SECOND)
LOOK_GRID = 100
PROFILE = "pc_look_rate.v2"
LEGACY_PROFILE = "pc_look_rate.v1"
LEGACY_YAW_DPS = 60
LEGACY_PITCH_DPS = 32


def model_calibration(profile: str = PROFILE) -> dict:
    """Units of the training labels and normalized policy outputs."""
    if profile == LEGACY_PROFILE:
        return dict(hz=20, yaw_dps=LEGACY_YAW_DPS, pitch_dps=LEGACY_PITCH_DPS)
    if profile != PROFILE:
        raise ValueError("Unknown camera calibration")
    return dict(hz=20, yaw_dps=YAW_DPS, pitch_dps=PITCH_DPS, look_profile=PROFILE, look_grid=LOOK_GRID)


def archive_profile(archive, *, examples=False) -> str:
    """Unlabelled XYZ demonstrations predate v2. Old weights declare both rates."""
    values = {}
    for key in model_calibration():
        if key in archive:
            value = archive[key]
            if getattr(value, "shape", ()):
                raise ValueError("Camera calibration fields must be scalars")
            values[key] = value.item() if hasattr(value, "item") else value
    if values == model_calibration():
        return PROFILE
    if values == ({} if examples else model_calibration(LEGACY_PROFILE)):
        return LEGACY_PROFILE
    raise ValueError("Missing or inconsistent camera calibration in the archive")


def quantize_look(value: float) -> float:
    """Clamp a prediction and round once to the signed hundredth grid."""
    if isinstance(value, bool) or not isfinite(value):
        raise ValueError("Expected a finite camera rate")
    return round(min(1.0, max(-1.0, float(value))) * LOOK_GRID) / LOOK_GRID


def valid_look(value: float) -> bool:
    return (
        type(value) in (float, int)
        and -1 <= value <= 1
        and abs(round(value * LOOK_GRID) - value * LOOK_GRID) <= 1e-7
    )


def look_profile(hz: int, profile: str = PROFILE) -> dict:
    """Bound both input axes, with one acknowledgement per decision."""
    if type(hz) is not int or not 10 <= hz <= 60:
        raise ValueError("Expected a control rate of 10 to 60 Hz")
    if profile not in (PROFILE, LEGACY_PROFILE):
        raise ValueError("Unknown camera response profile")
    gain = (REFERENCE_SAMPLES_PER_SECOND if profile == PROFILE else 80) / hz
    count = ceil(2 * gain) - 1
    return dict(profile=profile, calls=count, scale=2 * gain / (count + 1), gain=gain)


def recording_gain(header: dict) -> float:
    """Old recordings used one ordinary LOOK per nonzero camera decision."""
    if "look_response" not in header:
        return 1.0
    response = header["look_response"]
    if not isinstance(response, dict):
        raise ValueError("Unknown or inconsistent camera response")
    expected = look_profile(header.get("hz"), response.get("profile"))
    if (
        response != expected
        or type(response["calls"]) is not int
        or any(type(response[k]) not in (int, float) for k in ("scale", "gain"))
    ):
        raise ValueError("Unknown or inconsistent camera response")
    return expected["gain"]
