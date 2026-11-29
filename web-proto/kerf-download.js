import { zipSync, strToU8 } from './lib/fflate.js';
import { arrangeContours, maxKerf, writeDxf } from './kerf-geometry.js';

const materials = [
  { thickness: '10', limit: maxKerf },
  { thickness: '4', limit: 3.99 },
];
const drawingName = thickness => 'Plywood ' + thickness + 'mm.dxf';
const version = new URL(import.meta.url).search;
const formatWidth = new Intl.NumberFormat('ru', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

async function fetchDrawingAsset(name) {
  const url = new URL('./guides/data/7so101-polygon/' + encodeURIComponent(name) + version, import.meta.url);
  const response = await fetch(url);
  if (!response.ok) throw new Error('Не удалось загрузить чертежи. Попробуйте ещё раз.');
  return response;
}

export async function createPlywoodZip(widths, load = fetchDrawingAsset) {
  for (const { thickness, limit } of materials) {
    const width = widths[thickness];
    if (!Number.isFinite(width) || width < 0 || width > limit) {
      throw new Error('Фанера ' + thickness + ' мм. Укажите ширину реза от 0 до ' + formatWidth.format(limit) + ' мм.');
    }
  }
  const data = materials.some(({ thickness }) => widths[thickness] > 0)
    ? await (await load('cut-contours.json')).json() : null;
  const files = {};
  let shifted = 0;
  let relocated = 0;
  for (const { thickness } of materials) {
    const filename = drawingName(thickness);
    if (widths[thickness] === 0) {
      files[filename] = new Uint8Array(await (await load(filename)).arrayBuffer());
      continue;
    }
    try {
      const result = arrangeContours(data[thickness], widths[thickness]);
      files[filename] = strToU8(writeDxf(result.contours));
      shifted += result.shifted;
      relocated += result.relocated;
    } catch (error) {
      throw new Error('Фанера ' + thickness + ' мм. ' + error.message, { cause: error });
    }
  }
  return { zip: zipSync(files), shifted, relocated };
}

export function bindPlywoodDownload(root) {
  root.innerHTML = '<form class="kerf-download" aria-label="Настройка ширины реза">'
    + materials.map(({ thickness, limit }) => '<div class="kerf-control"><label for="kerf-' + thickness + '">Фанера ' + thickness
      + ' мм</label><div class="kerf-value"><input type="text" inputmode="decimal" name="width-' + thickness
      + '" aria-label="Ввести ширину реза для фанеры ' + thickness + ' мм" autocomplete="off" spellcheck="false">'
      + '<span aria-hidden="true">мм</span></div><input type="range" id="kerf-'
      + thickness + '" name="' + thickness + '" min="0" max="' + limit
      + '" step="0.01" value="0" aria-label="Ширина реза для фанеры ' + thickness + ' мм"></div>').join('')
    + '<button type="submit">Скачать ZIP</button><p class="kerf-status" role="status" aria-atomic="true"></p></form>';

  const form = root.querySelector('form');
  const status = form.querySelector('[role="status"]');
  const download = form.querySelector('button');
  const controls = materials.map(({ thickness, limit }) => {
    const slider = form.elements.namedItem(thickness);
    const field = form.elements.namedItem('width-' + thickness);
    const sync = () => {
      field.value = formatWidth.format(slider.valueAsNumber);
      slider.setAttribute('aria-valuetext', field.value + ' мм');
    };
    const readField = () => {
      const value = field.value.trim();
      if (!/^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/.test(value)) return;
      const width = Number(value.replace(',', '.'));
      if (!Number.isFinite(width)) return;
      slider.valueAsNumber = Math.round(Math.min(limit, Math.max(0, width)) * 100) / 100;
      slider.setAttribute('aria-valuetext', formatWidth.format(slider.valueAsNumber) + ' мм');
    };
    const commit = () => {
      readField();
      sync();
      return [thickness, slider.valueAsNumber];
    };
    slider.addEventListener('input', sync);
    field.addEventListener('input', readField);
    field.addEventListener('blur', commit);
    sync();
    return commit;
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    download.disabled = true;
    delete status.dataset.state;
    status.textContent = 'Собираем архив…';
    try {
      const widths = Object.fromEntries(controls.map(commit => commit()));
      const { zip, shifted, relocated } = await createPlywoodZip(widths);
      if (!root.isConnected) return;
      const href = URL.createObjectURL(new Blob([zip], { type: 'application/zip' }));
      const link = document.createElement('a');
      link.href = href;
      link.download = 'SO-101 Polygon DXF.zip';
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(href), 30000);
      status.textContent = relocated
        ? 'Архив готов. Часть треугольников вынесена за стенки. Проверьте габариты раскладки.'
        : shifted ? 'Архив готов. Некоторые детали сдвинуты, чтобы контуры не пересекались.' : 'Архив готов.';
    } catch (error) {
      status.dataset.state = 'error';
      status.textContent = error.message || 'Не удалось подготовить архив.';
    } finally {
      download.disabled = false;
    }
  });
}
