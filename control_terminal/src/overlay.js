export function getContainedMediaRect(
  containerWidth,
  containerHeight,
  mediaWidth,
  mediaHeight,
) {
  if (![containerWidth, containerHeight, mediaWidth, mediaHeight].every(
    (value) => Number.isFinite(value) && value > 0,
  )) {
    return { left: 0, top: 0, width: 0, height: 0 };
  }

  const containerAspect = containerWidth / containerHeight;
  const mediaAspect = mediaWidth / mediaHeight;
  if (mediaAspect > containerAspect) {
    const width = containerWidth;
    const height = width / mediaAspect;
    return { left: 0, top: (containerHeight - height) / 2, width, height };
  }

  const height = containerHeight;
  const width = height * mediaAspect;
  return { left: (containerWidth - width) / 2, top: 0, width, height };
}

// Centered object-fit: cover: negative offsets describe the clipped edges.
export function getCoveredMediaRect(containerWidth, containerHeight, mediaWidth, mediaHeight) {
  if (![containerWidth, containerHeight, mediaWidth, mediaHeight].every(
    (value) => Number.isFinite(value) && value > 0,
  )) {
    return { left: 0, top: 0, width: 0, height: 0 };
  }
  const scale = Math.max(containerWidth / mediaWidth, containerHeight / mediaHeight);
  const width = mediaWidth * scale;
  const height = mediaHeight * scale;
  return { left: (containerWidth - width) / 2, top: (containerHeight - height) / 2, width, height };
}

export function mapNormalizedBoxToPixels(mediaRect, box, inferenceRegion = null) {
  // Older gateways send square JPEGs without this additive metadata.
  const region = inferenceRegion || { x: 0, y: 0, width: 1, height: 1 };
  if (![region.x, region.y, region.width, region.height].every(Number.isFinite)
    || region.x < 0 || region.y < 0 || region.width <= 0 || region.height <= 0
    || region.x + region.width > 1 || region.y + region.height > 1) {
    return { left: 0, top: 0, width: 0, height: 0 };
  }
  return {
    left: mediaRect.left + (region.x + box.x * region.width) * mediaRect.width,
    top: mediaRect.top + (region.y + box.y * region.height) * mediaRect.height,
    width: box.width * region.width * mediaRect.width,
    height: box.height * region.height * mediaRect.height,
  };
}
