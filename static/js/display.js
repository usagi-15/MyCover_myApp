// 大型モニター（/display）
const audio = new AudioSync("display");
const $ = (sel) => document.querySelector(sel);
document.querySelectorAll(".track-title").forEach((el) => (el.textContent = CFG.track.title));

let current = null;
let stateAt = 0;
let coversRev = -1;
let s2Image = null;

// 自動再生が拒否されたとき（キオスクの --autoplay-policy 指定漏れなど）の保険
audio.el.addEventListener("play", () => $("#unlock").classList.add("hidden"));
$("#unlock").addEventListener("click", () => { audio.el.play().catch(() => {}); });

function render(state) {
  const screen = state.display.screen;
  $("#S1").classList.toggle("active", screen === "S1");
  $("#S2").classList.toggle("active", screen === "S2");
  if (screen === "S1" && state.covers_rev !== coversRev) {
    coversRev = state.covers_rev;
    loadCovers();
  }
  if (screen === "S2" && state.display.cover) {
    const c = state.display.cover;
    if (s2Image !== c.image_url) {
      s2Image = c.image_url;
      $("#s2-img").src = c.image_url;
      $("#cd-label").style.backgroundImage = `url("${c.image_url}")`;
    }
    $("#s2-no").textContent = fmtNo(c.jacket_no);
  }
  const wantsPlay = state.audio.owner === "display" && state.audio.playing;
  $("#unlock").classList.toggle("hidden", !(wantsPlay && audio.el.paused && audio.el.readyState >= 2));
}

// 同じジャケットが隣り合わないように、ランダムに並べる。
// 帯は2回つなげてループするので、最後と最初も隣り合わないようにする（枚数が少なくて無理なときは、なるべく離す）
function arrangeNoAdjacent(items) {
  const n = items.length;
  if (n < 2) return items.slice();
  let fallback = null;
  for (let attempt = 0; attempt < 60; attempt++) {
    const groups = new Map(); // jacket_no → { c, left }
    items.forEach((c) => {
      const g = groups.get(c.jacket_no) || { c, left: 0 };
      g.left++;
      groups.set(c.jacket_no, g);
    });
    const out = [];
    for (let k = 0; k < n; k++) {
      const remaining = n - k;
      const prev = out.length ? out[out.length - 1].jacket_no : null;
      const first = out.length ? out[0].jacket_no : null;
      let cands = [...groups.values()].filter((g) => g.left > 0 && g.c.jacket_no !== prev);
      if (k === n - 1 && cands.length > 1) cands = cands.filter((g) => g.c.jacket_no !== first);
      if (!cands.length) cands = [...groups.values()].filter((g) => g.left > 0); // どうしても無理なとき
      // 残りの半分を超えるものは先に置かないと詰むので、優先する
      const forced = cands.filter((g) => g.left * 2 > remaining);
      const pool = forced.length ? forced : cands;
      const g = pool[Math.floor(Math.random() * pool.length)];
      g.left--;
      out.push(g.c);
    }
    const bad = out.filter((c, i) => c.jacket_no === out[(i + 1) % n].jacket_no).length;
    if (bad === 0) return out;
    if (!fallback || bad < fallback.bad) fallback = { out, bad };
  }
  return fallback.out;
}

// 1段ぶんの並びを作る。同じジャケットが隣り合わないよう、どの1枚も全体の半分を超えないように枚数をそろえてから並べる
const ROW_MIN = 6; // 画面の幅を埋める枚数
function buildRow(list, all, fresh) {
  // 段のジャケットが少ないと同じ画像ばかり並ぶので、3種類に満たないときは全部のジャケットを使う
  if (new Set(list.map((c) => c.jacket_no)).size < 3) list = all.slice();
  if (!list.length) return [];
  const byNo = new Map();
  const count = new Map();
  const add = (c) => { byNo.set(c.jacket_no, c); count.set(c.jacket_no, (count.get(c.jacket_no) || 0) + 1); };
  list.forEach(add);
  // 新しいジャケット：段の枚数の 1/3 ほどを、新しいものに割り当てて足す（1枚につき最低1回）
  if (fresh.length) {
    const extra = Math.max(fresh.length, Math.floor(list.length / 3));
    for (let i = 0; i < extra; i++) add(fresh[i % fresh.length]);
  }
  const total = () => [...count.values()].reduce((a, b) => a + b, 0);
  const maxCount = () => Math.max(...count.values());
  // 枚数が足りないとき・1枚が多すぎるときは、使われた回数が少ないジャケットを足す
  while (byNo.size > 1 && (total() < ROW_MIN || maxCount() * 2 > total())) {
    const least = Math.min(...count.values());
    const cands = [...count.keys()].filter((no) => count.get(no) === least);
    add(byNo.get(cands[Math.floor(Math.random() * cands.length)]));
  }
  while (total() < ROW_MIN) add(list[0]); // 1種類しかないとき
  const items = [];
  count.forEach((n, no) => { for (let i = 0; i < n; i++) items.push(byNo.get(no)); });
  return arrangeNoAdjacent(items);
}

async function loadCovers() {
  const res = await fetch("/api/covers");
  const covers = await res.json(); // 新しい順
  $("#empty").classList.toggle("hidden", covers.length > 0);
  const now = Date.now() / 1000;
  const isNew = (c) => now - c.confirmed_at < CFG.highlight_new_sec;
  const fresh = covers.filter(isNew);

  // 2段に振り分け。新しいジャケットは各段に何度か入れて目立たせる
  const rows = [[], []];
  covers.forEach((c, i) => rows[i % 2].push(c));
  const build = (list) => buildRow(list, covers, fresh);
  [rows[0], rows[1]].forEach((list, r) => {
    const seq = build(list);
    const html = seq.map((c) => `
      <figure class="tile${isNew(c) ? " new" : ""}">
        <div class="t-img"><img src="${escapeHTML(c.image_url)}" alt=""></div>
        <figcaption class="t-no">${fmtNo(c.jacket_no)}</figcaption>
      </figure>`).join("");
    const track = $(r === 0 ? "#row1" : "#row2");
    track.innerHTML = html + html; // 2回並べて継ぎ目なくループ
    track.style.animationDuration = `${Math.max(seq.length, 6) * (r === 0 ? 9 : 11)}s`;
  });
}

function frame() {
  const st = current;
  if (st && st.display.screen === "S2") {
    const dur = audio.duration(st);
    const pos = audio.isOwner(st) ? audio.el.currentTime : st.audio.position;
    const pct = dur ? Math.min(100, (pos / dur) * 100) : 0;
    $("#bar-fill").style.width = pct + "%";
    $("#bar-knob").style.left = pct + "%";
    $("#s2-pos").textContent = fmtTime(pos);
    $("#s2-dur").textContent = fmtTime(dur);
    const playing = !audio.el.paused;
    $("#s2-play").classList.toggle("playing", playing);
    $("#cd").classList.toggle("spinning", playing);
  }
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

startPolling("display", audio, (state) => {
  current = state;
  stateAt = performance.now();
  render(state);
});
