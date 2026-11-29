// 机のモニター（/desk）
const audio = new AudioSync("desk");
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

let current = null;         // 最新の状態
let stateAt = 0;            // current を受け取った時刻（ms）
let lastScreen = null;
let coversRev = -1;
let covers = [];
let exIndex = 0;
let dragging = null;        // ドラッグ中の再生バー
let lastModal = null;
let lastActivity = Date.now();  // 最後にキーボード・マウスが操作された時刻
let idleAskedAt = 0;            // 「まだ続けますか？」を出した時刻
let idleSent = false;

$$(".track-title").forEach((el) => (el.textContent = CFG.track.title));

// ------------------------------------------------------------ 操作
async function act(action, body) {
  const res = await postJSON(`/api/desk/${action}`, body);
  if (res.data?.state) applyState(res.data.state);
  return res;
}

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-action]");
  if (!el || el.disabled) return;
  act(el.dataset.action);
});

$("#btn-generate").addEventListener("click", async () => {
  const text = $("#input").value.trim();
  if (!text) return;
  $("#input-error").textContent = "";
  const res = await act("generate", { input: text });
  if (!res.ok) $("#input-error").textContent = res.data?.state?.session?.notice || "もう一度お試しください。";
});

$("#input").addEventListener("input", updateInputState);
function updateInputState() {
  const len = $("#input").value.trim().length;
  const over = len > CFG.max_chars;
  $("#count").textContent = `${len} / ${CFG.max_chars}`;
  $("#count").classList.toggle("over", over);
  $("#btn-generate").disabled = len === 0 || over;
}

// 作成例カルーセル
function renderExamples() {
  const s = CFG.samples;
  if (!s.length) return;
  const at = (i) => s[(i + s.length) % s.length];
  $(".ex-main").src = at(exIndex).image_url;
  $(".ex-prev").src = at(exIndex - 1).image_url;
  $(".ex-next").src = at(exIndex + 1).image_url;
  $(".ex-text").textContent = at(exIndex).text;
}
$("#ex-prev").addEventListener("click", () => { exIndex--; renderExamples(); });
$("#ex-next").addEventListener("click", () => { exIndex++; renderExamples(); });
renderExamples();

// 再生バー：D3 は机が鳴らす。D10 は大型モニターの再生を操作する
function bindSeek(input) {
  input.addEventListener("input", () => { dragging = input; setSeekPct(input, +input.value, +input.max); });
  input.addEventListener("change", () => {
    audio.command(current, "seek", +input.value);
    dragging = null;
  });
}
bindSeek($("#d3-player .seek"));
bindSeek($("#np-seek"));
bindSeek($("#keep-seek"));

// 持ち帰り画面：再生バーを右クリックした位置をお気に入りポイントにする
$("#keep-seek").addEventListener("contextmenu", (e) => {
  e.preventDefault();
  const dur = audio.duration(current);
  if (!dur) return;
  const el = e.currentTarget;
  const r = el.getBoundingClientRect();
  const k = r.width / el.offsetWidth; // 画面全体の拡大縮小の倍率
  const half = 10 * k;                // つまみの半分の幅（つまみの中心が値の位置）
  const ratio = Math.min(1, Math.max(0, (e.clientX - r.left - half) / (r.width - 2 * half)));
  act("set_favorite", { position: ratio * dur });
});

$("#d3-player .play-btn").addEventListener("click", () => {
  audio.command(current, audio.el.paused ? "play" : "pause");
});
["#np-play", "#keep-play"].forEach((id) => $(id).addEventListener("click", () => {
  audio.command(current, current?.audio.playing ? "pause" : "play");
}));
$$("[data-skip]").forEach((b) => b.addEventListener("click", () => audio.command(current, "skip", +b.dataset.skip)));
$$("[data-audio]").forEach((b) => b.addEventListener("click", () => audio.command(current, b.dataset.audio)));

// プロンプトの表示：枠（CSS の max-height）に収まるまで文字を小さくする。改行は折り返しで自動
function setFitText(el, text) {
  text = text || "";
  if (el.dataset.text === text && el.style.fontSize) return; // 同じ文なら測り直さない
  el.dataset.text = text;
  el.textContent = text;
  fitText(el);
}
function fitText(el) {
  el.style.fontSize = "";
  el.style.lineHeight = "";
  if (!el.clientHeight) { el.style.fontSize = ""; return; } // 見えていないときは測れない
  let size = parseFloat(getComputedStyle(el).fontSize);
  const MIN = 12;
  while (el.scrollHeight > el.clientHeight + 1 && size > MIN) {
    size -= 1;
    el.style.fontSize = size + "px";
    el.style.lineHeight = size < 15 ? "1.4" : size < 18 ? "1.55" : ""; // 小さい文字は行の間も詰める
  }
}

// ------------------------------------------------------------ 管理者用（メニュー右下を長押し）
let holdTimer = null;
const adminLink = $("#admin-link");
const cancelHold = () => { clearTimeout(holdTimer); adminLink.classList.remove("holding"); };
adminLink.addEventListener("pointerdown", () => {
  adminLink.classList.add("holding");
  holdTimer = setTimeout(() => { cancelHold(); openAdmin(); }, 1500);
});
["pointerup", "pointerleave", "pointercancel"].forEach((ev) => adminLink.addEventListener(ev, cancelHold));
adminLink.addEventListener("contextmenu", (e) => e.preventDefault());

function openAdmin() {
  act("menu_close");
  showGuide(false);
  $("#ap-note").textContent = "";
  $("#admin-panel").classList.remove("hidden");
  renderAdmin(current);
}
$("#ap-close").addEventListener("click", () => $("#admin-panel").classList.add("hidden"));
function showGuide(on) {
  $("#ap-main").classList.toggle("hidden", on);
  $("#ap-guide").classList.toggle("hidden", !on);
  if (on) $(".ap-guide-body").scrollTop = 0;
}
$("#ap-guide-open").addEventListener("click", () => showGuide(true));
$("#ap-guide-back").addEventListener("click", () => showGuide(false));

async function adminPost(action, body) {
  try {
    const res = await fetch(`/admin/api/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const data = await res.json().catch(() => null);
    if (!res.ok) throw new Error(data?.error || res.status);
    $("#ap-note").classList.remove("warn");
    return data;
  } catch (e) {
    $("#ap-note").textContent = /^\d+$/.test(e.message)
      ? "操作できませんでした。管理者用の操作は、展示PC（http://127.0.0.1:5000/desk）で開いたときだけ使えます。"
      : e.message;
    $("#ap-note").classList.add("warn");
    return null;
  }
}
$("#ap-mute").addEventListener("click", () => adminPost("sound", { muted: !current?.sound?.muted }));
$("#ap-auto").addEventListener("click", () => adminPost("auto_backup", { on: !current?.backup?.auto }));
$("#ap-backup-now").addEventListener("click", async () => {
  const b = $("#ap-backup-now");
  b.disabled = true; b.textContent = "バックアップ中…";
  const r = await adminPost("backup_now");
  b.disabled = false; b.textContent = "今すぐバックアップ";
  if (r) { $("#ap-note").textContent = `バックアップしました（${r.backup?.last_at || ""}）`; }
});
// 詳しい管理ページ：展示PCのアドレス（http://127.0.0.1:ポート/admin）で開く。
// 机の画面を別の端末や別のアドレスで開いていても、管理ページは展示PC（localhost）からしか開けないため
const ADMIN_URL = `http://127.0.0.1:${location.port || 5000}/admin`;
$("#ap-admin").textContent = `詳しい管理ページ（${ADMIN_URL}）`;
$("#ap-admin").addEventListener("click", () => {
  if (window.MYCOVER_PREVIEW) {
    $("#ap-note").textContent = `プレビューでは開けません。展示PCの Chrome で ${ADMIN_URL.replace(/:\d+\//, ":5000/")} を開いてください。`;
    return;
  }
  location.href = ADMIN_URL;
});

function renderAdmin(state) {
  if (!state || $("#admin-panel").classList.contains("hidden")) return;
  const snd = state.sound || { muted: false };
  const playing = state.audio.owner && state.audio.playing;
  const who = { desk: "机", display: "大型モニター" }[state.audio.owner] || "";
  $("#ap-state").textContent = `BGM：${snd.muted ? "止まっています" : playing ? `流れています（${who}）` : "流れていません"}　／　机 ${state.desk.screen}・大型モニター ${state.display.screen}`;
  $("#ap-mute").textContent = snd.muted ? "BGM を流す" : "BGM を止める";
  const bk = state.backup || {};
  $("#ap-auto").textContent = bk.auto ? "自動バックアップ：オン（押すとオフ）" : "自動バックアップ：オフ（押すとオン）";
  $("#ap-auto").classList.toggle("primary", !!bk.auto);
  $("#ap-backup-state").textContent =
    `最後のバックアップ：${bk.last_at || "まだありません"}${bk.last_error ? `（失敗：${bk.last_error}）` : ""}　／　保存先：${bk.dir || "-"}　／　自動は10分ごと＋ジャケットが完成するたび`;
}

// ------------------------------------------------------------ 描画
function screenGroup(screen) {
  if (screen === "D1" || screen === "D2") return screen;
  if (screen === "D9" || screen === "D10") return "gallery";
  return "make";
}

function applyState(state) {
  current = state;
  stateAt = performance.now();
  render(state);
}

function render(state) {
  const screen = state.desk.screen;
  const modal = state.desk.modal;
  const changed = screen !== lastScreen;

  $$(".screen").forEach((el) => el.classList.toggle("active", el.id === screenGroup(screen)));
  $$(".step").forEach((el) => el.classList.toggle("active", el.id === screen));
  const tab = screen.startsWith("D6") || screen.startsWith("D7") ? "D6" : screen;
  $$(".tab").forEach((el) => el.classList.toggle("active", el.dataset.tab === tab));
  $(".d3-only").classList.toggle("hidden", screen !== "D3");
  $(".home-link").classList.toggle("hidden", screen === "D7a" || screen === "D7b");
  $("#keep-player").classList.toggle("hidden", !["D6", "D7a", "D7b"].includes(screen));

  const idle = ["D1", "D2", "D9"].includes(screen);
  $("#hamburger").classList.toggle("show", idle && modal !== "menu");
  $("#menu").classList.toggle("hidden", modal !== "menu");
  $("#menu-home").classList.toggle("hidden", screen === "D1");
  $("#abort").classList.toggle("hidden", modal !== "abort");
  $("#idle").classList.toggle("hidden", modal !== "idle");
  if (modal === "idle" && lastModal !== "idle") { idleAskedAt = Date.now(); idleSent = false; }
  lastModal = modal;

  const s = state.session;
  if (changed && screen === "D3") {
    $("#input").value = s?.input || "";
    $("#input-error").textContent = s?.notice || "";
    updateInputState();
    setTimeout(() => $("#input").focus(), 50);
  }
  if (screen === "D4" && s) {
    setFitText($("#D4 .session-input"), s.input);
    const err = s.status === "error";
    $("#gen-error").classList.toggle("hidden", !err);
    $("#countdown").classList.toggle("hidden", err);
    $(".pressing").classList.toggle("failed", err);
  }
  if (screen === "D5" && s) {
    if ($("#d5-img").getAttribute("src") !== s.image_url) $("#d5-img").src = s.image_url;
    setFitText($("#d5-input"), s.image_input);
  }
  if (screen === "D6") {
    const none = state.cards_left <= 0;
    $("#choice-card").disabled = none;
    $("#choice-card .sold-out").classList.toggle("hidden", !none);
  }
  if (changed && screen === "D7a" && state.result) {
    $("#qr").src = "/api/qr?data=" + encodeURIComponent(state.result.mobile_url);
  }
  if (screen === "D7b" && state.result?.card_no != null) {
    const no = fmtNo(state.result.card_no, CFG.numbering.card_digits);
    $("#card-no-head").textContent = no;
    $("#card-no-figure").textContent = no;
  }
  if ((screen === "D9" || screen === "D10") && state.covers_rev !== coversRev) {
    coversRev = state.covers_rev;
    loadCovers();
  }
  $("#D10").classList.toggle("hidden", screen !== "D10");
  if (screen === "D10" && state.display.cover) {
    const c = state.display.cover;
    if ($("#np-img").getAttribute("src") !== c.image_url) $("#np-img").src = c.image_url;
    setFitText($("#np-input"), c.input);
    $("#np-no").textContent = fmtNo(c.jacket_no);
    $("#np-fav").disabled = c.favorite_sec == null;
  }
  renderAdmin(state);
  lastScreen = screen;
}

async function loadCovers() {
  const res = await fetch("/api/covers");
  covers = await res.json();
  const grid = $("#gallery-grid");
  grid.innerHTML = covers.map((c) => `
    <button class="g-item" data-jacket="${c.jacket_no}">
      <img class="g-img cover" src="${escapeHTML(c.image_url)}" alt="" loading="lazy">
      <span class="g-no">${fmtNo(c.jacket_no)}</span>
    </button>`).join("");
  $("#gallery-empty").classList.toggle("hidden", covers.length > 0);
}
$("#gallery-grid").addEventListener("click", (e) => {
  const item = e.target.closest("[data-jacket]");
  if (item) act("gallery_select", { jacket_no: +item.dataset.jacket });
});

// ------------------------------------------------------------ 無操作タイムアウト
// 操作が timeouts.idle_sec 秒ないと、サーバーに知らせる（ホームへ戻す／「まだ続けますか？」を出す）
["pointerdown", "pointermove", "keydown", "wheel", "input"].forEach((ev) =>
  document.addEventListener(ev, () => { lastActivity = Date.now(); idleSent = false; }, { passive: true }));

const TIMEOUT_SCREENS = ["D2", "D3", "D4", "D5", "D6", "D7a", "D7b", "D9", "D10"];
function checkIdle() {
  const st = current;
  if (!st) return;
  const t = CFG.timeouts;
  const now = Date.now();
  if (st.desk.modal === "idle") {
    const remain = Math.max(0, Math.ceil(t.confirm_sec - (now - idleAskedAt) / 1000));
    $("#idle-remain").textContent = remain;
    if (remain <= 0 && !idleSent) { idleSent = true; act("idle_abort"); }
    return;
  }
  if (st.session?.status === "generating") { lastActivity = now; return; } // 生成を待つ間は数えない
  if (!TIMEOUT_SCREENS.includes(st.desk.screen) || st.desk.modal === "abort") return;
  if (now - lastActivity > t.idle_sec * 1000 && !idleSent) {
    idleSent = true;
    act("idle_timeout");
  }
}
setInterval(checkIdle, 500);

// D7a・D7b：公式ジャケット・MV の公開日（config.json の release）
function releaseText() {
  const r = CFG.release;
  const fmt = (iso) => {
    if (!iso) return "近日公開";
    const d = new Date(new Date(iso).getTime() + 9 * 3600e3); // 日本時間で表示
    return `${d.getUTCMonth() + 1}月${d.getUTCDate()}日（${"日月火水木金土"[d.getUTCDay()]}）公開`;
  };
  return `公式ジャケット　${fmt(r.official_jacket_at)}\nMV　${fmt(r.mv_at)}\nページで「あなた盤」と「公式盤」を見比べられます`;
}
$$(".release-note").forEach((el) => { el.textContent = releaseText(); });

// 大型モニターで鳴っている曲の再生バー（D6・D7・D10）。報告（0.5秒ごと）の間を補間する
function remotePlayer(st, prefix, fav) {
  const a = st.audio;
  const dur = audio.duration(st);
  let pos = a.position + (a.playing ? (performance.now() - stateAt) / 1000 : 0);
  if (dur) pos = a.loop ? pos % dur : Math.min(pos, dur);
  const seek = $(`#${prefix}-seek`);
  seek.max = dur || 0;
  if (dragging !== seek) { seek.value = pos; setSeekPct(seek, pos, dur); }
  $(`#${prefix}-pos`).textContent = fmtTime(dragging === seek ? +seek.value : pos);
  $(`#${prefix}-dur`).textContent = fmtTime(dur);
  $(`#${prefix}-play`).classList.toggle("playing", a.playing);
  const mark = $(`#${prefix}-fav-mark`);
  const show = fav != null && dur > 0;
  mark.classList.toggle("hidden", !show);
  // つまみの幅（20px）の分だけ、位置をつまみの中心に合わせる
  if (show) mark.style.left = `calc(10px + (100% - 20px) * ${Math.min(1, fav / dur)})`;
}

// 毎フレーム：再生バーとカウントダウン
function frame() {
  const st = current;
  if (st) {
    const screen = st.desk.screen;
    if (screen === "D3") {
      const dur = audio.duration(st);
      const pos = audio.el.currentTime;
      const seek = $("#d3-player .seek");
      seek.max = dur || 0;
      if (dragging !== seek) { seek.value = pos; setSeekPct(seek, pos, dur); }
      $("#d3-player .pos").textContent = fmtTime(dragging === seek ? +seek.value : pos);
      $("#d3-player .dur").textContent = fmtTime(dur);
      $("#d3-player .play-btn").classList.toggle("playing", !audio.el.paused);
    }
    if (screen === "D10") {
      remotePlayer(st, "np", st.display.cover?.favorite_sec);
    }
    if (["D6", "D7a", "D7b"].includes(screen)) {
      const fav = st.result?.favorite_sec;
      remotePlayer(st, "keep", fav);
      $("#keep-fav-now").textContent = fav != null
        ? `★ お気に入りポイント ${fmtTime(fav)}` : "";
    }
    if (screen === "D4" && st.session?.status === "generating") {
      const s = st.session;
      const elapsed = st.now - s.gen_started_at + (performance.now() - stateAt) / 1000;
      const remain = Math.max(0, Math.ceil(s.estimate_sec - elapsed));
      $("#remain").textContent = String(remain).padStart(2, "0");
    }
  }
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

startPolling("desk", audio, (state) => {
  // ポーリング結果は、操作直後の応答より古いことがあるため時刻で判断せず常に反映する
  applyState(state);
});
