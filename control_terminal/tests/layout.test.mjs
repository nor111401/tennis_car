import test from "node:test";
import assert from "node:assert/strict";
import { getCameraAspect } from "../src/layout.js";

test("rectangular camera frame keeps its full 4:3 aspect", () => {
  assert.equal(getCameraAspect(640, 480), 4 / 3);
});
test("legacy square camera frame is not stretched or cropped", () => {
  assert.equal(getCameraAspect(640, 640), 1);
});
test("wide camera frames keep their natural aspect", () => {
  assert.equal(getCameraAspect(1280, 720), 16 / 9);
});
test("before decoding and with invalid sizes, default to 16:9", () => {
  for (const args of [[0, 0], [100, 0], [-1, 100], [NaN, 100], [100, Infinity]]) {
    assert.equal(getCameraAspect(...args), 16 / 9);
  }
});
