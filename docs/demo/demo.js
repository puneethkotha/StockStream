/* StockStream replay terminal - client-side, no backend.
   Animates a recorded corpus + precomputed real-detector output. */
"use strict";

const COL = getComputedStyle(document.documentElement);
const C = (n) => COL.getPropertyValue(n).trim();
const WIN = 320;           // visible trailing bars
let DATA = null, sym = null, i = 0, playing = true, speed = 2;
let raf = null, lastLogIdx = -1;

const $ = (id) => document.getElementById(id);
const priceCv = $("price"), rvolCv = $("rvol");
const pctx = priceCv.getContext("2d"), rctx = rvolCv.getContext("2d");

const CANVAS_H = { price: 360, rvol: 96 };  // intended CSS heights (do not read from the attribute; setting .height mutates it)

function fitCanvas(cv, ctx, h) {
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth || cv.parentElement.clientWidth;
  cv.width = Math.round(w * dpr);
  cv.height = Math.round(h * dpr);
  cv.style.height = h + "px";
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { w, h };
}

function fmt(x, d = 2) { return x == null ? "-" : Number(x).toFixed(d); }

async function load() {
  DATA = await (await fetch("replay_data.json")).json();
  const sel = $("symbol");
  DATA.meta.symbols.forEach((s) => {
    const o = document.createElement("option");
    o.value = o.textContent = s; sel.appendChild(o);
  });
  sym = DATA.meta.symbols[0];
  buildScoreboard();
  reset();
  window.addEventListener("resize", () => draw());
  loop();
}

function buildScoreboard() {
  const sb = DATA.scoreboard, tb = $("sb").querySelector("tbody");
  const row = (name, m, cls) =>
    `<tr class="${cls}"><td>${name}</td><td>${fmt(m.recall, 2)}</td>` +
    `<td>${fmt(m.precision, 2)}</td><td>${fmt(m.false_alerts_per_day, 1)}</td>` +
    `<td>${fmt(m.f1, 2)}</td></tr>`;
  tb.innerHTML = row("static (5%/3%)", sb.static, "static") +
                 row("adaptive", sb.adaptive, "adaptive");
  $("sb-meta").textContent =
    `${sb.events} events / ${sb.symbols} symbols / ${sb.trading_days} days`;
  $("sb-note").textContent =
    `${sb.reduction}x fewer false alerts at higher recall; AUC-PR (primary sweep) ${sb.auc_pr}. ` +
    `Numbers are the real backtest output.`;
}

function reset() {
  i = 0; lastLogIdx = -1; $("log").innerHTML = "";
  $("chart-title").textContent = sym + " - price + adaptive band";
}

function seriesRange(s, a, b) {
  // base the scale on the price so the adaptive band reads as an envelope that
  // breathes around it (rather than the band defining the whole view).
  let lo = Infinity, hi = -Infinity;
  for (let k = a; k <= b; k++) {
    for (const v of [s.close[k], s.vwap[k]]) {
      if (v == null) continue; if (v < lo) lo = v; if (v > hi) hi = v;
    }
  }
  const pad = (hi - lo) * 0.35 || hi * 0.02;
  return [lo - pad, hi + pad];
}

function labelWindows(a, b) {
  const s = DATA.series[sym], out = [];
  (DATA.labels[sym] || []).forEach((ev) => {
    let sa = -1, se = -1;
    for (let k = a; k <= b; k++) {
      if (s.t[k] === ev.start) sa = k;
      if (s.t[k] === ev.end) se = k;
    }
    if (sa === -1 && se === -1) return;
    out.push({ a: sa === -1 ? a : sa, b: se === -1 ? b : se, type: ev.type });
  });
  return out;
}

function draw() {
  const s = DATA.series[sym];
  const a = Math.max(0, i - WIN + 1), b = i;
  const { w, h } = fitCanvas(priceCv, pctx, CANVAS_H.price);
  pctx.clearRect(0, 0, w, h);
  const [lo, hi] = seriesRange(s, a, Math.max(a, b));
  const n = Math.max(1, b - a);
  const X = (k) => ((k - a) / n) * (w - 8) + 4;
  const Y = (v) => h - 8 - ((v - lo) / (hi - lo || 1)) * (h - 16);

  // event shading
  labelWindows(a, b).forEach((win) => {
    pctx.fillStyle = "rgba(240,169,59,0.06)";
    pctx.fillRect(X(win.a), 0, X(win.b) - X(win.a), h);
  });

  // gridlines
  pctx.strokeStyle = C("--grid"); pctx.lineWidth = 1;
  for (let g = 0; g <= 4; g++) {
    const y = 8 + (g / 4) * (h - 16);
    pctx.beginPath(); pctx.moveTo(0, y); pctx.lineTo(w, y); pctx.stroke();
  }

  // adaptive band fill
  pctx.beginPath();
  for (let k = a; k <= b; k++) if (s.bhi[k] != null) pctx.lineTo(X(k), Y(s.bhi[k]));
  for (let k = b; k >= a; k--) if (s.blo[k] != null) pctx.lineTo(X(k), Y(s.blo[k]));
  pctx.closePath();
  pctx.fillStyle = "rgba(240,169,59,0.13)"; pctx.fill();

  // static +/-5% dashed reference (flat width)
  pctx.setLineDash([4, 4]); pctx.strokeStyle = C("--static"); pctx.lineWidth = 1;
  for (const key of ["shi", "slo"]) {
    pctx.beginPath();
    let started = false;
    for (let k = a; k <= b; k++) {
      const v = s[key][k]; if (v == null) continue;
      const y = Y(v); if (y < -20 || y > h + 20) { started = false; continue; }
      if (!started) { pctx.moveTo(X(k), y); started = true; } else pctx.lineTo(X(k), y);
    }
    pctx.stroke();
  }
  pctx.setLineDash([]);

  // vwap
  pctx.beginPath(); pctx.strokeStyle = C("--muted"); pctx.lineWidth = 1;
  for (let k = a; k <= b; k++) if (s.vwap[k] != null) pctx.lineTo(X(k), Y(s.vwap[k]));
  pctx.globalAlpha = 0.5; pctx.stroke(); pctx.globalAlpha = 1;

  // price
  pctx.beginPath(); pctx.strokeStyle = C("--price"); pctx.lineWidth = 1.6;
  for (let k = a; k <= b; k++) if (s.close[k] != null) pctx.lineTo(X(k), Y(s.close[k]));
  pctx.stroke();

  // static fired markers (grey ticks at bottom) - shows the flood
  pctx.fillStyle = C("--static");
  for (let k = a; k <= b; k++) if (s.sf[k]) pctx.fillRect(X(k) - 1, h - 5, 2, 5);

  // adaptive fired markers (amber dots on price) - selective
  for (let k = a; k <= b; k++) if (s.af[k]) {
    pctx.beginPath(); pctx.fillStyle = C("--amber");
    pctx.arc(X(k), Y(s.close[k]), 3, 0, Math.PI * 2); pctx.fill();
  }

  drawRvol(s, a, b);
  updateRail(s, b);
}

function drawRvol(s, a, b) {
  const { w, h } = fitCanvas(rvolCv, rctx, CANVAS_H.rvol);
  rctx.clearRect(0, 0, w, h);
  let hi = 0;
  for (let k = a; k <= b; k++) if (s.rvol[k] != null && s.rvol[k] > hi) hi = s.rvol[k];
  hi = hi || 1;
  const n = Math.max(1, b - a);
  const X = (k) => ((k - a) / n) * (w - 8) + 4;
  rctx.fillStyle = "rgba(91,141,239,0.5)";
  for (let k = a; k <= b; k++) {
    const v = s.rvol[k]; if (v == null) continue;
    const bh = (v / hi) * (h - 6);
    rctx.fillRect(X(k) - 1, h - bh, 2, bh);
  }
  rctx.fillStyle = C("--muted"); rctx.font = "10px " + C("--mono");
  rctx.fillText("rvol 5m", 4, 12);
}

function updateRail(s, k) {
  $("r-last").textContent = fmt(s.close[k], 2);
  $("r-vwap").textContent = fmt(s.vwap[k], 2);
  $("r-rvol").textContent = fmt(s.rvol[k], 5);
  $("r-z").textContent = fmt(s.rz[k], 2);
  const dr = $("r-drift");
  dr.textContent = s.dr[k] ? "REGIME SHIFT" : "stable";
  dr.classList.toggle("on", !!s.dr[k]);
  $("r-clock").textContent = s.t[k] || "-";

  if (k > lastLogIdx) {
    for (let m = lastLogIdx + 1; m <= k; m++) {
      if (s.af[m]) {
        const li = document.createElement("li");
        li.innerHTML = `<span class="sym">${sym}</span> ${s.t[m]} ` +
          `z=${fmt(s.rz[m], 1)} <span class="px">${fmt(s.close[m], 2)}</span>`;
        $("log").prepend(li);
      }
    }
    lastLogIdx = k;
  }
}

function loop() {
  if (playing && DATA) {
    const last = DATA.series[sym].close.length - 1;
    i = Math.min(last, i + speed);
    draw();
    if (i >= last) playing = false, $("play").textContent = "Replay";
  }
  raf = requestAnimationFrame(loop);
}

$("symbol").addEventListener("change", (e) => { sym = e.target.value; playing = true; $("play").textContent = "Pause"; reset(); });
$("speed").addEventListener("change", (e) => { speed = parseInt(e.target.value, 10); });
$("play").addEventListener("click", () => {
  const last = DATA.series[sym].close.length - 1;
  if (i >= last) { reset(); }
  playing = !playing; $("play").textContent = playing ? "Pause" : "Play";
});
$("restart").addEventListener("click", () => { reset(); playing = true; $("play").textContent = "Pause"; });

load();
