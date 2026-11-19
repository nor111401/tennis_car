"""Full-camera video layout, independent of square inference/control geometry."""

from __future__ import annotations


def camera_video_layout(width: int, height: int, max_size: int = 640) -> dict:
    if min(width, height, max_size) <= 0:
        raise ValueError("video dimensions must be positive")
    scale = min(1.0, max_size / max(width, height))
    output_width = max(1, round(width * scale))
    output_height = max(1, round(height * scale))
    side = min(output_width, output_height)
    # Match center_crop_square's integer crop, including odd dimensions after zoom.
    source_side = min(width, height)
    left = round(((width - source_side) // 2) * scale)
    top = round(((height - source_side) // 2) * scale)
    left = min(left, output_width - side)
    top = min(top, output_height - side)
    return {
        "width": output_width,
        "height": output_height,
        "left": left,
        "top": top,
        "side": side,
        "region": {
            "x": left / output_width,
            "y": top / output_height,
            "width": side / output_width,
            "height": side / output_height,
        },
    }


def compose_camera_video(full_rgb, annotated_square_bgr, cv2, layout: dict):
    """Keep camera margins and the existing, same-frame square annotations.

    Only called for published video frames; inference and motor observations
    continue to use the original square. No camera pixels are stretched.
    """
    display = cv2.resize(
        cv2.cvtColor(full_rgb, cv2.COLOR_RGB2BGR),
        (layout["width"], layout["height"]),
        interpolation=cv2.INTER_AREA,
    )
    square = cv2.resize(
        annotated_square_bgr,
        (layout["side"], layout["side"]),
        interpolation=cv2.INTER_AREA,
    )
    x, y, side = layout["left"], layout["top"], layout["side"]
    display[y:y + side, x:x + side] = square
    return display
