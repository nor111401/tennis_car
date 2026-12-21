import unittest
from types import SimpleNamespace
import numpy as np

from ground_calibration import homography, image_point, project


class GroundTests(unittest.TestCase):
    points = [(0, 1), (1, 1), (.75, 0), (.25, 0)]

    def test_perspective(self):
        matrix = homography(self.points)
        for p, expected in zip(self.points, [(0,0), (1,0), (1,1), (0,1)]):
            np.testing.assert_allclose(project(matrix, p), expected, atol=1e-6)
        np.testing.assert_allclose(project(matrix, (.5, 1/3)), (.5, .5))
        self.assertIsNone(project(matrix, (.1, .1)))

    def test_invalid(self):
        for order in [(0,1,2,2), (0,2,1,3), (3,2,1,0)]:
            with self.assertRaises(ValueError):
                homography([self.points[i] for i in order])

    def test_black_bars(self):
        self.assertIsNone(image_point(0, 10, (10, 0, 80, 100)))
        self.assertEqual(image_point(50, 50, (10, 0, 80, 100)), (.5, .5))
        self.assertEqual(image_point(100, 100, (0, 40, 200, 120)), (.5, .5))

    def test_panel(self):
        import tkinter as tk
        from ground_calibration import GroundPanel
        from unittest.mock import patch
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        canvas = tk.Canvas(root)
        canvas.pack()
        panel = GroundPanel(root, canvas)
        panel.update((10, 10, 600, 300), [SimpleNamespace(x=.45, y=1/3-.1, width=.1, height=.1)])
        panel.begin()
        for x, y in self.points:
            panel.click(SimpleNamespace(x=10+x*600, y=10+y*300))
        panel.click(SimpleNamespace(x=310, y=110))
        self.assertIn("0.500, 0.500", panel.status.cget("text"))
        with patch("ground_calibration.simpledialog.askstring", return_value="4 6"):
            panel.dimensions()
        self.assertIn("2.000, 3.000", panel.status.cget("text"))
        self.assertTrue(any(canvas.itemcget(i, "text") == "#1 (2.000, 3.000) m"
                            for i in canvas.find_all() if canvas.type(i) == "text"))
        panel.update(None, ())
        self.assertFalse(canvas.find_withtag("ground"))
        panel.undo()
        self.assertIsNone(panel.matrix)
        self.assertEqual(len(panel.points), 3)
