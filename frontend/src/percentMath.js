// Pure string-based exact decimal percent arithmetic (no BigInt literals; Safari 13+ safe).
export function parseExactDecimal(raw) {
  const text = String(raw ?? '').trim();
  if (!text) return {digits: '0', scale: 0};
  const m = /^\+?(\d+(?:\.\d*)?|\.\d+)(?:e([+-]?\d+))?$/i.exec(text);
  if (!m) return null;
  const [, mantissa, expStr] = m;
  const exp = expStr ? parseInt(expStr, 10) : 0;
  if (!Number.isFinite(exp) || Math.abs(exp) > 100) return null;
  const dot = mantissa.indexOf('.');
  let digits = mantissa.replace('.', '').replace(/^0+/, '') || '0';
  let scale = (dot === -1 ? 0 : mantissa.length - dot - 1) - exp;
  if (scale < 0) {
    digits += '0'.repeat(-scale);
    scale = 0;
  }
  return {digits, scale};
}

function addUnsignedDigitStrings(a, b) {
  let i = a.length - 1, j = b.length - 1, carry = 0, out = '';
  while (i >= 0 || j >= 0 || carry) {
    const s = (i >= 0 ? a.charCodeAt(i--) - 48 : 0) + (j >= 0 ? b.charCodeAt(j--) - 48 : 0) + carry;
    out = String(s % 10) + out;
    carry = s >= 10 ? 1 : 0;
  }
  return out.replace(/^0+/, '') || '0';
}

function subUnsignedDigitStrings(a, b) {
  let i = a.length - 1, j = b.length - 1, borrow = 0, out = '';
  while (i >= 0 || j >= 0) {
    let d = (i >= 0 ? a.charCodeAt(i--) - 48 : 0) - (j >= 0 ? b.charCodeAt(j--) - 48 : 0) - borrow;
    if (d < 0) { d += 10; borrow = 1; } else borrow = 0;
    out = String(d) + out;
  }
  return out.replace(/^0+/, '') || '0';
}

function compareUnsignedDigitStrings(a, b) {
  const x = a.replace(/^0+/, '') || '0', y = b.replace(/^0+/, '') || '0';
  if (x.length !== y.length) return x.length > y.length ? 1 : -1;
  return x === y ? 0 : x > y ? 1 : -1;
}

function formatScaledDigits(digits, scale) {
  if (scale <= 0) return digits;
  const padded = digits.padStart(scale + 1, '0');
  const whole = padded.slice(0, -scale);
  const frac = padded.slice(-scale).replace(/0+$/, '');
  return frac ? whole + '.' + frac : whole;
}

export function exactPercentSummary(components) {
  const parsed = [];
  let maxScale = 0;
  for (const c of components) {
    const p = parseExactDecimal(c.percent);
    if (!p) return null;
    parsed.push(p);
    if (p.scale > maxScale) maxScale = p.scale;
  }
  let sum = '0';
  for (const p of parsed) {
    const aligned = p.digits === '0' ? '0' : p.digits + '0'.repeat(maxScale - p.scale);
    sum = addUnsignedDigitStrings(sum, aligned);
  }
  const target = '100' + '0'.repeat(maxScale);
  const cmp = compareUnsignedDigitStrings(sum, target);
  const diff = cmp === 0 ? '0' : cmp > 0 ? subUnsignedDigitStrings(sum, target) : subUnsignedDigitStrings(target, sum);
  return {
    equals100: cmp === 0,
    over: cmp > 0,
    totalText: formatScaledDigits(sum, maxScale),
    gapText: formatScaledDigits(diff, maxScale),
  };
}
