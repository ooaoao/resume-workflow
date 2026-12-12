const mmPerUnit = {mm: 1, cm: 10, in: 25.4, pt: 25.4 / 72, px: 25.4 / 96};
const namedSizes = new Map([['a4', ['210mm', '297mm']], ['letter', ['8.5in', '11in']]]);

function lengthMm(value, allowUnitlessZero = false) {
  const match = /^(\+?(?:\d*\.)?\d+(?:e[+-]?\d+)?)(mm|cm|in|pt|px)?$/i.exec(value);
  if (!match) return NaN;
  const [, number, unit] = match;
  const length = Number(number);
  if (!unit) return allowUnitlessZero && length === 0 ? 0 : NaN;
  return length * mmPerUnit[unit.toLowerCase()];
}

const toPixels = mm => Math.round(mm * 96 / 25.4);

export function pagePixels({width, height}) {
  const w = toPixels(lengthMm(width));
  const h = toPixels(lengthMm(height));
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) {
    throw Error('absolute positive page size required (mm/cm/in/pt/px)');
  }
  return {width: w, height: h};
}

// 从实际HTML的@page读取纸张模型：A4名义尺寸或绝对长度、四边margin(px)、
// 纵向校验。这是html-review纸面/溢出报告的唯一尺寸来源，不是常量假设。
export function pageBox(html) {
  const rule = /@page\s*\{([^}]*)\}/.exec(html);
  if (!rule) throw Error('@page rule required for staged rendering');
  const body = rule[1];
  const size = /\bsize\s*:\s*([^;}]+)/.exec(body);
  if (!size) throw Error('@page size required for staged rendering');
  const spec = size[1].trim();
  const lengths = namedSizes.get(spec.toLowerCase()) ?? spec.split(/\s+/);
  if (lengths.length !== 2) throw Error('absolute two-length page size required');
  const [width, height] = lengths;
  const px = pagePixels({width, height});
  if (px.height <= px.width) throw Error('portrait page required');
  const margin = /\bmargin\s*:\s*([^;}]+)/.exec(body);
  let t, r, b, l;
  if (!margin) { t = r = b = l = 0; }
  else {
    const parts = margin[1].trim().split(/\s+/);
    if (parts.length < 1 || parts.length > 4) throw Error('invalid page margin');
    const v = parts.map(part => toPixels(lengthMm(part, true)));
    if (!v.every(Number.isFinite)) throw Error('absolute page margin required');
    [t, r, b, l] = v.length === 1 ? [v[0], v[0], v[0], v[0]]
      : v.length === 2 ? [v[0], v[1], v[0], v[1]]
      : v.length === 3 ? [v[0], v[1], v[2], v[1]] : v;
  }
  return {px, marginPx: {top: t, right: r, bottom: b, left: l},
          sizeSource: /^A4\b/i.test(spec) ? '@page size A4 (nominal 210mm×297mm)' : '@page size ' + spec};
}
