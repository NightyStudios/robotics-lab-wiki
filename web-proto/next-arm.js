const panSpan = { left: .225, right: .32 };
const maxPan = 40;
const panCurve = (maxPan / panSpan.right - maxPan / panSpan.left) / (panSpan.left + panSpan.right);
const panSlope = maxPan / panSpan.left + panSpan.left * panCurve;
const lowerGripTravel = .34;
// Outer edge of the arm base in the unmirrored 768-pixel poster.
const outerBaseEdge = 183 / 768;

function signPose(x, y) {
  const panX = Math.max(-panSpan.left, Math.min(panSpan.right, x));
  const azimuth = panX * (panSlope + panCurve * panX);
  const tiltY = Math.max(-1, Math.min(1, y / .135));
  return {
    azimuth,
    roll: -4 + azimuth / 8 - tiltY * 2,
    yaw: -16 + azimuth * .48,
    pitch: 9 - tiltY * 13,
  };
}

function aimSign(centerX, centerY, halfHeight, perspective) {
  let grip = { x: centerX, y: Math.min(lowerGripTravel, centerY + halfHeight) };
  // Project the sign’s center about its mount using the CSS rotation order.
  for (let pass = 0; pass < 3; pass++) {
    const { roll, yaw, pitch } = signPose(grip.x, grip.y);
    const rotation = new DOMMatrix().rotateSelf(0, yaw, 0).rotateSelf(pitch, 0, 0).rotateSelf(0, 0, roll);
    const projectedDistance = halfHeight / (1 + rotation.m23 * halfHeight / perspective);
    grip = {
      x: centerX + rotation.m21 * projectedDistance,
      y: Math.min(lowerGripTravel, centerY + rotation.m22 * projectedDistance),
    };
  }
  return grip;
}

function advance(axis, elapsed) {
  // A critically damped spring preserves velocity when the pointer changes direction.
  const frequency = 18;
  const distance = axis.position - axis.target;
  const impulse = axis.velocity + frequency * distance;
  const attenuation = Math.exp(-frequency * elapsed);
  axis.position = axis.target + (distance + impulse * elapsed) * attenuation;
  axis.velocity = (axis.velocity - frequency * impulse * elapsed) * attenuation;
  if (Math.abs(axis.position - axis.target) > .0004 || Math.abs(axis.velocity) > .006) return true;
  axis.position = axis.target;
  axis.velocity = 0;
  return false;
}

export function trackNextArm(rig) {
  const zone = rig.parentElement;
  const nav = zone.parentElement;
  const paired = nav.childElementCount > 1;
  const direction = rig.hasAttribute('data-mirrored') ? -1 : 1;
  const canvas = rig.querySelector('canvas');
  const sign = rig.querySelector('a');
  const media = matchMedia('(min-width: 48rem) and (hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)');
  const events = new AbortController();
  const { signal } = events;
  const x = { position: 0, target: 0, velocity: 0 };
  const y = { position: 0, target: 0, velocity: 0 };
  let scene;
  let loading = false;
  let nearby = false;
  let pointer;
  let needsTarget = false;
  let frame = 0;
  let lastTime = 0;
  let width = 0;
  let height = 0;
  let viewport;

  function animate(time) {
    frame = 0;
    if (needsTarget && pointer) {
      needsTarget = false;
      const bounds = rig.getBoundingClientRect();
      width = bounds.width;
      height = bounds.height;
      if (!width || !height) return;
      viewport = {
        left: canvas.offsetLeft, top: canvas.offsetTop,
        width: canvas.clientWidth, height: canvas.clientHeight,
      };
      const rest = scene.restMount(width, height);
      const localX = pointer.clientX - bounds.left;
      const centerX = ((direction < 0 ? width - localX : localX) - rest.x) / width;
      const centerY = (pointer.clientY - bounds.top - rest.y) / width;
      const halfHeight = sign.offsetHeight / (2 * width);
      const perspective = 32 * parseFloat(getComputedStyle(document.documentElement).fontSize) / width;
      const target = aimSign(centerX, centerY, halfHeight, perspective);
      x.target = target.x;
      y.target = target.y;
    }
    if (!width || !height) return;

    const elapsed = Math.min(.05, lastTime ? (time - lastTime) / 1000 : 1 / 60);
    const movingX = advance(x, elapsed);
    const movingY = advance(y, elapsed);
    const moving = movingX || movingY;
    lastTime = moving ? time : 0;
    if (!moving && !pointer) {
      reset();
      return;
    }

    const { azimuth, roll, yaw, pitch } = signPose(x.position, y.position);
    const mount = scene.draw(x.position * width, y.position * width, width, height, azimuth, viewport);
    rig.style.setProperty('--sign-x', `${direction < 0 ? width - mount.x : mount.x}px`);
    rig.style.setProperty('--sign-y', `${mount.y}px`);
    rig.style.setProperty('--sign-roll', `${roll * direction}deg`);
    rig.style.setProperty('--sign-yaw', `${yaw * direction}deg`);
    rig.style.setProperty('--sign-pitch', `${pitch}deg`);
    rig.toggleAttribute('data-live', true);
    if (moving) schedule();
  }

  function schedule() {
    if (!frame && scene && media.matches) frame = requestAnimationFrame(animate);
  }

  function reset() {
    cancelAnimationFrame(frame);
    frame = lastTime = width = height = 0;
    pointer = undefined;
    needsTarget = false;
    x.position = x.target = x.velocity = 0;
    y.position = y.target = y.velocity = 0;
    rig.removeAttribute('data-live');
    for (const property of ['--sign-x', '--sign-y', '--sign-roll', '--sign-yaw', '--sign-pitch']) {
      rig.style.removeProperty(property);
    }
  }

  async function load() {
    if (loading || !media.matches) return;
    loading = true;
    try {
      const { createArmScene } = await import('./arm-scene.js');
      if (signal.aborted) return;
      const ready = await createArmScene(canvas);
      if (signal.aborted) {
        ready?.dispose();
        return;
      }
      scene = ready;
      retarget();
    } catch {
      reset();
    }
  }

  function follow(event) {
    if (!media.matches || event.pointerType === 'touch' || sign.matches(':focus-visible')) return;
    const { clientX, clientY } = event;
    pointer = { clientX, clientY };
    if (scene) retarget();
    else void load();
  }

  function retarget() {
    if (!pointer) return;
    const { left, right, top, bottom } = zone.getBoundingClientRect();
    let start = left;
    let end = right;
    if (paired) {
      const bounds = rig.getBoundingClientRect();
      const baseOffset = bounds.width * outerBaseEdge;
      if (direction < 0) end = bounds.right - baseOffset;
      else start = bounds.left + baseOffset;
    }
    if (pointer.clientX < start || pointer.clientX >= end || pointer.clientY < top || pointer.clientY >= bottom) {
      release();
      return;
    }
    needsTarget = true;
    schedule();
  }

  function release() {
    pointer = undefined;
    needsTarget = false;
    x.target = y.target = 0;
    if (width) schedule();
  }

  const observer = new IntersectionObserver(([entry]) => {
    nearby = entry.isIntersecting;
    if (nearby) void load();
  }, { rootMargin: '320px' });
  observer.observe(zone);
  nav.addEventListener('pointerenter', follow, { passive: true, signal });
  nav.addEventListener('pointermove', follow, { passive: true, signal });
  nav.addEventListener('pointerleave', release, { passive: true, signal });
  sign.addEventListener('focus', () => {
    if (sign.matches(':focus-visible')) reset();
  }, { signal });
  canvas.addEventListener('webglcontextlost', () => {
    reset();
    scene = undefined;
  }, { signal });
  media.addEventListener('change', () => {
    reset();
    if (nearby) void load();
  }, { signal });
  window.addEventListener('scroll', retarget, { passive: true, signal });
  window.addEventListener('resize', () => {
    if (pointer) retarget();
    else reset();
  }, { signal });

  return () => {
    events.abort();
    observer.disconnect();
    cancelAnimationFrame(frame);
    scene?.dispose();
  };
}
