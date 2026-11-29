import './lib/clipper.js';

const { Clipper, ClipperOffset, ClipType, EndType, JoinType, PolyFillType, PolyType } = globalThis.ClipperLib;
const units = 100000;
const clearance = 0.05 * units;

export const maxKerf = 5;
const scaled = value => Math.round(value * units);
const mm = value => Number((value / units).toFixed(5));

function bounds(path) {
  return Clipper.GetBounds([path]);
}

function offsetPaths(paths, delta) {
  const result = [];
  const operation = new ClipperOffset(12);
  operation.AddPaths(paths, JoinType.jtMiter, EndType.etClosedPolygon);
  operation.Execute(result, delta);
  return result;
}

function clippingHasArea(subject, other, type) {
  const clipping = new Clipper();
  clipping.AddPaths(subject, PolyType.ptSubject, true);
  clipping.AddPaths(other, PolyType.ptClip, true);
  const result = [];
  clipping.Execute(type, result, PolyFillType.pftNonZero, PolyFillType.pftNonZero);
  return result.some(path => Math.abs(Clipper.Area(path)) > 0);
}

function circlePath([x, y, radius]) {
  const count = Math.ceil(Math.PI / Math.acos(1 - scaled(0.002) / radius));
  const vertices = Math.max(12, count);
  return Array.from({ length: vertices }, (_, index) => ({
    X: Math.round(x + radius * Math.cos(2 * Math.PI * index / vertices)),
    Y: Math.round(y + radius * Math.sin(2 * Math.PI * index / vertices)),
  }));
}

function compensate(contour, delta) {
  if (contour.circle) {
    const [x, y, radius] = contour.circle.map(scaled);
    const circle = [x, y, radius + delta];
    if (circle[2] <= 0) throw new Error('Ширина реза слишком велика для одного из отверстий.');
    return { id: contour.id, circle, path: circlePath(circle) };
  }
  const source = contour.points.map(([x, y]) => ({ X: scaled(x), Y: scaled(y) }));
  if (!Clipper.Orientation(source)) source.reverse();
  const paths = offsetPaths([source], delta);
  if (paths.length !== 1 || !Clipper.Orientation(paths[0])) {
    throw new Error('При такой ширине реза один из пазов исчезает или распадается. Уменьшите значение.');
  }
  return { id: contour.id, path: paths[0] };
}

function movePath(path, x, y) {
  return path.map(({ X, Y }) => ({ X: X + x, Y: Y + y }));
}

function moveContour(contour, x, y) {
  const { circle } = contour;
  return {
    id: contour.id,
    path: movePath(contour.path, x, y),
    ...(circle && { circle: [circle[0] + x, circle[1] + y, circle[2]] }),
  };
}

function makePart(part, delta) {
  const outline = compensate(part.outline, delta);
  const holes = part.holes.map(hole => compensate(hole, -delta));
  const checkedHoles = [];
  for (const hole of holes) {
    const expandedHole = offsetPaths([hole.path], clearance);
    if (clippingHasArea(expandedHole, [outline.path], ClipType.ctDifference)
      || clippingHasArea(expandedHole, checkedHoles, ClipType.ctIntersection)) {
      throw new Error('После смещения контуры одной детали пересекаются. Уменьшите ширину реза.');
    }
    checkedHoles.push(hole.path);
  }
  const solid = [outline.path, ...holes.map(hole => hole.path.slice().reverse())];
  return {
    ...part, outline, holes, limits: bounds(outline.path),
    solid, envelope: offsetPaths([outline.path], clearance),
    clearance: offsetPaths(solid, clearance),
  };
}

function place(part, x, y) {
  const { left, right, top, bottom } = part.limits;
  return {
    x, y, limits: { left: left + x, right: right + x, top: top + y, bottom: bottom + y },
    solid: part.solid.map(path => movePath(path, x, y)),
    outline: moveContour(part.outline, x, y),
    holes: part.holes.map(hole => moveContour(hole, x, y)),
  };
}

function overlaps(candidate, placed) {
  for (const other of placed) {
    if (candidate.limits.right + clearance < other.limits.left
      || other.limits.right + clearance < candidate.limits.left
      || candidate.limits.bottom + clearance < other.limits.top
      || other.limits.bottom + clearance < candidate.limits.top) continue;
    if (clippingHasArea(candidate.clearance, other.solid, ClipType.ctIntersection)) return true;
  }
  return false;
}

function candidateAt(part, x, y) {
  const candidate = place(part, x, y);
  candidate.clearance = part.clearance.map(path => movePath(path, x, y));
  return candidate;
}

function nestWithin(part, parent, placed) {
  const holeBounds = bounds(parent.hole.path);
  const minX = holeBounds.left + clearance - part.limits.left;
  const maxX = holeBounds.right - clearance - part.limits.right;
  const minY = holeBounds.top + clearance - part.limits.top;
  const maxY = holeBounds.bottom - clearance - part.limits.bottom;
  if (minX > maxX || minY > maxY) return null;

  const nearestX = Math.max(minX, Math.min(maxX, parent.x));
  const nearestY = Math.max(minY, Math.min(maxY, parent.y));
  const candidates = [[nearestX, nearestY]];
  for (let distance = 1; distance <= 12; distance += 1) {
    const d = distance * units;
    for (const [x, y] of [[d, 0], [-d, 0], [0, d], [0, -d], [d, d], [d, -d], [-d, d], [-d, -d]]) {
      candidates.push([nearestX + x, nearestY + y]);
    }
  }
  for (let row = 0; row <= 4; row += 1) {
    for (let col = 0; col <= 4; col += 1) {
      candidates.push([Math.round(minX + (maxX - minX) * col / 4), Math.round(minY + (maxY - minY) * row / 4)]);
    }
  }

  candidates.sort(([ax, ay], [bx, by]) => Math.hypot(ax - parent.x, ay - parent.y) - Math.hypot(bx - parent.x, by - parent.y));
  for (const [x, y] of candidates) {
    if (x < minX || x > maxX || y < minY || y > maxY) continue;
    const envelope = part.envelope.map(path => movePath(path, x, y));
    if (clippingHasArea(envelope, [parent.hole.path], ClipType.ctDifference)) continue;
    const candidate = candidateAt(part, x, y);
    if (!overlaps(candidate, placed)) return candidate;
  }
  return null;
}

export function arrangeContours(profiles, kerf) {
  if (!Number.isFinite(kerf) || kerf <= 0 || kerf > maxKerf) {
    throw new Error('Укажите ширину реза в пределах от 0 до 5 мм.');
  }

  const parts = profiles.map(part => makePart(part, scaled(kerf / 2)));
  const placed = [];
  const parents = new Map();
  let shifted = 0;
  let relocated = 0;

  for (const part of parts) {
    const parent = parents.get(part.inside);
    let candidate = parent ? nestWithin(part, parent, placed) : candidateAt(part, 0, 0);
    if (!candidate || overlaps(candidate, placed)) {
      const positions = parent
        ? [Math.max(...placed.map(other => other.limits.right))]
        : placed.map(other => other.limits.right).sort((left, right) => left - right);
      for (const right of positions) {
        const x = Math.max(parent?.x ?? 0, right - part.limits.left + units * 2);
        const next = candidateAt(part, x, parent?.y ?? 0);
        if (overlaps(next, placed)) continue;
        candidate = next;
        if (parent) relocated += 1;
        break;
      }
    }
    if (!candidate || overlaps(candidate, placed)) {
      throw new Error('Не удалось разнести контуры. Попробуйте уменьшить ширину реза.');
    }
    if (candidate.x !== (parent?.x ?? 0) || candidate.y !== (parent?.y ?? 0)) shifted += 1;
    placed.push(candidate);
    for (const hole of candidate.holes) parents.set(hole.id, { hole, x: candidate.x, y: candidate.y });
  }

  const contours = placed.reverse().flatMap(part => [...part.holes, part.outline]);
  return { contours, shifted, relocated };
}

export function writeDxf(contours) {
  const records = ['0', 'SECTION', '2', 'HEADER', '9', '$ACADVER', '1', 'AC1015', '9', '$INSUNITS', '70', '4',
    '9', '$MEASUREMENT', '70', '1', '0', 'ENDSEC', '0', 'SECTION', '2', 'ENTITIES'];
  for (const contour of contours) {
    const handle = (256 + records.length).toString(16).toUpperCase();
    records.push('0', contour.circle ? 'CIRCLE' : 'LWPOLYLINE', '5', handle, '100', 'AcDbEntity', '8', '0');
    if (contour.circle) {
      const [x, y, radius] = contour.circle.map(mm);
      records.push('100', 'AcDbCircle', '10', x, '20', y, '30', '0', '40', radius);
    } else {
      records.push('100', 'AcDbPolyline', '90', contour.path.length, '70', '1');
      for (const point of contour.path) records.push('10', mm(point.X), '20', mm(point.Y));
    }
  }
  records.push('0', 'ENDSEC', '0', 'EOF', '');
  return records.join('\r\n');
}
