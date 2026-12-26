/* caddis: one mechanical character, three modes, one set of plates.
   Own small 3D engine: WebGL2 when the browser has it, a software drawing path when it has not.
   Caddis.mount(element, {mode, theme, calm, idle, fit}) -> {setMode, setTheme, setCalm, play, seek, destroy} */
(function (root) {
'use strict';
const PI = Math.PI, RAD = PI / 180, sin = Math.sin, cos = Math.cos, exp = Math.exp, hyp = Math.hypot;
const clamp = (x, a = 0, b = 1) => x < a ? a : x > b ? b : x, mix = (a, b, t) => a + (b - a) * t;
const smooth = (a, b, x) => { x = clamp((x - a) / (b - a)); return x * x * (3 - 2 * x); };
const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
/* ---------- matrices: 3 rows of 4, row major ---------- */
const I = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0];
function mul(a, b) {
  const o = new Array(12);
  for (let r = 0; r < 12; r += 4) {
    const x = a[r], y = a[r + 1], z = a[r + 2];
    o[r] = x * b[0] + y * b[4] + z * b[8]; o[r + 1] = x * b[1] + y * b[5] + z * b[9];
    o[r + 2] = x * b[2] + y * b[6] + z * b[10]; o[r + 3] = x * b[3] + y * b[7] + z * b[11] + a[r + 3];
  } return o;
}
const M = (...m) => m.reduce(mul);
const Tr = (x, y, z) => [1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, z];
const Sc = (x, y, z) => [x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0];
const RX = a => { const c = cos(a), s = sin(a); return [1, 0, 0, 0, 0, c, -s, 0, 0, s, c, 0]; };
const RY = a => { const c = cos(a), s = sin(a); return [c, 0, s, 0, 0, 1, 0, 0, -s, 0, c, 0]; };
const RZ = a => { const c = cos(a), s = sin(a); return [c, -s, 0, 0, s, c, 0, 0, 0, 0, 1, 0]; };
const pt = (m, p) => [m[0] * p[0] + m[1] * p[1] + m[2] * p[2] + m[3], m[4] * p[0] + m[5] * p[1] + m[6] * p[2] + m[7], m[8] * p[0] + m[9] * p[1] + m[10] * p[2] + m[11]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]], add = (a, b, k = 1) => [a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const nrm = a => { const l = hyp(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
const lerp3 = (a, b, t) => [mix(a[0], b[0], t), mix(a[1], b[1], t), mix(a[2], b[2], t)];
const basis = (o, x, y, z) => [x[0], y[0], z[0], o[0], x[1], y[1], z[1], o[1], x[2], y[2], z[2], o[2]];
/* x axis from a to b, y as close to "up" as possible */
function aim(a, b, up) { const x = nrm(sub(b, a)), z = nrm(cross(x, up)), y = cross(z, x); return basis(a, x, y, z); }
function quat(m) {
  const t = m[0] + m[5] + m[10]; let q;
  if (t > 0) { const s = Math.sqrt(t + 1) * 2; q = [(m[9] - m[6]) / s, (m[2] - m[8]) / s, (m[4] - m[1]) / s, s / 4]; }
  else if (m[0] > m[5] && m[0] > m[10]) { const s = Math.sqrt(1 + m[0] - m[5] - m[10]) * 2; q = [s / 4, (m[1] + m[4]) / s, (m[2] + m[8]) / s, (m[9] - m[6]) / s]; }
  else if (m[5] > m[10]) { const s = Math.sqrt(1 + m[5] - m[0] - m[10]) * 2; q = [(m[1] + m[4]) / s, s / 4, (m[6] + m[9]) / s, (m[2] - m[8]) / s]; }
  else { const s = Math.sqrt(1 + m[10] - m[0] - m[5]) * 2; q = [(m[2] + m[8]) / s, (m[6] + m[9]) / s, s / 4, (m[4] - m[1]) / s]; }
  return q;
}
function blend(a, b, t, bow) { // rigid blend of two places, with a bow outward
  if (t <= 0) return a; if (t >= 1 && !bow) return b;
  let p = quat(a), q = quat(b), d = p[0] * q[0] + p[1] * q[1] + p[2] * q[2] + p[3] * q[3];
  if (d < 0) { q = q.map(v => -v); d = -d; }
  const w = Math.acos(clamp(d, -1, 1)), s = sin(w), u = s < 1e-4 ? 1 - t : sin((1 - t) * w) / s, v = s < 1e-4 ? t : sin(t * w) / s;
  const [x, y, z, k] = p.map((c, i) => c * u + q[i] * v);
  const o = [mix(a[3], b[3], t), mix(a[7], b[7], t), mix(a[11], b[11], t)];
  if (bow) { o[0] += bow[0]; o[1] += bow[1]; o[2] += bow[2]; }
  return [1 - 2 * (y * y + z * z), 2 * (x * y - z * k), 2 * (x * z + y * k), o[0], 2 * (x * y + z * k), 1 - 2 * (x * x + z * z), 2 * (y * z - x * k), o[1], 2 * (x * z - y * k), 2 * (y * z + x * k), 1 - 2 * (x * x + y * y), o[2]];
}
/* ---------- the case: six plates that curl into a C ---------- */
const BRAND = ['#FC4E23', '#FDAD01', '#91D202', '#00CAD5', '#0D42FC', '#8730FB'];
const LIT = BRAND.map(hex).map((c, i) => c.map(v => mix(v, 1, [0.06, 0.04, 0.04, 0.06, 0.24, 0.22][i])));
const K = { s: [1, 0.98, 0.93, 0.87, 0.8, 0.71], a: 25.6 * RAD, v: 0.27, h: 1, w: 0.62, km: 0.52, sw: 0.17, flare: 1.0 };
const TA = Math.tan(K.a);
const sweep = y => y > K.km ? K.sw * (y - K.km) / (1 - K.km) : 0;           // y in units of plate height
const xF = (i, y) => K.s[i] * (TA * y - sweep(y)), xR = (i, y) => K.s[i] * (-K.v - TA * y * K.flare - sweep(y));
const SEC = [[1, 0.035], [0.9, 0.5 * K.w], [K.km, K.w], [0.03, 0.76 * K.w]]; // half cross section (y, z)
const chordOf = k => hyp(SEC[k + 1][0] - SEC[k][0], SEC[k + 1][1] - SEC[k][1]);
const angOf = k => Math.atan2(SEC[k][0] - SEC[k + 1][0], SEC[k + 1][1] - SEC[k][1]);
/* ---------- mesh ---------- */
const MAT = { // colour, gloss
  steel: [[0.47, 0.53, 0.62], 0.6], pale: [[0.53, 0.60, 0.70], 0.66], graph: [[0.235, 0.27, 0.33], 0.6], dark: [[0.13, 0.15, 0.185], 0.5],
  edge: [[0.92, 0.95, 1.0], 0.8], gedge: [[0.52, 0.58, 0.66], 0.75], black: [[0.05, 0.06, 0.075], 0.7]
};
let MODEL = null;
function buildModel() {
  const V = [], bones = {}, strips = []; let nb = 0;
  const bone = n => (bones[n] = nb++);
  const push = (b, p, n, m, ao, em, e) => { V.push(p[0], p[1], p[2], n[0], n[1], n[2], m[0][0], m[0][1], m[0][2], m[1], em, ao, e, b); };
  function face(b, P, m, ao, puff) {
    let n = [0, 0, 0]; for (let i = 0; i < P.length; i++) { const p = P[i], q = P[(i + 1) % P.length]; n[0] += (p[1] - q[1]) * (p[2] + q[2]); n[1] += (p[2] - q[2]) * (p[0] + q[0]); n[2] += (p[0] - q[0]) * (p[1] + q[1]); }
    if (hyp(...n) < 1e-9) return; n = nrm(n);
    const c = P.reduce((s, p) => add(s, p), [0, 0, 0]).map(v => v / P.length), N = P.map(p => puff ? nrm(add(n, nrm(sub(p, c)), puff)) : n);
    for (let i = 1; i < P.length - 1; i++) [0, i, i + 1].forEach(j => push(b, P[j], N[j], m, ao, 0, 0));
  }
  const inset = (P, d) => { // convex polygon, counter clockwise
    const n = P.length, E = P.map((p, i) => { const q = P[(i + 1) % n], l = hyp(q[0] - p[0], q[1] - p[1]) || 1, nx = -(q[1] - p[1]) / l, ny = (q[0] - p[0]) / l; return [p[0] + nx * d, p[1] + ny * d, q[0] - p[0], q[1] - p[1]]; });
    return P.map((_, i) => { const a = E[(i + n - 1) % n], b = E[i], D = a[2] * b[3] - a[3] * b[2]; if (Math.abs(D) < 1e-9) return [b[0], b[1]]; const t = ((b[0] - a[0]) * b[3] - (b[1] - a[1]) * b[2]) / D; return [a[0] + a[2] * t, a[1] + a[3] * t]; });
  };
  const flip = m => m[0] * (m[5] * m[10] - m[6] * m[9]) - m[1] * (m[4] * m[10] - m[6] * m[8]) + m[2] * (m[4] * m[9] - m[5] * m[8]) < 0;
  function loft(b, X, rings, mats, aos, capA, capB, puff) {
    const f = flip(X), R = rings.map(r => r.map(p => pt(X, p))), o = P => f ? P.slice().reverse() : P;
    for (let k = 0; k < R.length - 1; k++) for (let j = 0; j < R[k].length; j++) { const l = (j + 1) % R[k].length; face(b, o([R[k][j], R[k][l], R[k + 1][l], R[k + 1][j]]), mats[k], aos[k], 0); }
    if (capA) face(b, o(R[0].slice().reverse()), capA, capA === MAT.dark ? 0.6 : 0.95, 0.1);
    if (capB) face(b, o(R[R.length - 1]), capB, 1, puff);
  }
  /* an armour plate: chamfered edge, a cut groove, a raised centre */
  function slab(b, X, P, o = {}) {
    const t = o.t || 0.07, c = o.c || 0.028, m = o.m || MAT.steel, e = o.e || MAT.edge, z = (Q, n) => Q.map(p => [p[0], p[1], n]);
    const r = [z(inset(P, c * 0.7), -t), z(P, -t + c * 0.7), z(P, -c), z(inset(P, c), 0)], ms = [MAT.dark, o.side || MAT.dark, e], ao = [0.4, 0.62, 1];
    if (o.g) { const g = c + o.g, w = o.gw || 0.03; r.push(z(inset(P, g), 0), z(inset(P, g + w * 0.45), -w * 0.9), z(inset(P, g + w), o.lift || 0)); ms.push(m, MAT.black, e); ao.push(1, 0.45, 0.8); }
    loft(b, X, r, ms, ao, o.back || MAT.dark, o.m2 || m, o.puff === undefined ? 0.2 : o.puff);
  }
  function strip(b, X, p, q, w, ci, o = {}) { // a light channel
    const d = [q[0] - p[0], q[1] - p[1]], l = hyp(d[0], d[1]), n = [-d[1] / l * w / 2, d[0] / l * w / 2], z = o.z === undefined ? 0.007 : o.z, col = [typeof ci === 'number' ? LIT[ci] : ci, 0.5];
    const Q = [[p[0] - n[0], p[1] - n[1], z], [q[0] - n[0], q[1] - n[1], z], [q[0] + n[0], q[1] + n[1], z], [p[0] + n[0], p[1] + n[1], z]].map(v => pt(X, v)), e = [0, 1, 1, 0], N = nrm(cross(sub(Q[1], Q[0]), sub(Q[3], Q[0])));
    (flip(X) ? [0, 2, 1, 0, 3, 2] : [0, 1, 2, 0, 2, 3]).forEach(j => push(b, Q[j], N, col, 1, 1, mix(o.e0 || 0, o.e1 === undefined ? 1 : o.e1, e[j])));
    strips.push({ b, p: pt(X, [p[0], p[1], z]), q: pt(X, [q[0], q[1], z]), c: col[0], w, n: flip(X) ? N.map(v => -v) : N, k: o.k === undefined ? 1 : o.k });
  }
  const ngon = (n, r, a0 = 0, sx = 1, sy = 1) => Array.from({ length: n }, (_, i) => { const a = a0 + i / n * 2 * PI; return [cos(a) * r * sx, sin(a) * r * sy]; });
  /* tube along x: list of [x, ry, rz, yOffset] with n sides */
  function tube(b, X, n, L, mats, aos, a0 = PI / n, puff = 0) {
    loft(b, X, L.map(([x, ry, rz, oy = 0]) => Array.from({ length: n }, (_, i) => { const a = a0 + i / n * 2 * PI; return [x, oy + cos(a) * ry, sin(a) * rz]; })), mats, aos || mats.map(() => 1), MAT.dark, mats[mats.length - 1], puff);
  }
  /* a round body: profile [x, ry, rz] turned around x, smooth to the light; o.a = part of the turn */
  function round(b, X, L, n, mats, o = {}) {
    const [a0, a1] = o.a || [0, 2 * PI], f = flip(X), O = pt(X, [0, 0, 0]);
    const V = L.map(([x, ry, rz = ry], k) => { const p = L[Math.max(0, k - 1)], q = L[Math.min(L.length - 1, k + 1)], dx = q[0] - p[0], dr = q[1] - p[1]; return Array.from({ length: n + 1 }, (_, i) => { const a = a0 + (a1 - a0) * i / n, c = cos(a), s = sin(a); return [pt(X, [x, c * ry, s * rz]), nrm(sub(pt(X, nrm([-dr, dx * c, dx * s])), O))]; }); });
    for (let k = 0; k < L.length - 1; k++) for (let j = 0; j < n; j++) { const q = [V[k][j], V[k][j + 1], V[k + 1][j + 1], V[k + 1][j]]; (f ? [0, 2, 1, 0, 3, 2] : [0, 1, 2, 0, 2, 3]).forEach(i => push(b, q[i][0], q[i][1], mats[k] || mats[0], o.ao || 1, o.em || 0, 0.5)); }
  }
  const AZ = basis([0, 0, 0], [0, 0, 1], [0, 1, 0], [-1, 0, 0]), AY = basis([0, 0, 0], [0, 1, 0], [1, 0, 0], [0, 0, -1]);
  const cap = (r, t0, t1, n) => Array.from({ length: n + 1 }, (_, i) => { const t = mix(t0, t1, i / n) * RAD; return [r * cos(t), r * sin(t)]; });
  const ball = r => cap(r, 180, 0, 6);
  const shell = [];
  for (let i = 0; i < 6; i++) {
    const s = K.s[i]; shell[i] = {};
    /* core of the segment, with a light along the spine */
    const c = bone('core' + i), v = K.v * s;
    tube(c, Tr(0, 0.36 * s, 0), 6, [[-v - 0.05 * s, 0.16 * s, 0.17 * s], [-v + 0.04 * s, 0.27 * s, 0.31 * s], [-v * 0.5, 0.3 * s, 0.35 * s], [-0.05 * s, 0.27 * s, 0.31 * s], [0.05 * s, 0.16 * s, 0.17 * s]], [MAT.gedge, MAT.graph, MAT.graph, MAT.gedge], [0.7, 0.8, 0.8, 0.7], PI / 6);
    strip(c, M(Tr(0, 0.632 * s, 0), RX(-PI / 2)), [-v * 0.12, 0], [-v * 0.88, 0], 0.085 * s, i, { z: 0.012, k: 0.8 });
    tube(bone('joint' + i), Tr(0, 0.34 * s, 0), 8, [[-0.5 * s, 0.13 * s, 0.14 * s], [-0.42 * s, 0.17 * s, 0.18 * s], [-0.34 * s, 0.13 * s, 0.14 * s], [-0.26 * s, 0.17 * s, 0.18 * s], [-0.18 * s, 0.13 * s, 0.14 * s], [-0.1 * s, 0.17 * s, 0.18 * s], [0, 0.13 * s, 0.14 * s]], Array(6).fill(MAT.dark), null);
    for (const sd of [1, -1]) {
      const names = ['T', 'S', 'D'], g = 0.026;
      for (let k = 0; k < 3; k++) {
        const b = bone(names[k] + i + (sd > 0 ? 'r' : 'l')), y0 = SEC[k][0], y1 = SEC[k + 1][0], L = chordOf(k) * s, gg = 0.008;
        let P = [[xF(i, y0) - g, -gg], [xR(i, y0) + g, -gg], [xR(i, y1) + g, -L + gg], [xF(i, y1) - g, -L + gg]];
        if (k === 2) { const e = 0.13 * s; P = [P[0], P[1], [mix(P[1][0], P[2][0], 0.82), mix(P[1][1], P[2][1], 0.82)], [P[2][0] + e * 0.35, P[2][1]], [P[3][0] - e * 0.35, P[3][1]], [mix(P[0][0], P[3][0], 0.82), mix(P[0][1], P[3][1], 0.82)]]; }
        const X = sd > 0 ? I : Sc(1, -1, 1);
        slab(b, X, P, { t: 0.08 * s, c: 0.036 * s, g: k === 0 ? 0 : 0.046 * s, gw: 0.026 * s, m: k === 1 ? MAT.steel : k ? MAT.graph : MAT.graph, m2: k === 1 ? MAT.pale : k ? MAT.graph : MAT.steel, e: k === 2 ? MAT.gedge : MAT.edge, back: MAT.graph });
        /* a raised rib on the shoulder plate */
        if (k === 1 && i < 5) { const q = inset(P, 0.135 * s), a = 0.62, b = 0.93, R = [[mix(q[1][0], q[0][0], 0.96), mix(q[0][1], q[3][1], a)], [mix(q[1][0], q[0][0], 0.45), mix(q[0][1], q[3][1], a)], [mix(q[1][0], q[0][0], 0.38), mix(q[0][1], q[3][1], b)], [mix(q[1][0], q[0][0], 0.9), mix(q[0][1], q[3][1], b)]]; slab(bones['S' + i + (sd > 0 ? 'r' : 'l')], M(X, Tr(0, 0, 0.02 * s)), R, { t: 0.03 * s, c: 0.012 * s, m: MAT.graph, e: MAT.edge }); }
        /* the seam light follows the rear edge */
        const a = P[1], z = k === 2 ? P[2] : P[2], off = 0.105 * s, w = 0.05 * s, r0 = k === 0 ? 0.05 : 0.02, r1 = k === 2 ? 0.95 : 0.98;
        const at = r => [mix(a[0], z[0], r) + off, mix(a[1], z[1], r)];
        strip(b, X, at(r0), at(r1), w, i, { z: 0.01 * s, e0: k / 3, e1: (k + 1) / 3 }); strip(b, M(X, Tr(0, 0, -0.075 * s), RX(PI), Sc(1, -1, -1), Sc(1, 1, -1)), at(r0), at(r1), w, i, { z: 0.01 * s, e0: k / 3, e1: (k + 1) / 3 });
      }
      /* the inner blade: hidden under the side panel, slides out in flight */
      const b = bone('F' + i + (sd > 0 ? 'r' : 'l')), L = BL[i], m = -K.v * s / 2, h = 0.43 * s, P = [[m + h, 0], [m - h, 0]].concat([180, 212, 244, 276, 308, 340].map(a => [m - 0.07 * s + cos(a * RAD) * h, -L * 0.7 + sin(a * RAD) * L * 0.3]));
      slab(b, sd > 0 ? I : Sc(1, -1, 1), P, { t: 0.045 * s, c: 0.022 * s, m: MAT.graph, m2: MAT.steel, e: MAT.edge, g: 0.045 * s, gw: 0.022 * s, back: MAT.steel });
      for (const q of [I, M(Tr(0, 0, -0.04 * s), Sc(1, 1, -1))]) strip(b, M(sd > 0 ? I : Sc(1, -1, 1), q), [m + 0.02 * s, -0.16 * s], [m - 0.12 * s, -L * 0.84], 0.036 * s, i, { k: 0.6 });
    }
  }
  /* the hatch: closes the front of the case; later the part in the hands */
  const w = K.w, hb = bone('hatch'), HX = [0, 0, 1, 0, 0, 1, 0, 0, -1, 0, 0, 0]; // plate normal looks along +x
  const HP = [[-0.42 * w, -0.44], [0.42 * w, -0.44], [0.84 * w, 0.03], [0.42 * w, 0.4], [-0.42 * w, 0.4], [-0.84 * w, 0.03]];
  slab(hb, HX, HP, { t: 0.09, c: 0.035, g: 0.09, gw: 0.05, m: MAT.graph, m2: MAT.steel, side: MAT.graph });
  { const q = inset(HP, 0.15); q.forEach((p, i) => strip(hb, HX, p, q[(i + 1) % 6], 0.035, 3, { z: 0.004, k: 0.8 })); }
  slab(hb, M(HX, Tr(0, 0, 0.05)), ngon(6, 0.13), { t: 0.06, c: 0.02, m: MAT.graph, m2: MAT.dark });
  /* head: a round helmet, two big eyes with lids, a small mouth line */
  const H = bone('head'), HP2 = [[-0.42, 0], [-0.41, 0.13], [-0.36, 0.23], [-0.25, 0.315], [-0.1, 0.36], [0.06, 0.365], [0.2, 0.33], [0.32, 0.26], [0.4, 0.17], [0.43, 0.08], [0.435, 0]].map(([x, r]) => [x, r * 0.97, r * 1.06]);
  round(H, I, HP2, 20, [MAT.graph, MAT.graph, MAT.graph, MAT.graph, MAT.graph, MAT.steel, MAT.steel, MAT.steel, MAT.steel, MAT.steel]);
  const radius = x => { for (let k = 0; k < HP2.length - 1; k++) if (x <= HP2[k + 1][0]) { const t = (x - HP2[k][0]) / (HP2[k + 1][0] - HP2[k][0]); return [mix(HP2[k][1], HP2[k + 1][1], t), mix(HP2[k][2], HP2[k + 1][2], t)]; } return [0, 0]; };
  { /* helmet plate with a real edge, a light on top */
    const xs = [-0.37, -0.31, -0.22, -0.12, -0.02, 0.06, 0.12], A = [-80 * RAD, 80 * RAD], g = 0.05, out = xs.map(x => { const r = radius(x); return [x, r[0] + g, r[1] + g]; }), e0 = out[0], e1 = out[6], o = { a: A };
    round(H, I, out, 16, [MAT.pale], o); round(H, I, [e1, [e1[0] + 0.022, e1[1] - 0.02, e1[2] - 0.02]], 16, [MAT.edge], o); round(H, I, [[e1[0] + 0.022, e1[1] - 0.02, e1[2] - 0.02], [e1[0] + 0.023, e1[1] - 0.08, e1[2] - 0.08]], 16, [MAT.dark], o); round(H, I, [[e0[0] - 0.012, e0[1] - 0.07, e0[2] - 0.07], [e0[0] - 0.01, e0[1] - 0.01, e0[2] - 0.01], e0], 16, [MAT.graph, MAT.edge], o);
    for (const sd of [1, -1]) for (let k = 0; k < out.length - 1; k++) { const w = (r, d) => [r[0], cos(A[1]) * (r[1] - d), sd * sin(A[1]) * (r[2] - d)], q = [w(out[k], 0), w(out[k + 1], 0), w(out[k + 1], 0.06), w(out[k], 0.06)]; face(H, sd > 0 ? q.reverse() : q, MAT.edge, 1, 0); }
    for (let k = 1; k < 4; k++) { const a = out[k], b = out[k + 1]; strip(H, M(aim([a[0], a[1] + 0.004, 0], [b[0], b[1] + 0.004, 0], [0, 1, 0]), RX(-PI / 2)), [0, 0], [hyp(b[0] - a[0], b[1] - a[1]), 0], 0.05, 1, { z: 0.004, k: 0.7 }); }
  }
  { /* mouth: one clear line below the eye rings, the ends go up */
    const A = 36, n = 14, th = a => 0.025 * (1 - 0.55 * Math.pow(a / A, 4)), at = (a, dy) => { const y = -0.135 + 0.07 * Math.pow(a / A, 2) + dy, tn = Math.tan(a * RAD); let x = 0.44; for (; x > 0; x -= 0.001) { const r = radius(x), z = x * tn; if ((y / r[0]) ** 2 + (z / r[1]) ** 2 <= 1) break; } return [(x + 0.008) * 1.015, y, x * tn * 1.03]; };
    for (let i = 0; i < n; i++) { const a = -A + 2 * A * i / n, b = a + 2 * A / n, q = [at(a, -th(a)), at(a, th(a)), at(b, th(b)), at(b, -th(b))]; [0, 1, 2, 0, 2, 3].forEach(j => push(H, q[j], [1, 0, 0], [hex('#0a1016'), 0.5], 1, 1, 0.5)); }
  }
  const LID = [[0.60, 0.67, 0.78], 0.16], LOW = [[0.95, 1.02, 1.14], 0.05], RIM = [[0.16, 0.19, 0.24], 0.1];
  for (const sd of [1, -1]) {
    const S = Sc(1, 1, sd), L = sd > 0 ? 'r' : 'l';
    /* ear: a round cover on the side */
    slab(H, M(S, Tr(-0.17, -0.05, 0.375), RY(-0.16)), ngon(12, 0.135), { t: 0.06, c: 0.03, g: 0.02, gw: 0.022, m: MAT.steel, m2: MAT.graph });
    /* eye: a glass ball in a soft ring. The pupil turns in the ball, an upper and a lower lid close over it */
    const E = M(Tr(0.165, 0.08, sd * 0.205), RY(sd > 0 ? 1.0 : PI - 1.0), RX(-0.1)); bones['eyeM' + L] = E; const EZ = M(E, AZ), R = 0.225;
    round(H, EZ, [[0.0, 0.225], [0.07, 0.258], [0.125, 0.258], [0.152, 0.24], [0.146, 0.216], [0.09, 0.2]], 20, [MAT.graph, MAT.pale, MAT.edge, MAT.edge, MAT.graph]);
    const glow = (b, X, r, t0, t1, c, n = 2) => round(b, M(X, AZ), cap(r, t1, t0, n), 18, [[hex(c), 0.5]], { em: 1 });
    const eb = bone('eye' + L), pb = bone('pup' + L), ub = bone('lid' + L), lb = bone('low' + L);
    glow(eb, I, R, 54, 72, '#04303a'); glow(eb, I, R, 46, 54, '#00808f', 1); glow(eb, I, R, 0, 46, '#00cad5', 4);
    glow(pb, I, R + 0.008, 0, 31, '#06151d', 3); glow(pb, M(RX(-0.3), RY(-0.28)), R + 0.012, 0, 11, '#f4feff', 1); glow(pb, M(RX(0.3), RY(0.26)), R + 0.012, 0, 5, '#bdeef4', 1);
    round(ub, AY, [cap(R + 0.022, 90, 86, 1)[0]].concat(cap(R + 0.022, 85, 0, 8)), 24, [RIM, LID, LID, LID, LID, LID, LID, LID, LID]); round(lb, M(RX(PI), AY), [cap(R + 0.017, 68, 64, 1)[0]].concat(cap(R + 0.017, 63, 0, 8)), 24, [RIM, LOW, LOW, LOW, LOW, LOW, LOW, LOW, LOW]);
    strips.push({ b: eb, p: [-0.02, 0, R], q: [0.02, 0, R], c: hex('#00cad5'), w: 0.13, n: [0, 0, 1], k: 0.22, eye: 1 });
    /* antenna: telescopic links with a round tip */
    for (let k = 0; k < 10; k++) {
      const r = mix(0.042, 0.02, k / 9), ab = bone('ant' + k + L);
      if (k === 0) { round(ab, I, ball(0.075), 10, [MAT.steel]); tube(ab, I, 8, [[0.03, 0.055, 0.055], [0.12, 0.05, 0.05], [0.3, r, r]], [MAT.steel, MAT.gedge]); }
      else tube(ab, I, 7, [[-0.01, r * 1.3, r * 1.3], [0.04, r * 1.3, r * 1.3], [0.06, r, r], [0.3, r * 0.92, r * 0.92]], [k % 2 ? MAT.steel : MAT.gedge, MAT.dark, k % 2 ? MAT.gedge : MAT.steel]);
    }
    const tp = bone('tip' + L); round(tp, I, ball(0.075), 14, [[[1.45, 0.92, 0.10], 0.35]]); strips.push({ b: tp, p: [-0.01, 0, 0], q: [0.01, 0, 0], c: LIT[1], w: 0.08, n: null, k: 0.8, tip: 1 });
  }
  tube(bone('neck'), I, 8, [[-0.5, 0.13, 0.15], [-0.4, 0.18, 0.2], [-0.3, 0.13, 0.15], [-0.2, 0.18, 0.2], [-0.1, 0.13, 0.15], [0, 0.17, 0.19], [0.1, 0.13, 0.15]], Array(6).fill(MAT.dark));
  /* legs */
  for (let k = 0; k < 3; k++) for (const sd of [1, -1]) {
    const n = k + (sd > 0 ? 'r' : 'l'), f = bone('fem' + n), t = bone('tib' + n), fb = bone('foot' + n), kb = bone('knee' + n), side = Sc(1, 1, -sd);
    tube(f, I, 10, [[-0.1, 0.06, 0.06], [-0.05, 0.12, 0.12], [0.08, 0.12, 0.12], [0.14, 0.08, 0.08], [1, 0.07, 0.07]], [MAT.gedge, MAT.graph, MAT.gedge, MAT.dark]);
    slab(f, M(side, Tr(0, 0, 0.095)), [[0.12, -0.09], [0.78, -0.09], [0.9, -0.03], [0.88, 0.06], [0.74, 0.12], [0.24, 0.13], [0.1, 0.05]], { t: 0.19, c: 0.045, g: 0.022, gw: 0.022, m: MAT.steel, m2: MAT.graph, side: MAT.graph });
    round(kb, I, ball(0.13), 14, [MAT.graph]); slab(kb, M(side, Tr(0, 0, 0.118)), ngon(10, 0.075), { t: 0.05, c: 0.02, m: MAT.steel, e: MAT.edge });
    slab(t, M(side, Tr(0, 0, 0.08)), [[0.1, -0.1], [0.72, -0.1], [0.88, -0.07], [0.94, 0], [0.88, 0.07], [0.72, 0.1], [0.1, 0.1]], { t: 0.16, c: 0.04, m: MAT.pale, side: MAT.graph });
    strip(t, M(side, Tr(0, 0, 0.08)), [0.26, 0], [0.7, 0], 0.045, k, { k: 0.7 });
    /* a round foot; the front pair has round hands */
    if (k) round(fb, AY, [[0, 0], [0, 0.165], [0.025, 0.185], [0.07, 0.185], [0.115, 0.15], [0.17, 0.1], [0.19, 0]], 16, [MAT.dark, MAT.dark, MAT.gedge, MAT.graph, MAT.graph, MAT.graph]); else round(fb, I, ball(0.125), 14, [MAT.graph, MAT.graph, MAT.steel]);
  }
  /* wing spar: three telescopic beams for each side; tail nozzle */
  for (const sd of [1, -1]) for (let k = 0; k < 3; k++) tube(bone('spar' + k + (sd > 0 ? 'r' : 'l')), I, 6, [[0, 0.055 - k * 0.01, 0.055 - k * 0.01], [0.06, 0.07 - k * 0.012, 0.07 - k * 0.012], [0.94, 0.065 - k * 0.012, 0.065 - k * 0.012], [1, 0.045 - k * 0.01, 0.045 - k * 0.01]], [MAT.gedge, MAT.graph, MAT.gedge]);
  const tb = bone('tail'); tube(tb, M(Tr(0, 0.21, 0), RZ(PI)), 8, [[-0.1, 0.16, 0.17], [0.06, 0.19, 0.2], [0.2, 0.15, 0.16], [0.3, 0.17, 0.18], [0.32, 0.13, 0.14], [0.22, 0.09, 0.1]], [MAT.graph, MAT.steel, MAT.dark, MAT.edge, MAT.black]);
  { const P = Array.from({ length: 8 }, (_, i) => { const a = i / 8 * 2 * PI; return [-0.24, 0.21 + cos(a) * 0.1, sin(a) * 0.1]; }); for (let i = 1; i < 7; i++) [0, i + 1, i].forEach(j => push(tb, P[j], [-1, 0, 0], [LIT[5], 0.5], 1, 1, 0.5)); strips.push({ b: tb, p: [-0.3, 0.21, 0], q: [-0.34, 0.21, 0], c: LIT[5], w: 0.14, n: [-1, 0, 0], k: 1 }); }
  return { v: new Float32Array(V), count: V.length / 14, bones, nb, strips };
}

/* ---------- poses: every mode is one set of numbers ---------- */
const arr = (n, v) => Object.fromEntries(v.map((x, i) => [n + i, x]));
const six = v => Array(6).fill(v);
const MODES = {
  case: Object.assign({ rx: 0, ry: 0, yaw: 10, pitch: 13, space: 1, head: 0, headp: 0, ant: 0, antp: 0, hold: 0, belly: 0, spar: 0, g0: 0, g1: 0, g2: 0, stand: 0, dang: 0, tail: 0, elev: 5, cx: 0.02, cy: 1.36, hs: 1.68, sh: 1.0 },
    arr('c', [0, 51.2, 51.2, 51.2, 51.2, 51.2]), arr('o', six(0)), arr('t', six(0)), arr('w', six(0)), arr('u', six(0)), arr('e', six(0))),
  builder: Object.assign({ rx: 0.62, ry: 0.8, yaw: 34, pitch: -7, space: 1.34, head: 1, headp: 0, ant: 1, antp: 0, hold: 1, belly: 0, spar: 0, g0: 1, g1: 1, g2: 1, stand: 1, dang: 0, tail: 1, elev: 13, cx: 0.33, cy: 1.5, hs: 1.92, sh: 1.5 },
    arr('c', [0, 8, 13, 16, 18, 18]), arr('o', [0.2, 0.3, 0.34, 0.34, 0.3, 0.2]), arr('t', [3, 8, 11, 12, 10, 6]), arr('w', six(0)), arr('u', six(0)), arr('e', six(0))),
  flight: Object.assign({ rx: 1.2, ry: 1.7, yaw: 38, pitch: 14, space: 1.34, head: 1, headp: 0, ant: 1, antp: 1, hold: 1, belly: 1, spar: 1, g0: 0.8, g1: 0.85, g2: 0.9, stand: 0, dang: 1, tail: 1, elev: 13, cx: -1.0, cy: 2.05, hs: 2.7, sh: 1.4 },
    arr('c', [0, 1, -1, -4, -6, -8]), arr('o', six(0)), arr('t', six(0)), arr('w', six(1)), arr('u', six(1)), arr('e', six(1)))
};
const KEYS = Object.keys(MODES.case);
/* who moves when: [start, length] as a part of the whole change */
const seq = (n, s, d, len, rev) => Object.fromEntries(Array.from({ length: 6 }, (_, i) => [n + i, [s + d * (rev ? 5 - i : i), len, 1]]));
const PLAN = {
  'case>builder': { T: 2.3, pop: [0, 0.16], w: Object.assign({ pitch: [0.08, 0.5], yaw: [0.05, 0.7], rx: [0.12, 0.5], ry: [0.12, 0.52], space: [0.2, 0.4], hold: [0.3, 0.3], head: [0.42, 0.2, 1], ant: [0.6, 0.3], stand: [0.26, 0.24], g0: [0.36, 0.22, 1], g1: [0.26, 0.22, 1], g2: [0.32, 0.22, 1], tail: [0.4, 0.2], elev: [0.1, 0.5], cx: [0.05, 0.4], cy: [0.05, 0.4], hs: [0.03, 0.3] }, seq('c', 0.08, 0.05, 0.32, 1), seq('o', 0.42, 0.07, 0.17), seq('t', 0.42, 0.07, 0.17)) },
  'builder>flight': { T: 2.6, pop: [0, 0.14], w: Object.assign({ rx: [0.34, 0.5], ry: [0.36, 0.5], pitch: [0.3, 0.45], yaw: [0.2, 0.6], hold: [0.1, 0.2], belly: [0.1, 0.24], spar: [0.06, 0.4], stand: [0.38, 0.22], dang: [0.38, 0.3], g0: [0.36, 0.2], g1: [0.38, 0.2], g2: [0.4, 0.2], space: [0.3, 0.3], antp: [0.4, 0.4], headp: [0.3, 0.3], cx: [0.02, 0.42], cy: [0.02, 0.42], hs: [0, 0.36] }, seq('c', 0.3, 0.03, 0.3), seq('o', 0.06, 0.05, 0.14, 1), seq('t', 0.06, 0.05, 0.14, 1), seq('w', 0.08, 0.055, 0.34, 1), seq('u', 0.26, 0.055, 0.22, 1), seq('e', 0.46, 0.055, 0.2, 1)) }
};
for (const k of ['case>builder', 'builder>flight']) { const [a, b] = k.split('>'), p = PLAN[k], w = {}; for (const n in p.w) w[n] = [1 - p.w[n][0] - p.w[n][1], p.w[n][1], p.w[n][2]]; PLAN[b + '>' + a] = { T: p.T * 0.92, pop: [0, 0.12], w }; }
const LOCKS = { 'case>builder': ['o', 0.6], 'builder>flight': ['e', 1], 'flight>builder': ['w', 1], 'builder>case': ['c', 1] };
const easeIO = t => t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
const easeLock = t => { const s = 1.35, u = t - 1; return t < 0.35 ? 2.2 * t * t : mix(2.2 * t * t, 1 + (s + 1) * u * u * u + s * u * u, smooth(0.35, 0.7, t)); };
function between(from, to, name, t) { // t in seconds
  const pl = PLAN[name], P = {}; for (const k of KEYS) { const w = pl.w[k] || [0.15, 0.6], x = clamp((t / pl.T - w[0]) / w[1]); P[k] = from[k] === to[k] ? to[k] : mix(from[k], to[k], w[2] ? easeLock(x) : easeIO(x)); }
  const u = t / pl.T; P.pop = u < pl.pop[1] ? sin(PI * u / pl.pop[1]) : 0; return P;
}
function lockTimes(name) { const [k] = LOCKS[name], pl = PLAN[name]; return Array.from({ length: 6 }, (_, i) => { const w = pl.w[k + i] || pl.w['c' + Math.max(1, i)]; return (w[0] + w[1] * 0.86) * pl.T; }); }

const BL = [0.78, 1.0, 1.16, 1.2, 1.06, 0.74]; // length of each blade: together they round the wing
const THETA = SEC.slice(0, 3).map((_, k) => angOf(k)), CH = [0, 1, 2].map(chordOf);
const DI = K.s.reduce((a, s) => { a.push(a[a.length - 1] + 0.62 * s); return a; }, [0.1]);
function pose(P, ex) {
  const B = MODEL.bones, out = new Float32Array(MODEL.nb * 16), pos = {};
  const set = (n, m, glow = 1, sw = -9) => { const o = B[n] * 16; for (let i = 0; i < 12; i++) out[o + i] = m[i]; out[o + 12] = glow; out[o + 13] = sw; if (n === 'eyer' || n === 'eyel') out[o + 14] = ex.hue || 0; };
  const R = M(RY(-(mix(180 - P.yaw, P.yaw, ((ex.face === undefined ? 1 : ex.face) + 1) / 2) + (ex.yaw || 0)) * RAD), Tr(P.rx + (ex.dx || 0), P.ry + (ex.dy || 0), 0));
  const seg = [], gl = i => ex.glow[i], sw = i => ex.sw[i];
  let m = M(R, RZ((P.pitch + (ex.pitch || 0)) * RAD));
  for (let i = 0; i < 6; i++) { if (i) m = M(m, Tr(-K.v * K.s[i - 1] * P.space, 0, 0), RZ((P['c' + i] + (ex.arch || 0)) * RAD)); seg[i] = m; set('core' + i, M(m, Tr(0, mix(0.44, 0, P.head) * K.s[i], 0), Sc(mix(0.5, 1, P.head), mix(0.4, 1, P.head), mix(0.5, 1, P.head))), gl(i) * mix(0.5, 1, P.head), sw(i)); set('joint' + i, M(m, Tr(0, mix(0.44, 0, P.head) * K.s[i], 0), Sc(...Array(3).fill(mix(0.35, 1, P.head))))); }
  set('tail', M(seg[5], Tr(-K.v * K.s[5] - 0.05 + 0.42 * (1 - P.tail), 0.36 * (1 - P.tail), 0), Sc(mix(0.2, 1, P.tail), mix(0.35, 1, P.tail), mix(0.35, 1, P.tail))), ex.jet);
  /* wings */
  for (const sd of [1, -1]) {
    const L = sd > 0 ? 'r' : 'l', fl = (ex.flap || 0) * (sd > 0 ? 1 : 0.94);
    const az = mix(20, 40, fl) * RAD, el = mix(17, 30, fl) * RAD, rf = mix(-24, 18, fl) * RAD, span = [-cos(el) * cos(az), sin(el), sd * cos(el) * sin(az)], c0 = [-0.1, sin(rf), sd * cos(rf)], ch = nrm(add(c0, span, -dot(c0, span))), X = span.map(v => -v), Y = ch.map(v => -sd * v), N = cross(X, Y);
    const fr = M(R, RZ(P.pitch * RAD * 0.35)), bodyO = pt(seg[1], [-0.25, 0.62, sd * 0.16]), W = basis([0, 0, 0], X, Y, N), Wr = M(fr, W); Wr[3] = bodyO[0]; Wr[7] = bodyO[1]; Wr[11] = bodyO[2];
    for (let k = 0; k < 3; k++) { const l = 1.45 * clamp(P.spar, 0.01, 1), folded = M(seg[1], Tr(-0.05, 0.5, sd * 0.1), RZ(PI)); set('spar' + k + L, P.spar < 0.02 ? M(folded, Sc(0.4, 0.6, 0.6)) : blend(M(folded, Sc(1, 1, 1)), M(Wr, Tr(-l * k * 0.98, -sd * 0.2, -0.15), RZ(PI)), smooth(0, 0.35, P.spar)).map((v, i) => i % 4 === 0 ? v * Math.max(l, 0.3) : v)); }
    for (let i = 0; i < 6; i++) {
      const s = K.s[i], w = P['w' + i], u = P['u' + i], e = P['e' + i], op = P['o' + i] + (P.pop || 0) * 0.45 + (ex.puff || 0), ti = (P['t' + i] + (P.pop || 0) * 5 + (ex.puff || 0) * 6) * RAD;
      const pv = [0, 0.12 * s, sd * 0.5 * K.w * s];
      let TB = M(seg[i], Tr(0, 0.07 * op * s, sd * 0.05 * op * s), Tr(0, 0.3 * s, 0), RZ(-ti), Tr(0, -0.3 * s, 0), Tr(...pv), RX(sd * op * 0.3), Tr(-pv[0], -pv[1], -pv[2]), Tr(0, s, sd * SEC[0][1] * s), RX(sd > 0 ? -(PI / 2 - THETA[0]) : -(PI / 2 + THETA[0])));
      if (sd * (ex.face === undefined ? 1 : ex.face) < 0) { const tk = P.head * (1 - clamp(w)); if (tk > 0) TB = M(Tr(0, -0.13 * s * tk, 0), TB); } /* the far half sits a little lower, so that its edges stay behind the near half */
      let T = TB;
      if (w > 0) { const wt = M(Wr, Tr(-DI[i] - xF(i, 1), 0, -0.035 * i)), a = clamp(w), b = sin(PI * a); const n = [N[0], N[1], N[2]], bw = pt(M(R, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]), [0, 0, 0]); const q = sub(pt(R, [-0.1 * b, 0.45 * b, sd * 0.75 * b]), bw); T = blend(TB, wt, a, b > 1e-3 ? q : null); if (w > 1) T = M(T, Tr((1 - w) * 0.8, 0, 0)); }
      const f1 = mix(THETA[1] - THETA[0], 0.1, u), f2 = mix(THETA[2] - THETA[1], 0.12, u), S = M(T, Tr(0, -sd * CH[0] * s, 0), RX(sd * f1)), D = M(S, Tr(0, -sd * CH[1] * s, 0), RX(sd * f2)), g = gl(i), z = sw(i);
      set('T' + i + L, T, g, z); set('S' + i + L, S, g, z); set('D' + i + L, D, g, z);
      set('F' + i + L, M(D, Tr(0, -sd * mix(0.06, 0.12, e) * s, -0.085 * s), Sc(mix(0.34, 1, e), mix(0.4 * s / BL[i], 1, e), 1)), g * mix(0.3, 1, e), z);
      if (sd > 0) pos[i] = pt(LOCKS.cur === 'e' ? D : S, [xR(i, 0.6), -0.2 * s, 0.05]);
    }
  }
  /* head, neck, antennae */
  const h = P.head, hx = (ex.hx || 0), lv = -(P.pitch + (ex.pitch || 0)) * h * 0.9;
  const fs = ex.face === undefined ? 1 : ex.face; // the head always turns a little to the viewer
  const Hm = M(seg[0], Tr(mix(-0.5, 0.58, h), mix(0.46, 0.78, h), 0), RZ((lv + P.headp + (ex.headp || 0)) * RAD), RY(-((ex.heady || 0) + 36 * h) * fs * RAD), RX((ex.headr || 0) * RAD), Sc(...Array(3).fill(mix(0.72, 1.46, clamp(h)))));
  set('head', Hm);
  const na = pt(seg[0], [-0.1, 0.42, 0]), nb = pt(Hm, [-0.28, -0.04, 0]), up = [0, 1, 0], NM = aim(na, nb, up); const nl = hyp(...sub(nb, na)) / 0.6; set('neck', M(NM, Tr(0.5 * nl, 0, 0), Sc(nl, 1.05, 1.05)));
  for (const sd of [1, -1]) {
    const L = sd > 0 ? 'r' : 'l', E = M(Hm, MODEL.bones['eyeM' + L]), wide = ex.wide || 0, bl = clamp(ex.blink || 0), sm = clamp(ex.smile || 0), pu = 1 - 0.14 * wide;
    set('eye' + L, E, (ex.eye || 1) * mix(0.25, 1, h));
    set('pup' + L, M(E, RY((ex.gx || 0) * 24 * RAD), RX(-(ex.gy || 0) * 20 * RAD), Tr(0, 0, 0.014 * wide), Sc(pu, pu, 1)), 1);
    const rl = RZ(sd * mix(20, 5, bl) * RAD); set('lid' + L, M(E, rl, RX(mix(mix(mix(-50, -60, sm), -74, wide), 34, bl) * RAD))); set('low' + L, M(E, RZ(sd * 9 * RAD), RX(mix(mix(44, 54, wide), -30, Math.max(sm, bl * 0.5)) * RAD)));
    const a = Math.max(0.03, P.ant), a0 = mix(52, 30, P.antp) + (ex.ant || 0) * (sd > 0 ? 1 : 0.7), bd = mix(17, 13, P.antp) + (ex.antb || 0) * (sd > 0 ? 1 : 1.2), sp = (ex.ants || 0) * 0.02;
    let A = M(Hm, Tr(0.06, 0.34, sd * 0.13), RY(-sd * 0.5 - sp * 4), RZ(a0 * RAD));
    for (let k = 0; k < 10; k++) { if (k) A = M(A, Tr(0.112 * a, 0, 0), RZ(bd * RAD * clamp(P.ant)), RY(-sd * 0.02 - sp)); set('ant' + k + L, M(A, Sc(a * 0.48, 0.9, 0.9)), 1); }
    set('tip' + L, M(A, Tr(0.17 * a, 0, 0), Sc(...Array(3).fill(mix(0.4, 1, a)))), ex.tip || 1);
  }
  /* the hatch: door, then part in the hands, then keel */
  const hc = M(seg[0], Tr(0.1, 0.52, 0), RZ(-K.a)), pa = ex.part || [0, 0, 0, 0];
  const hh = M(R, Tr(1.62 + pa[0], 0.02 + pa[1], 0), RZ((40 + pa[2]) * RAD), RX(pa[3] * RAD), Sc(0.7, 0.7, 0.7)), hf = M(seg[1], Tr(0.05, -0.02, 0), RZ(-PI / 2), Sc(0.8, 0.8, 0.8));
  let HM = P.hold <= 0 ? hc : P.belly > 0 ? blend(M(hh, Sc(1.25, 1.25, 1.25)), M(hf, Sc(1.25, 1.25, 1.25)), clamp(P.belly), [0, 0, 0]) : blend(hc, M(hh, Sc(1.25, 1.25, 1.25)), clamp(P.hold), [0.5 * sin(PI * clamp(P.hold)), 0, 0]);
  const HM0 = M(R, Tr(1.62, 0.02, 0), RZ(40 * RAD), Sc(0.875, 0.875, 0.875)), hs = mix(1, 0.8, clamp(P.hold)); set('hatch', M(HM, Sc(hs, hs, hs)), ex.partGlow || 1, ex.partSw === undefined ? -9 : ex.partSw); pos.hatch = pt(HM, [0.08, 0, 0]);
  /* legs */
  for (let k = 0; k < 3; k++) for (const sd of [1, -1]) {
    const n = k + (sd > 0 ? 'r' : 'l'), g = clamp(P['g' + k], 0, 1.1), sg = seg[k === 0 ? 0 : k], hip = pt(sg, [[-0.12, mix(0.5, 0.14, g), sd * 0.3 * g], [-0.2, mix(0.5, 0.12, g), sd * 0.32 * g], [-0.3, mix(0.5, 0.12, g), sd * 0.3 * g]][k]);
    const l1 = (k ? 0.72 : 0.86) * mix(0.4, 1, g), l2 = (k ? 0.8 : 0.88) * mix(0.36, 1, g), near = sd * fs < 0;
    const fold = add(pt(sg, [[-0.35, 0.5, sd * 0.05], [-0.4, 0.5, sd * 0.05], [-0.35, 0.5, sd * 0.05]][k]), [0, 0, 0]);
    let std; if (k === 0) { std = pt(HM, [0.02, -0.02, sd * 0.4]); if (ex.hand) std = lerp3(std, add(pt(HM0, [0.02, -0.02, sd * 0.4]), pt(R, [0, ex.hand[1], 0]), 0), ex.hand[0]); if (ex.wave && near) std = lerp3(std, pt(R, [1.55 + 0.16 * (ex.waveA || 0), 1.62 - 0.05 * Math.abs(ex.waveA || 0), sd * (0.95 + 0.22 * (ex.waveA || 0))]), ex.wave); } else { const F = pt(R, [[0, 0, 0], [0.3, 0, sd * 0.86], [-0.72, 0, sd * 0.86]][k]); std = [F[0] - (ex.dx || 0), 0.17 + (ex.feet || 0), F[2]]; }
    const dg = pt(M(seg[k], RZ(-(P.pitch) * RAD * 0.6)), [[0.35, -0.8, sd * 0.4], [-0.3, -0.95, sd * 0.46], [-1.0, -0.85, sd * 0.4]][k]);
    let F = lerp3(fold, std, clamp(P.stand)); F = lerp3(F, dg, clamp(P.dang));
    const lift = sin(PI * clamp(P.stand)) * 0.35 * (P.dang > 0 ? 0 : 1); F[1] += lift;
    let d = sub(F, hip), l = hyp(...d); const mx = (l1 + l2) * 0.995; if (l > mx) { F = add(hip, d, mx / l); d = sub(F, hip); l = mx; }
    const tw = A => { const w = add(add([0, 0.7, 0], out3, 0.7), sub(pt(R, [1, 0, 0]), pt(R, [0, 0, 0])), 0.5), a = w[0] * A[1] + w[1] * A[5] + w[2] * A[9], b = w[0] * A[2] + w[1] * A[6] + w[2] * A[10]; return M(A, RX(Math.atan2(a * sd, -b * sd))); };
    const x = clamp((l1 * l1 - l2 * l2 + l * l) / (2 * l), -l1, l1), y = Math.sqrt(Math.max(0, l1 * l1 - x * x)), dir = nrm(d), out3 = nrm(sub(pt(R, [0, 0, sd]), pt(R, [0, 0, 0]))), pole0 = add([0, k ? 1 : 0.05, 0], out3, k ? 0.35 : 1), pole = nrm(add(pole0, dir, -dot(pole0, dir))), kn = add(add(hip, dir, x), pole, y);
    const th = mix(0.4, 1.12, g), bn = Sc(th, th, th), gr = clamp(P.stand) * (1 - clamp(P.dang)); let FM = tw(aim(kn, F, pole)); const lg = basis(F, cross(dir, [0, 0, 1]), dir.map(v => -v), [0, 0, 1]);
    set('fem' + n, M(tw(aim(hip, kn, pole)), Sc(l1, th, th))); set('knee' + n, M(basis(kn, [FM[0], FM[4], FM[8]], [FM[1], FM[5], FM[9]], [FM[2], FM[6], FM[10]]), bn)); set('tib' + n, M(FM, Sc(l2, th, th)), g, ex.arm && k === 0 ? 0.5 : -9);
    if (k) { const t = nrm(sub(F, kn)), y0 = t.map(v => -v), y = nrm(lerp3(y0, [0, 1, 0], gr)), x = nrm(cross(y, [0, 0, 1])); set('foot' + n, M(basis(F, x, y, cross(x, y)), Tr(0, -0.17, 0), bn)); } else set('foot' + n, M(basis(F, [1, 0, 0], [0, 1, 0], [0, 0, 1]), bn));
  }
  return { b: out, pos };
}

/* ---------- light and effects: pure functions of time, so that any moment can be drawn again ---------- */
const rnd = n => { const x = sin(n * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };
const blank = () => ({ glow: six(1), sw: six(-9), jet: 0.7, tip: 1, eye: 1, scan: -99, sparks: [] });
function burst(list, key, tau, seed, ci, n = 9) { if (tau > 0 && tau < 0.55) for (let j = 0; j < n; j++) list.push({ key, tau, seed: seed * 31 + j, ci }); }
function fxChange(name, t, ex) {
  const pl = PLAN[name], tl = lockTimes(name), last = Math.max(...tl);
  for (let i = 0; i < 6; i++) ex.glow[i] += 1.3 * sin(PI * clamp((t - i * 0.02) / 0.4));
  tl.forEach((l, i) => { const d = t - l; if (d <= 0) return; ex.glow[i] += 2.2 * exp(-d * 5.5); if (d < 0.5) ex.sw[i] = d / 0.4; ex.dy = (ex.dy || 0) - 0.055 * exp(-d * 8) * sin(d * 23); ex.arch = (ex.arch || 0) + 0.7 * exp(-d * 8) * sin(d * 23); ex.ant = (ex.ant || 0) + 5 * exp(-d * 6) * sin(d * 20); burst(ex.sparks, i, d, i + 1, i); });
  const s = t - last; if (s > -0.05) ex.scan = mix(-3.4, 4.6, clamp((s + 0.05) / 0.62)); if (s > 0.1 && s < 0.5 && !name.endsWith('case')) ex.blink = sin(PI * clamp((s - 0.1) / 0.22));
  if (name === 'case>builder') { const u = t / pl.T; ex.blink = Math.max(ex.blink || 0, 0.75 * (1 - smooth(0.7, 0.92, u))); ex.wide = Math.max(0, sin(PI * clamp((u - 0.86) / 0.3))) * 0.8; }
  if (name === 'builder>case') { const u = t / pl.T; ex.blink = Math.max(ex.blink || 0, smooth(0, 0.16, u)); ex.headp = 10 * sin(PI * clamp(u / 0.14)) - 12 * smooth(0.1, 0.3, u); ex.headr = 8 * sin(PI * clamp(u / 0.4)); }
  ex.jet = 0.7 + (name === 'builder>flight' ? 2.5 * smooth(0.35, 0.6, t / pl.T) * (1 - 0.6 * smooth(0.9, 1.1, t / pl.T)) : 0);
  if (name === 'builder>flight') { ex.dy = (ex.dy || 0) - 0.16 * sin(PI * clamp((t / pl.T - 0.16) / 0.22)); }
  { const x = name === 'case>builder' ? t / pl.T : name === 'builder>case' ? 1 - t / pl.T : -1; ex.dy = (ex.dy || 0) + 0.75 * sin(PI * clamp((x - 0.08) / 0.42)); }
  if (name === 'builder>case') ex.dy = (ex.dy || 0) + 0.12 * Math.abs(sin(PI * clamp((t - pl.T) / 0.22))) * (t > pl.T && t < pl.T + 0.22 ? 1 : 0);
}
/* small actions: [length in s, function(t 0..1, seconds, ex)] */
const env = (x, a = 0.2, b = 0.2) => smooth(0, a, x) * (1 - smooth(1 - b, 1, x));
const blinkAt = (x, a, l) => sin(PI * clamp((x - a) / l)), bounceIn = t => t <= 0 ? 0 : t >= 1 ? 1 : 1 - Math.pow(1 - t, 3) * cos(t * 7.5);
const ACTS = {
  fit: [3.4, (x, s, ex) => { const e = env(x, 0.14, 0.14), a = easeIO(clamp((x - 0.2) / 0.16)), b = easeIO(clamp((x - 0.52) / 0.16)); ex.arm = 1; ex.part = [0.02 * e, 0.34 * e + 0.05 * sin(PI * clamp((x - 0.4) / 0.08)), -14 * e, 60 * (a + b)]; ex.gx = 0.35 * e; ex.gy = -0.5 * e; ex.headp = -7 * e; ex.headr = 9 * sin(PI * clamp((x - 0.2) / 0.5)); ex.smile = 0.9 * env(clamp((x - 0.7) / 0.28), 0.3, 0.3); ex.blink = blinkAt(x, 0.17, 0.04); ex.ant = -6 * e + 3 * sin(s * 6) * e; ex.antb = 1.4 * sin(s * 5) * e; ex.dy = -0.03 * e * (1 - cos(s * 4)); for (const [q, z] of [[0.37, 1], [0.69, 2]]) { const d = (x - q) * 3.4; burst(ex.sparks, 'hatch', d, 40 + z, 3, 7); if (d > 0) { ex.dy -= 0.05 * exp(-d * 8) * sin(d * 23); ex.partGlow = Math.max(ex.partGlow || 1, 1 + 1.2 * exp(-d * 4)); if (d < 0.5) ex.partSw = d / 0.4; } } }],
  /* the eyes go first, the head follows */
  look: [2.8, (x, s, ex) => { const e = env(x, 0.2, 0.22), k = v => clamp(v < 0.45 ? smooth(0.02, 0.12, v) * -1 : -1 + 2 * smooth(0.45, 0.57, v), -1, 1), g = k(x) * e, h = k(Math.max(0, x - 0.05)) * e; ex.gx = g; ex.gy = 0.25 * e; ex.heady = 16 * h; ex.headp = 5 * e; ex.headr = -6 * h; ex.ant = 5 * sin(s * 5) * e; ex.ants = -5 * h; ex.wide = 0.5 * e; ex.blink = blinkAt(x, 0.47, 0.06); }],
  blink: [0.62, (x, s, ex) => { ex.blink = Math.max(blinkAt(x, 0.02, 0.36), blinkAt(x, 0.5, 0.4)); ex.ant = 3 * sin(s * 16) * env(x); }],
  tilt: [2.2, (x, s, ex) => { const e = bounceIn(clamp(x / 0.24)) * (1 - smooth(0.78, 1, x)); ex.headr = 17 * e; ex.headp = 4 * e; ex.heady = 6 * e; ex.gy = 0.2 * e; ex.wide = 0.55 * e; ex.blink = blinkAt(x, 0.42, 0.09); ex.ant = -6 * e + 5 * exp(-s * 2.4) * sin(s * 13); ex.ants = 5 * e; }],
  twitch: [1.3, (x, s, ex) => { const e = env(x); ex.ant = 9 * sin(s * 12) * e; ex.antb = 1.8 * sin(s * 10) * e; ex.blink = blinkAt(x, 0.35, 0.13); ex.gx = 0.3 * e; ex.tip = 1 + e; }],
  /* a wave with the front leg beside the face */
  wave: [1.7, (x, s, ex) => { const e = bounceIn(clamp(x / 0.2)) * (1 - smooth(0.78, 1, x)); ex.wave = e; ex.waveA = sin(s * 15) * smooth(0.14, 0.24, x) * (1 - smooth(0.7, 0.8, x)); ex.headr = 11 * e; ex.heady = 5 * e; ex.smile = smooth(0.08, 0.2, x) * (1 - smooth(0.8, 0.95, x)); ex.ant = 5 * sin(s * 15) * e; ex.dy = 0.03 * e; }],
  /* it wakes: down in front, up at the back, then tall */
  stretch: [1.7, (x, s, ex) => { const a = sin(PI * clamp(x / 0.5)), b = sin(PI * clamp((x - 0.42) / 0.58)); ex.pitch = -9 * a + 7 * b; ex.dy = -0.16 * a + 0.12 * b; ex.arch = -2.2 * a + 1.2 * b; ex.headp = 14 * a + 5 * b; ex.blink = Math.max(a, 0) * 0.95; ex.smile = b * 0.9; ex.puff = 0.35 * b; ex.ant = -10 * a + 9 * b * sin(s * 9) * 0.6; ex.part = [0.08 * a, -0.02 * a + 0.12 * b, 0, 0]; }],
  /* the part slips, jumps, and is caught again */
  drop: [2.9, (x, s, ex) => { const p = clamp((x - 0.12) / 0.3), fly = x > 0.12 && x < 0.42, y = fly ? 2.7 * p - 3.0 * p * p : 0, back = x >= 0.42 ? -0.3 * (1 - bounceIn(clamp((x - 0.42) / 0.2))) : 0; ex.part = [0.06 * sin(PI * p) * (fly ? 1 : 0), (x < 0.12 ? 0.04 * sin(s * 40) * smooth(0, 0.12, x) : 0) + y + back, fly ? -30 * sin(PI * p) : 0, fly ? 300 * p : x >= 0.42 ? 300 + 60 * easeIO(clamp((x - 0.44) / 0.14)) : 0]; ex.hand = fly ? [1 - smooth(0.7, 1, p), 0] : null; const f = env(clamp((x - 0.1) / 0.36), 0.12, 0.2); ex.wide = f; ex.gy = (fly ? clamp(y * 1.6, -0.9, 0.7) : -0.5 * (1 - smooth(0.5, 0.62, x))) * 1; ex.gx = 0.35 * f; ex.headp = 9 * (fly ? clamp(y, -0.7, 0.7) : 0); ex.ant = 10 * f * sin(s * 11) * 0.6 + 6 * f; const c = (x - 0.42) * 2.9; if (c > 0) { ex.dy = -0.1 * exp(-c * 6) * sin(c * 19); burst(ex.sparks, 'hatch', c, 61, 3, 5); ex.partGlow = 1 + exp(-c * 4); } ex.smile = env(clamp((x - 0.56) / 0.4), 0.2, 0.25); ex.headr = 9 * ex.smile; }],
  seams: [1.9, (x, s, ex) => { for (let i = 0; i < 6; i++) { const d = s - i * 0.17; if (d > 0) { ex.glow[i] += 2 * exp(-d * 4) * smooth(0, 0.06, d); if (d < 0.5) ex.sw[i] = d / 0.4; } } ex.scan = mix(-3, 4, x); }],
  hover: [6, (x, s, ex) => { const e = env(x, 0.08, 0.14); ex.dy = 0.13 * sin(s * 2 * PI / 1.5) * e; ex.flap = (0.5 - 0.5 * cos(s * 2 * PI / 0.55)) * e; ex.pitch = 2.5 * sin(s * 2 * PI / 3) * e; ex.ant = 5 * sin(s * 4.2) * e; ex.antb = sin(s * 4.2 + 1) * e; ex.jet = 0.7 + e * (0.9 + 0.3 * sin(s * 20)); ex.blink = sin(PI * clamp((s - 2.6) / 0.18)); ex.smile = 0.8 * env(clamp((s - 0.3) / 1.6), 0.2, 0.2); ex.heady = 10 * sin(s * 1.05) * e; ex.headr = 5 * sin(s * 2.1) * e; }],
  hop: [1.25, (x, s, ex) => { const j = (a, l, h) => h * Math.max(0, sin(PI * clamp((x - a) / l))), y = j(0.14, 0.34, 0.36) + j(0.54, 0.24, 0.15), sq = j(0, 0.14, 0.12) + j(0.48, 0.08, 0.1) + j(0.78, 0.14, 0.07); ex.dy = y - sq; ex.feet = y * 0.8; ex.puff = 0.5 * sin(PI * x); ex.ant = 46 * y - 40 * sq; ex.antb = -6 * y; ex.smile = smooth(0.02, 0.14, x) * (1 - smooth(0.88, 1, x)); ex.headr = 8 * sin(PI * 2 * x); ex.pitch = 5 * y; ex.part = [0, 0.3 * y, 0, 0]; for (let i = 0; i < 6; i++) ex.glow[i] += 1.2 * sin(PI * x); }]
};
const IDLE = { case: ['seams'], builder: ['fit', 'blink', 'tilt', 'look', 'drop', 'twitch'], flight: ['hover'] };

/* ---------- shading: one studio, written twice (GPU, software) ---------- */
const KEY = nrm([-0.42, 0.78, 0.5]), FILL = nrm([0.86, 0.22, 0.42]), BACK = nrm([-0.75, 0.2, -0.6]);
const VS = ['#version 300 es', 'precision highp float;precision highp sampler2D;',
  'layout(location=0) in vec3 p;layout(location=1) in vec3 n;layout(location=2) in vec4 c;layout(location=3) in vec3 a;layout(location=4) in float b;',
  'uniform sampler2D T;uniform mat4 VP;out vec3 W;out vec3 N;out vec4 C;out vec3 A;flat out vec3 G;',
  'void main(){int i=int(b);vec4 r0=texelFetch(T,ivec2(0,i),0),r1=texelFetch(T,ivec2(1,i),0),r2=texelFetch(T,ivec2(2,i),0);vec4 q=vec4(p,1.);',
  'W=vec3(dot(r0,q),dot(r1,q),dot(r2,q));N=vec3(dot(r0.xyz,n),dot(r1.xyz,n),dot(r2.xyz,n));C=c;A=a;G=texelFetch(T,ivec2(3,i),0).xyz;gl_Position=VP*vec4(W,1.);}'].join('\n');
const v3 = a => 'vec3(' + a.map(x => x.toFixed(4)).join(',') + ')';
const FS = ['#version 300 es', 'precision highp float;in vec3 W;in vec3 N;in vec4 C;in vec3 A;flat in vec3 G;uniform vec3 E;uniform float S;uniform float Lt;out vec4 o;',
  'vec3 env(vec3 r,float w){vec3 c=mix(mix(vec3(.12,.137,.172),vec3(.33,.37,.43),Lt),vec3(.44,.53,.67),smoothstep(-.35-w,.95,r.y));',
  'c+=vec3(1.,.96,.90)*1.6*smoothstep(.78-w,.93+w*.2,dot(r,' + v3(KEY) + '));c+=vec3(.55,.76,1.)*1.15*smoothstep(.82-w,.94+w*.2,dot(r,' + v3(FILL) + '));',
  'c+=vec3(.75,.62,1.)*.9*smoothstep(.7-w,.95,dot(r,' + v3(BACK) + '));c+=vec3(.80,.90,1.)*.36*smoothstep(.15,.98,dot(r,vec3(-.10,.18,.978)));float h=(r.y-.06)/(.05+w);c+=vec3(.5,.56,.64)*.55*exp(-h*h);return c;}',
  'void main(){vec3 V=normalize(E-W);if(A.x>.5){float sw=(A.z-G.y)*4.5;float k=exp(-sw*sw);vec3 b0=mix(C.rgb,vec3(max(C.b*1.19,C.r),C.g*.84,C.r*.62),G.z);vec3 e=b0*(.62+.38*min(G.x,1.4))+max(G.x-1.,0.)*.22+k*vec3(.9);o=vec4(pow(min(e,1.),vec3(1.)),1.);return;}',
  'vec3 n=normalize(N);if(!gl_FrontFacing)n=-n;float nv=max(dot(n,V),0.);vec3 r=reflect(-V,n);float w=mix(.5,.03,C.a);',
  'vec3 l=env(r,w)*.78+.34*max(dot(n,' + v3(KEY) + '),0.)+.12;vec3 b=C.rgb;float f=pow(1.-nv,4.);vec3 col=b*l*A.y+f*vec3(.42,.52,.66)*A.y*mix(.75,.25,Lt);',
  'float s=(W.x-W.y*.45-S)*2.6;col+=exp(-s*s)*(b*.9+.12)*A.y;col*=mix(1.,.86,Lt);col=col*(1.+col*.12)/(1.+col*.42);o=vec4(pow(col,vec3(.80)),1.);}'].join('\n');
const GV = ['#version 300 es', 'precision highp float;layout(location=0) in vec4 p;layout(location=1) in vec4 q;layout(location=2) in vec4 c;out vec4 Q;out vec4 C;void main(){Q=q;C=c;gl_Position=p;}'].join('\n');
const GF = ['#version 300 es', 'precision highp float;in vec4 Q;in vec4 C;uniform float Lt;out vec4 o;void main(){if(C.r<0.){float e=max(0.,1.-length(vec2((Q.x-Q.z*.5)/(Q.z*.5+Q.w),Q.y/Q.w)));o=vec4(0.,0.,0.,smoothstep(0.,.8,e)*C.a);return;}float x=clamp(Q.x,0.,Q.z);float d=length(vec2(Q.x-x,Q.y))/Q.w;float a=max(0.,1.-d);a=a*a*C.a;o=vec4(C.rgb*a,a*mix(.35,1.,Lt));}'].join('\n');
function shade(n, V, c, g, ao, lt, sc) {
  const f0 = mix(0.12, 0.33, lt), f1 = mix(0.137, 0.37, lt), f2 = mix(0.172, 0.43, lt);
  const nv = Math.max(0, dot(n, V)), d2 = 2 * dot(n, V), r = [n[0] * d2 - V[0], n[1] * d2 - V[1], n[2] * d2 - V[2]], w = mix(0.5, 0.03, g);
  const u = smooth(-0.35 - w, 0.95, r[1]), k = 1.6 * smooth(0.78 - w, 0.93 + w * 0.2, dot(r, KEY)), f = 1.15 * smooth(0.82 - w, 0.94 + w * 0.2, dot(r, FILL)), b = 0.9 * smooth(0.7 - w, 0.95, dot(r, BACK)), h = (r[1] - 0.06) / (0.05 + w), z = 0.55 * exp(-h * h), fr0 = 0.36 * smooth(0.15, 0.98, -0.1 * r[0] + 0.18 * r[1] + 0.978 * r[2]);
  const e = [mix(f0, 0.44, u) + k + 0.55 * f + 0.75 * b + 0.5 * z + 0.8 * fr0, mix(f1, 0.53, u) + 0.96 * k + 0.76 * f + 0.62 * b + 0.56 * z + 0.9 * fr0, mix(f2, 0.67, u) + 0.9 * k + f + b + 0.64 * z + fr0], di = 0.34 * Math.max(0, dot(n, KEY)) + 0.12, fr = Math.pow(1 - nv, 4) * mix(0.75, 0.25, lt), s = exp(-sc * sc);
  return e.map((v, i) => { let x = (c[i] * (v * 0.78 + di) + fr * [0.42, 0.52, 0.66][i] + s * (c[i] * 0.9 + 0.12)) * ao * mix(1, 0.86, lt); x = x * (1 + x * 0.12) / (1 + x * 0.42); return Math.pow(x, 0.8); });
}
/* ---------- camera ---------- */
const DIST = 15;
function camera(P, asp) {
  const at = [P.cx, P.cy, 0], eye = add(at, [0, sin(P.elev * RAD) * DIST, cos(P.elev * RAD) * DIST]), z = nrm(sub(eye, at)), x = nrm(cross([0, 1, 0], z)), y = cross(z, x), f = DIST / P.hs, n = 4, F = 40;
  const v = [x[0], x[1], x[2], -dot(x, eye), y[0], y[1], y[2], -dot(y, eye), z[0], z[1], z[2], -dot(z, eye)], a = (F + n) / (n - F), b = 2 * F * n / (n - F);
  const vp = [0, 1, 2, 3].map(i => v[i] * f / asp).concat([0, 1, 2, 3].map(i => v[4 + i] * f), [0, 1, 2, 3].map(i => v[8 + i] * a + (i === 3 ? b : 0)), [0, 1, 2, 3].map(i => -v[8 + i]));
  return { eye, vp, z, x, y, p: q => { const w = vp[12] * q[0] + vp[13] * q[1] + vp[14] * q[2] + vp[15]; return [(vp[0] * q[0] + vp[1] * q[1] + vp[2] * q[2] + vp[3]) / w, (vp[4] * q[0] + vp[5] * q[1] + vp[6] * q[2] + vp[7]) / w, (vp[8] * q[0] + vp[9] * q[1] + vp[10] * q[2] + vp[11]) / w, w]; } };
}
/* list of soft light lines: seams, eyes, sparks. Shared by both renderers. */
function lights(ps, ex, cam) {
  const L = [], B = ps.b;
  for (const s of MODEL.strips) {
    const o = s.b * 16, m = B.subarray(o, o + 12), g = B[o + 12], sw = B[o + 13]; let vis = 1;
    const p = pt(m, s.p), q = pt(m, s.q);
    if (s.n) { const n = nrm(sub(pt(m, add(s.p, s.n)), p)); vis = smooth(-0.05, 0.4, dot(n, nrm(sub(cam.eye, p)))); if (vis <= 0) continue; }
    const pk = sw > -0.3 && sw < 1.3 ? 1 : 0, a = s.k * vis * (0.20 + 0.42 * Math.max(0, g - 0.6) + 0.25 * pk);
    L.push([add(p, cam.z, 0.05), add(q, cam.z, 0.05), s.eye && B[o + 14] ? lerp3(s.c, [0.99, 0.66, 0], B[o + 14]) : s.c, Math.min(a, 0.95), s.w * 1.6 + 0.07 + 0.04 * Math.min(g, 3)]);
  }
  for (const s of ex.sparks) {
    const o = ps.pos[s.key]; if (!o) continue; const a = rnd(s.seed) * 2 * PI, e = rnd(s.seed + 0.3) * 1.5 - 0.25, sp = 1.2 + 2.6 * rnd(s.seed + 0.7), life = 0.22 + 0.33 * rnd(s.seed + 0.9); if (s.tau > life) continue;
    const v = [cos(a) * sp * 0.8, e * sp, Math.abs(sin(a)) * sp * 0.7 + 0.4], at = t => [o[0] + v[0] * t, o[1] + v[1] * t - 3.6 * t * t, o[2] + v[2] * t], c = s.seed % 3 === 0 ? [1, 1, 1] : LIT[s.ci].map(x => mix(x, 1, 0.45));
    L.push([at(Math.max(0, s.tau - 0.05)), at(s.tau), c, 1.6 * (1 - s.tau / life), 0.045]);
  }
  return L;
}

/* ---------- renderer 1: WebGL2 ---------- */
function glRenderer(cv) {
  const gl = cv.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: true, preserveDrawingBuffer: true, powerPreference: 'low-power' }); if (!gl) return null;
  let pr, gp, tex, va, vb, gb, U, G;
  const prog = (v, f) => { const p = gl.createProgram(); [[gl.VERTEX_SHADER, v], [gl.FRAGMENT_SHADER, f]].forEach(([t, s]) => { const h = gl.createShader(t); gl.shaderSource(h, s); gl.compileShader(h); if (!gl.getShaderParameter(h, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(h)); gl.attachShader(p, h); }); gl.linkProgram(p); return p; };
  function init() {
    pr = prog(VS, FS); gp = prog(GV, GF); U = n => gl.getUniformLocation(pr, n); G = { VP: U('VP'), E: U('E'), S: U('S'), Lt: U('Lt'), T: U('T'), gLt: gl.getUniformLocation(gp, 'Lt') };
    va = gl.createVertexArray(); gl.bindVertexArray(va); gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, MODEL.v, gl.STATIC_DRAW);
    [[0, 3, 0], [1, 3, 3], [2, 4, 6], [3, 3, 10], [4, 1, 13]].forEach(([l, n, o]) => { gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, n, gl.FLOAT, false, 56, o * 4); });
    vb = gl.createVertexArray(); gl.bindVertexArray(vb); gb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, gb); [0, 1, 2].forEach(l => { gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, 4, gl.FLOAT, false, 48, l * 16); });
    tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex); [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER].forEach(p => gl.texParameteri(gl.TEXTURE_2D, p, gl.NEAREST));
  }
  init();
  function soft(list, lt) { // each light: a quad around a line, in pixels
    if (!list.length) return; const D = new Float32Array(list.length * 72); let k = 0; const W = cv.width / 2, H = cv.height / 2;
    for (const [a, b, c, al, r] of list) { const X = a[0] * W, Y = a[1] * H; let dx = b[0] * W - X, dy = b[1] * H - Y, l = hyp(dx, dy); if (l < 1e-3) { dx = 1; dy = 0; l = 0; } else { dx /= l; dy /= l; } for (const [u, v] of [[-r, -r], [l + r, -r], [l + r, r], [-r, -r], [l + r, r], [-r, r]]) { D.set([(X + dx * u - dy * v) / W, (Y + dy * u + dx * v) / H, Math.min(a[2], b[2]), 1, u, v, l, r, c[0], c[1], c[2], al], k); k += 12; } }
    gl.bindVertexArray(vb); gl.bindBuffer(gl.ARRAY_BUFFER, gb); gl.bufferData(gl.ARRAY_BUFFER, D, gl.DYNAMIC_DRAW); gl.useProgram(gp); gl.uniform1f(G.gLt, lt); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false); gl.drawArrays(gl.TRIANGLES, 0, k / 12); gl.depthMask(true); gl.disable(gl.BLEND);
  }
  return {
    kind: 'webgl2', gl, reinit: init,
    draw(ps, ex, cam, lt, shadow) {
      gl.viewport(0, 0, cv.width, cv.height); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.disable(gl.DEPTH_TEST);
      if (shadow) soft(shadow, lt); gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.enable(gl.CULL_FACE);
      gl.useProgram(pr); gl.bindVertexArray(va); gl.bindTexture(gl.TEXTURE_2D, tex); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, 4, MODEL.nb, 0, gl.RGBA, gl.FLOAT, ps.b);
      gl.uniformMatrix4fv(G.VP, true, new Float32Array(cam.vp)); gl.uniform3fv(G.E, cam.eye); gl.uniform1f(G.S, ex.scan); gl.uniform1f(G.Lt, lt); gl.drawArrays(gl.TRIANGLES, 0, MODEL.count);
      gl.disable(gl.CULL_FACE); const f = cam.vp[5] ? cv.height / 2 * (DIST / cam.hs) : 1;
      soft(lights(ps, ex, cam).map(([a, b, c, al, r]) => { const p = cam.p(a), q = cam.p(b); return [p, q, c, al, r * f / p[3]]; }), lt); gl.flush();
    }
  };
}
/* ---------- renderer 2: no WebGL. A small z-buffer painter in plain JavaScript, 4 samples for each pixel ---------- */
function softRenderer(cv) {
  const cx = cv.getContext('2d'), oc = document.createElement('canvas'), ox = oc.getContext('2d'); let im, px, zb, w = 0, h = 0;
  return {
    kind: 'software',
    draw(ps, ex, cam, lt, shadow) {
      const W = cv.width * 2, H = cv.height * 2; if (W !== w || H !== h) { w = oc.width = W; h = oc.height = H; im = ox.createImageData(W, H); px = new Uint32Array(im.data.buffer); zb = new Float32Array(W * H); }
      px.fill(0); zb.fill(9); const v = MODEL.v, B = ps.b, m = cam.vp, S = new Float64Array(9), Wd = new Float64Array(9);
      for (let i = 0; i < v.length; i += 42) {
        for (let k = 0; k < 3; k++) { const a = i + k * 14, o = v[a + 13] * 16, x = v[a], y = v[a + 1], z = v[a + 2], X = B[o] * x + B[o + 1] * y + B[o + 2] * z + B[o + 3], Y = B[o + 4] * x + B[o + 5] * y + B[o + 6] * z + B[o + 7], Z = B[o + 8] * x + B[o + 9] * y + B[o + 10] * z + B[o + 11], q = m[12] * X + m[13] * Y + m[14] * Z + m[15]; Wd[k * 3] = X; Wd[k * 3 + 1] = Y; Wd[k * 3 + 2] = Z; S[k * 3] = ((m[0] * X + m[1] * Y + m[2] * Z + m[3]) / q * 0.5 + 0.5) * W; S[k * 3 + 1] = (0.5 - (m[4] * X + m[5] * Y + m[6] * Z + m[7]) / q * 0.5) * H; S[k * 3 + 2] = (m[8] * X + m[9] * Y + m[10] * Z + m[11]) / q; }
        const ar = (S[3] - S[0]) * (S[7] - S[1]) - (S[6] - S[0]) * (S[4] - S[1]); if (ar >= -0.02) continue;
        const o = v[i + 13] * 16, nx = v[i + 3] + v[i + 17] + v[i + 31], ny = v[i + 4] + v[i + 18] + v[i + 32], nz = v[i + 5] + v[i + 19] + v[i + 33]; let c;
        if (v[i + 10] > 0.5) { const hu = B[o + 14], cr = mix(v[i + 6], Math.max(v[i + 8] * 1.19, v[i + 6]), hu), cg = mix(v[i + 7], v[i + 7] * 0.84, hu), cb = mix(v[i + 8], v[i + 6] * 0.62, hu); const g = B[o + 12], s = ((v[i + 12] + v[i + 26] + v[i + 40]) / 3 - B[o + 13]) * 3, k = exp(-s * s) * 0.9, u = 0.62 + 0.38 * Math.min(g, 1.4), p = Math.max(g - 1, 0) * 0.22; c = [cr * u + p + k, cg * u + p + k, cb * u + p + k]; }
        else { const n = nrm([B[o] * nx + B[o + 1] * ny + B[o + 2] * nz, B[o + 4] * nx + B[o + 5] * ny + B[o + 6] * nz, B[o + 8] * nx + B[o + 9] * ny + B[o + 10] * nz]), q = [(Wd[0] + Wd[3] + Wd[6]) / 3, (Wd[1] + Wd[4] + Wd[7]) / 3, (Wd[2] + Wd[5] + Wd[8]) / 3]; c = shade(n, nrm(sub(cam.eye, q)), [v[i + 6], v[i + 7], v[i + 8]], v[i + 9], v[i + 11], lt, (q[0] - q[1] * 0.45 - ex.scan) * 2.6); }
        const col = 0xff000000 | Math.min(255, c[2] * 255) << 16 | Math.min(255, c[1] * 255) << 8 | Math.min(255, c[0] * 255);
        const y0 = Math.max(0, Math.ceil(Math.min(S[1], S[4], S[7]) - 0.5)), y1 = Math.min(H - 1, Math.floor(Math.max(S[1], S[4], S[7]) - 0.5)), dzx = ((S[5] - S[2]) * (S[7] - S[1]) - (S[8] - S[2]) * (S[4] - S[1])) / ar, dzy = ((S[8] - S[2]) * (S[3] - S[0]) - (S[5] - S[2]) * (S[6] - S[0])) / ar;
        for (let y = y0; y <= y1; y++) {
          const Y = y + 0.5; let a = 1e9, b = -1e9; for (let k = 0; k < 9; k += 3) { const l = (k + 3) % 9, ya = S[k + 1], yb = S[l + 1]; if ((ya <= Y) !== (yb <= Y)) { const x = S[k] + (Y - ya) / (yb - ya) * (S[l] - S[k]); if (x < a) a = x; if (x > b) b = x; } }
          const xa = Math.max(0, Math.ceil(a - 0.5)), xb = Math.min(W - 1, Math.floor(b - 0.5)); let z = S[2] + (xa + 0.5 - S[0]) * dzx + (Y - S[1]) * dzy, j = y * W + xa; for (let x = xa; x <= xb; x++, j++, z += dzx) if (z < zb[j]) { zb[j] = z; px[j] = col; }
        }
      }
      ox.putImageData(im, 0, 0); cx.clearRect(0, 0, cv.width, cv.height); const w2 = cv.width / 2, h2 = cv.height / 2, f = h2 * DIST / cam.hs;
      if (shadow) for (const [a, b, , al, r] of shadow) { const X = (a[0] + b[0]) / 2 * w2 + w2, Y = h2 - (a[1] + b[1]) / 2 * h2, l = Math.abs(b[0] - a[0]) * w2 / 2 + r; cx.save(); cx.translate(X, Y); cx.scale(1, r / l); const g = cx.createRadialGradient(0, 0, 0, 0, 0, l); g.addColorStop(0, 'rgba(0,0,0,' + al * 0.8 + ')'); g.addColorStop(1, 'rgba(0,0,0,0)'); cx.fillStyle = g; cx.fillRect(-l, -l, 2 * l, 2 * l); cx.restore(); }
      cx.imageSmoothingQuality = 'medium'; cx.drawImage(oc, 0, 0, cv.width, cv.height); cx.lineCap = 'round'; cx.globalCompositeOperation = lt ? 'source-over' : 'lighter';
      for (const [a, b, c, al, r] of lights(ps, ex, cam)) { const p = cam.p(a), q = cam.p(b), R = r * f / p[3]; const X = Math.round((p[0] + 1) * cv.width) | 0, Y = Math.round((1 - p[1]) * cv.height) | 0; if (X >= 0 && Y >= 0 && X < W && Y < H && zb[Y * W + X] < p[2] - 0.004) continue; const s = c.map(x => Math.round(Math.min(1, x) * 255)).join(','); cx.beginPath(); cx.moveTo((p[0] + 1) * w2, (1 - p[1]) * h2); cx.lineTo((q[0] + 1) * w2 + 0.01, (1 - q[1]) * h2); for (const [k, o] of [[1.5, 0.12], [0.8, 0.2]]) { cx.lineWidth = Math.max(0.5, R * k); cx.strokeStyle = 'rgba(' + s + ',' + Math.min(1, al * o) + ')'; cx.stroke(); } }
      cx.globalCompositeOperation = 'source-over';
    }
  };
}
/* ---------- the character on a page ---------- */
let ready = false;
function setup() {
  if (ready) return; MODEL = buildModel(); ready = true;
  /* the case stands on the ground, in the middle */
  const P = Object.assign({}, MODES.case, { yaw: 0 }), b = pose(P, blank()).b; let x0 = 9, x1 = -9, y0 = 9; const v = MODEL.v, keep = new Set(); for (let i = 0; i < 6; i++) ['Sr', 'Dr', 'Sl', 'Dl'].forEach(n => keep.add(MODEL.bones[n[0] + i + n[1]]));
  for (let i = 0; i < v.length; i += 14) if (keep.has(v[i + 13])) { const m = b.subarray(v[i + 13] * 16, v[i + 13] * 16 + 12), q = pt(m, [v[i], v[i + 1], v[i + 2]]); x0 = Math.min(x0, q[0]); x1 = Math.max(x1, q[0]); y0 = Math.min(y0, q[1]); }
  MODES.case.rx = -(x0 + x1) / 2; MODES.case.ry = -y0 + 0.02;
}
function mount(host, opt = {}) {
  setup(); const o = Object.assign({ mode: 'case', theme: 'dark', calm: null, idle: true, fit: true, shadow: true, renderer: 'auto', maxRatio: 2 }, opt);
  let cv = document.createElement('canvas'); cv.setAttribute('role', 'img'); cv.style.cssText = 'display:block;width:100%;height:100%'; host.appendChild(cv);
  const mq = root.matchMedia ? matchMedia('(prefers-reduced-motion: reduce)') : { matches: false }, calm = () => o.calm === null ? mq.matches : o.calm;
  let R = null; if (o.renderer !== 'software') { try { R = glRenderer(cv); } catch (e) { R = null; } } if (!R) { if (o.renderer !== 'software') { const n = cv.cloneNode(); cv.replaceWith(n); cv = n; } R = softRenderer(cv); }
  let mode = o.mode, cur = Object.assign({}, MODES[mode]), ch = null, act = null, queue = [], raf = 0, timer = 0, seen = true, dead = false, ratio = 1, turn = 0, idleN = 0, list = null; const lk = { face: o.face || 1, hue: o.hue || 0, gaze: o.gaze || 0 }, go2 = Object.assign({}, lk); let lkT = 0; const st = { frames: 0, ms: [], work: [] };
  const label = () => cv.setAttribute('aria-label', { case: 'caddis, closed case', builder: 'caddis, builder', flight: 'caddis, in flight' }[mode]); label();
  function size() { const r = host.getBoundingClientRect(), d = Math.min(root.devicePixelRatio || 1, o.maxRatio) * ratio, w = Math.max(1, Math.round(r.width * d)), h = Math.max(1, Math.round(r.height * d)); if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; } }
  function frame(P, ex) {
    size(); const asp = cv.width / cv.height, Q = Object.assign({}, P); if (!o.fit) { Q.cx = -0.3; Q.cy = 2.2; Q.hs = 2.75; } if (o.view) Object.assign(Q, o.view); if (asp < 1.12) Q.hs *= 1.12 / asp; ex.yaw = (ex.yaw || 0) + turn; ex.face = lk.face; ex.hue = lk.hue; ex.headp = (ex.headp || 0) - lk.gaze * 9 * P.head; ex.gy = clamp((ex.gy || 0) - lk.gaze * 0.55, -1, 1); ex.gx = clamp((ex.gx || 0) + lk.gaze * 0.2 * lk.face, -1, 1); Q.cx *= lk.face; LOCKS.cur = ex.lockKey;
    const ps = pose(Q, ex), cam = camera(Q, asp); cam.hs = Q.hs; let sh = null; if (o.shadow) { const c = cam.p([Q.mid || 0, 0, 0]), l = Q.sh / Q.hs / asp, a = 0.5 * exp(-Math.max(0, P.ry - 1.0) * 0.55) * (o.theme === 'light' ? 0.55 : 1); const r = 0.2 * cv.height / 2 / Q.hs * 1.9; sh = [[[c[0] - l * 0.8, c[1], 0], [c[0] + l * 0.8, c[1], 0], [-1, 0, 0], a, r]]; }
    R.draw(ps, ex, cam, o.theme === 'light' ? 1 : 0, sh); st.frames++;
  }
  /* the antennae and the eyes follow the pointer when it is near: a small spring, still again soon after */
  const fw = { x: 0, y: 0, a: 0, va: 0, s: 0, vs: 0, gx: 0, gy: 0, t: 0, on: false };
  function point(e) { if (calm() || dead || !seen || !o.follow) return; const r = host.getBoundingClientRect(), X = (e.clientX - r.left - r.width * (0.5 + 0.22 * go2.face)) / 260, Y = (e.clientY - r.top - r.height * 0.45) / 220, near = hyp(X, Y) < 1.6 && e.type !== 'pointerleave'; if (!near && !fw.on) return; fw.on = near; fw.x = near ? clamp(X, -1, 1) : 0; fw.y = near ? clamp(Y, -1, 1) : 0; go(); }
  function spring(now, ex) {
    if (calm()) return false; const dt = fw.t ? Math.min(0.034, (now - fw.t) / 1000) : 0.016, fc = lk.face; fw.t = now;
    for (let i = 0; i < 2; i++) { const h = dt / 2; fw.va += ((-fw.x * fc * 15 - fw.y * 9 - fw.a) * 90 - fw.va * 7) * h; fw.a += fw.va * h; fw.vs += ((fw.x * 7 - fw.s) * 90 - fw.vs * 7) * h; fw.s += fw.vs * h; } const k = Math.min(1, dt * 11); fw.gx += (fw.x - fw.gx) * k; fw.gy += (-fw.y - fw.gy) * k;
    ex.ant = (ex.ant || 0) + fw.a; ex.ants = (ex.ants || 0) + fw.s; const q = 1 - Math.min(1, Math.abs(ex.gx || 0) + Math.abs(ex.gy || 0)); ex.gx = (ex.gx || 0) + fw.gx * q; ex.gy = (ex.gy || 0) + fw.gy * 0.9 * q; ex.heady = (ex.heady || 0) + 7 * fw.gx * fc * q; ex.headp = (ex.headp || 0) + 5 * fw.gy * q;
    const mv = Math.abs(fw.va) + Math.abs(fw.vs) > 0.6 || Math.abs(fw.x - fw.gx) + Math.abs(-fw.y - fw.gy) > 0.01; if (!mv) fw.t = 0; return mv;
  }
  function look(now) { let more = false; const dt = lkT ? Math.min(0.05, (now - lkT) / 1000) : 0.016; for (const k in lk) { const d = go2[k] - lk[k]; if (Math.abs(d) < 0.004 || calm()) lk[k] = go2[k]; else { lk[k] += Math.sign(d) * Math.min(Math.abs(d), dt * (k === 'face' ? 3.4 : 2.6)); more = true; } } lkT = more ? now : 0; return more; }
  function state(now) { // the picture at this moment; more = still moving
    const ex = blank(); let P = cur, more = false;
    if (ch) { const t = (now - ch.t0) / 1000 * ch.rate; P = between(ch.from, MODES[ch.to], ch.name, Math.min(t, PLAN[ch.name].T)); fxChange(ch.name, t, ex); ex.lockKey = LOCKS[ch.name][0]; more = true; if (t > PLAN[ch.name].T + 0.62) { cur = Object.assign({}, MODES[ch.to]); P = cur; const d = ch.done, woke = ch.name === 'case>builder' && !queue.length && o.idle; ch = null; d && d(); next(now); if (woke && !ch && !act) { clearTimeout(timer); act = { n: 'stretch', t0: now }; } more = true; } else if (t < PLAN[ch.name].T) cur = P; }
    else if (act) { const s = (now - act.t0) / 1000, [T, f] = ACTS[act.n]; if (s >= T) { act = null; next(now); more = !!(ch || act); } else { f(s / T, s, ex); more = true; } }
    return { P, ex, more };
  }
  function next(now) { const q = queue.shift(); if (q) { if (q.act) act = { n: q.act, t0: now }; else begin(q, now); } else plan(); }
  function begin(q, now) { const from = mode; if (q.to === from) { q.done && q.done(); return next(now); } ch = { name: from + '>' + q.to, from: Object.assign({}, MODES[from]), to: q.to, t0: now, rate: q.rate || 1, done: q.done }; mode = q.to; act = null; label(); host.dispatchEvent(new CustomEvent('caddismode', { detail: mode })); }
  let last = 0, odd = 0; function loop(now) { raf = 0; if (dead || !seen || document.hidden) return; if ((o.half || act && act.slow && !ch) && (odd ^= 1)) { raf = requestAnimationFrame(loop); return; } const t = performance.now(), s = state(now); if (look(now)) s.more = true; if (o.follow && spring(now, s.ex)) s.more = true; frame(s.P, s.ex); if (R.gl && st.sync) R.gl.readPixels(0, 0, 1, 1, R.gl.RGBA, R.gl.UNSIGNED_BYTE, new Uint8Array(4)); const w = performance.now() - t; st.work.push(w); if (last) st.ms.push(now - last); if (st.ms.length > 900) { st.ms.shift(); st.work.shift(); }
    /* slow computer: fewer pixels while it moves, full size again when it stands still */
    if (o.adapt !== false && !o.half && !(act && act.slow) && last && st.ms.length > 8) { const m = st.ms.slice(-8).reduce((a, b) => a + b) / 8; if (m > 34 && ratio > 0.5) { ratio *= 0.8; st.ms.length = 0; } }
    if (s.more) { last = now; raf = requestAnimationFrame(loop); } else { last = 0; if (ratio !== 1) { ratio = 1; frame(s.P, s.ex); } } }
  const go = () => { if (!raf && !dead) raf = requestAnimationFrame(loop); };
  function plan() { clearTimeout(timer); if (!o.idle || calm() || dead) return; const n = list || IDLE[mode]; if (!n.length) return; timer = setTimeout(() => { if (seen && !document.hidden && !ch && !act) { act = { n: n[idleN++ % n.length], t0: performance.now(), slow: true }; go(); } }, mode === 'flight' ? 900 : (o.pause || 8000) + 4000 * rnd(idleN + 3)); }
  const api = {
    canvas: cv, stats: st, get mode() { return mode; }, get renderer() { return R.kind; }, get moving() { return !!(ch || act); },
    setMode(to, q = {}) { if (!MODES[to]) return Promise.resolve(); clearTimeout(timer); return new Promise(done => { const now = performance.now(); if (calm() || !seen) { ch && ch.done && ch.done(); queue.forEach(x => x.done && x.done()); ch = act = null; queue = []; mode = to; cur = Object.assign({}, MODES[to]); label(); host.dispatchEvent(new CustomEvent('caddismode', { detail: mode })); go(); return done(); } queue.forEach(x => x.done && x.done()); queue = []; const at = mode, path = (at === 'case' && to === 'flight') || (at === 'flight' && to === 'case') ? ['builder', to] : [to]; path.forEach((m, i) => queue.push({ to: m, rate: (q.rate || 1) * (path.length > 1 ? 1.35 : 1), done: i === path.length - 1 ? done : null })); if (!ch) { act = null; next(now); } go(); }); },
    play(n) { if (!ACTS[n] || calm() || ch) return; clearTimeout(timer); act = { n, t0: performance.now() }; go(); },
    view(v) { o.view = v; }, setTheme(t) { o.theme = t; go(); }, setCalm(c) { o.calm = c; if (calm()) { act = null; clearTimeout(timer); endNow(); } else plan(); go(); },
    /* face 1 or -1 (right, left), hue 0 or 1 (cyan, amber eye), gaze 0 to 1 (looks down) */
    look(v) { Object.assign(go2, v); go(); }, idle(l, pause) { list = l; if (pause) o.pause = pause; if (!ch && !act) plan(); },
    turn(d) { turn = d; go(); }, get angle() { return turn; }, redraw: go,
    /* draw one exact moment of a change or an action, for pictures */
    seek(name, t) { cancelAnimationFrame(raf); raf = 0; clearTimeout(timer); const ex = blank(); let P; if (PLAN[name]) { const [a, b] = name.split('>'), s = t * (PLAN[name].T + 0.4); P = between(MODES[a], MODES[b], name, Math.min(s, PLAN[name].T)); fxChange(name, s, ex); ex.lockKey = LOCKS[name][0]; } else { const [m, a] = name.split(':'); P = MODES[m]; if (a) ACTS[a][1](t, t * ACTS[a][0], ex); } frame(P, ex); },
    destroy() { dead = true; removeEventListener('pointermove', point); document.removeEventListener('visibilitychange', onSight); mq.removeEventListener && mq.removeEventListener('change', onMotion); clearTimeout(timer); cancelAnimationFrame(raf); io && io.disconnect(); ro && ro.disconnect(); if (R.gl) { const l = R.gl.getExtension('WEBGL_lose_context'); l && l.loseContext(); } cv.remove(); }
  };
  if (R.gl) { cv.addEventListener('webglcontextlost', e => e.preventDefault()); cv.addEventListener('webglcontextrestored', () => { R.reinit(); go(); }); }
  /* the end state at once: every change that waits is done, and nobody waits for its answer */
  function endNow() { if (!ch) return; const w = [ch].concat(queue); mode = w[w.length - 1].to || mode; cur = Object.assign({}, MODES[mode]); ch = act = null; queue = []; label(); w.forEach(x => x.done && x.done()); }
  const io = root.IntersectionObserver ? new IntersectionObserver(e => { seen = e[e.length - 1].isIntersecting; if (seen) { go(); plan(); } else { clearTimeout(timer); /* out of sight */ endNow(); } }) : null; io && io.observe(host);
  const ro = root.ResizeObserver ? new ResizeObserver(() => go()) : null; ro && ro.observe(host);
  if (o.follow) addEventListener('pointermove', point, { passive: true });
  const onSight = () => { if (!document.hidden) { go(); plan(); } else clearTimeout(timer); }, onMotion = () => api.setCalm(o.calm);
  document.addEventListener('visibilitychange', onSight); mq.addEventListener && mq.addEventListener('change', onMotion);
  go(); plan(); return api;
}
root.Caddis = { mount, MODES, PLAN, BRAND, K, get tris() { setup(); return MODEL.count / 3; } };
})(window);
