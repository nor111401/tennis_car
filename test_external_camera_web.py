import threading
import time
import unittest
import urllib.request
import json
from dataclasses import replace
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
import cv2
import numpy as np

from external_camera_web import FramePublisher, handler_for
from rtsp_tennis_camera import StreamSnapshot
from rtsp_tennis_detector import BallDetection


class WebBridgeTests(unittest.TestCase):
    def setUp(self):
        self.sample = StreamSnapshot(frame=np.zeros((1080,1920,3), np.uint8), sequence=9,
            received_at=time.monotonic(), state="实时画面",
            detections=(BallDetection(.2,.3,.1,.1,.8),))
        self.publisher=FramePublisher(SimpleNamespace(snapshot=lambda:self.sample))

    def test_frame_and_boxes_stay_paired(self):
        data=self.publisher.payload()
        self.assertTrue(data["live"])
        self.assertEqual(data["balls"][0]["x"], .2)
        import base64
        frame=cv2.imdecode(np.frombuffer(base64.b64decode(data["jpeg"]),np.uint8),cv2.IMREAD_COLOR)
        self.assertEqual(frame.shape, (540,960,3))
        self.assertEqual(data["sequence"],9)

    def test_stale_or_disconnected_frame_has_no_image_or_boxes(self):
        for change in [dict(received_at=time.monotonic()-5),dict(state="正在连接")]:
            self.sample=replace(self.sample,**change)
            data=self.publisher.payload()
            self.assertFalse(data["live"])
            self.assertIsNone(data["jpeg"])
            self.assertEqual(data["balls"],[])

    def test_http_no_cache_or_credentials(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(self.publisher))
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/frame") as response:
                self.assertEqual(response.headers["Cache-Control"],"no-store")
                data=json.load(response)
                self.assertTrue(data["live"])
                self.assertNotIn("url",data)
        finally:
            server.shutdown()
            server.server_close()
