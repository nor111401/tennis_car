import assert from "node:assert/strict";
import test from "node:test";

import {
  getContainedMediaRect,
  getCoveredMediaRect,
  mapNormalizedBoxToPixels,
} from "../src/overlay.js";

test("maps a square camera frame inside a 4:3 stage", () => {
  const media = getContainedMediaRect(580, 435, 640, 640);
  assert.deepEqual(media, { left: 72.5, top: 0, width: 435, height: 435 });

  const box = mapNormalizedBoxToPixels(media, {
    x: 0.4,
    y: 0.3,
    width: 0.2,
    height: 0.1,
  });
  assert.deepEqual(box, {
    left: 246.5,
    top: 130.5,
    width: 87,
    height: 43.5,
  });
});

test("maps a wide media frame with vertical letterboxing", () => {
  const media = getContainedMediaRect(580, 435, 16, 9);
  assert.equal(media.left, 0);
  assert.equal(media.width, 580);
  assert.equal(media.height, 326.25);
  assert.equal(media.top, 54.375);
});

test("maps square inference into full 4:3 camera video", () => {
  const media = getContainedMediaRect(640, 480, 640, 480);
  const region = { x: .125, y: 0, width: .75, height: 1 };
  assert.deepEqual(mapNormalizedBoxToPixels(media,
    { x: .25, y: .25, width: .25, height: .125 }, region),
  { left: 200, top: 120, width: 120, height: 60 });
  const edge = mapNormalizedBoxToPixels(media,
    { x: 0, y: 0, width: 1, height: 1 }, region);
  assert.deepEqual(edge, { left: 80, top: 0, width: 480, height: 480 });
});

test("maps portrait inference with container letterboxing", () => {
  const media = getContainedMediaRect(640, 480, 480, 640);
  assert.deepEqual(mapNormalizedBoxToPixels(media,
    { x: 0, y: 0, width: 1, height: 1 },
    { x: 0, y: .125, width: 1, height: .75 }),
  { left: 140, top: 60, width: 360, height: 360 });
});

test("rejects invalid inference regions", () => {
  const media = getContainedMediaRect(640, 480, 640, 480);
  const box = { x: 0, y: 0, width: 1, height: 1 };
  for (const region of [
    { x: NaN, y: 0, width: .75, height: 1 },
    { x: 0, y: 0, width: 0, height: 1 },
    { x: .5, y: 0, width: .75, height: 1 },
  ]) {
    assert.equal(mapNormalizedBoxToPixels(media, box, region).width, 0);
  }
});

test("cover fills a tall stage and maps central inference after horizontal clipping", () => {
  const media = getCoveredMediaRect(360, 360, 640, 480);
  assert.deepEqual(media, { left: -60, top: 0, width: 480, height: 360 });
  assert.deepEqual(mapNormalizedBoxToPixels(media,
    { x: .5, y: .25, width: .125, height: .125 },
    { x: .125, y: 0, width: .75, height: 1 }),
  { left: 180, top: 90, width: 45, height: 45 });
});

test("cover fills a wide stage and maps legacy square frames after vertical clipping", () => {
  const media = getCoveredMediaRect(600, 300, 640, 640);
  assert.deepEqual(media, { left: 0, top: -150, width: 600, height: 600 });
  assert.deepEqual(mapNormalizedBoxToPixels(media, { x: .25, y: .4, width: .1, height: .1 }),
    { left: 150, top: 90, width: 60, height: 60 });
});

test("cover preserves matching ratios and rejects invalid sizes", () => {
  assert.deepEqual(getCoveredMediaRect(640, 480, 640, 480),
    { left: 0, top: 0, width: 640, height: 480 });
  for (const invalid of [0, -1, NaN, Infinity]) {
    for (let index = 0; index < 4; index += 1) {
      const sizes = [640, 480, 640, 480];
      sizes[index] = invalid;
      assert.deepEqual(getCoveredMediaRect(...sizes), { left: 0, top: 0, width: 0, height: 0 });
    }
  }
});
