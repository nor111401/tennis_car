"""CSI camera configuration shared by live recognition and training capture."""

CAMERA_WIDTH = 1280
CAMERA_HEIGHT = 720
CAMERA_FPS = 30
CAMERA_SHARPNESS = 2.0


def open_csi_camera():
    from picamera2 import Picamera2

    # Picamera2 expects an index into this sorted list, not its internal Num.
    cameras = Picamera2.global_camera_info()
    csi = [(index, info) for index, info in enumerate(cameras) if "/usb" not in info["Id"]]
    for index, info in csi:
        if info.get("Model", "").lower().startswith("imx708"):
            return Picamera2(index)
    if csi:
        return Picamera2(csi[0][0])
    raise RuntimeError("系统未检测到 CSI 摄像头，请检查 IMX708 连接")


def capture_frame(camera):
    try:
        return camera.capture_array(wait=2.0)
    except TimeoutError as exc:
        raise TimeoutError("no CSI frame for 2 seconds") from exc


def configure_camera(camera, width=CAMERA_WIDTH, height=CAMERA_HEIGHT, fps=CAMERA_FPS):
    controls = {"FrameRate": fps, "Sharpness": CAMERA_SHARPNESS}
    if "AfMode" in camera.camera_controls:
        from libcamera import controls as camera_controls

        controls["AfMode"] = camera_controls.AfModeEnum.Continuous

    options = {}
    # The smaller IMX708 high-speed mode crops both axes. Binning retains the field of view.
    if (camera.camera_properties["Model"].lower().startswith("imx708")
            and width <= 2304 and height <= 1296 and fps <= 56):
        options["sensor"] = {"output_size": (2304, 1296), "bit_depth": 10}

    camera.configure(camera.create_video_configuration(
        main={"size": (width, height), "format": "RGB888"},
        controls=controls,
        buffer_count=4,
        **options,
    ))
