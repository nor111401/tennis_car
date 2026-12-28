// Presentation only: preserve the previous video column width, fit the frame height.
export function getCameraAspect(width, height) {
  return Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0
    ? width / height : 16 / 9;
}

export function observeFullFrameLayout(image, onLayout) {
  const workspace = document.querySelector(".workspace");
  let previousAspect = 16 / 9;
  image.addEventListener("load", () => {
    const aspect = getCameraAspect(image.naturalWidth, image.naturalHeight);
    // Avoid layout changes on every JPEG frame with unchanged dimensions.
    if (aspect !== previousAspect) {
      previousAspect = aspect;
      workspace.style.setProperty("--camera-aspect", String(aspect));
      onLayout();
    }
  });
  new ResizeObserver(onLayout).observe(document.querySelector("#video-stage"));
}
