// プレビュー用：展示PCの Flask サーバー（mycover/state.py）の代わりに、ブラウザの中で状態を持つ。
// desk と display を index.html の中（iframe）で開いたときは、親ページの1つの状態を共有する。
// 本番では使わない（tools/build_preview.py が作るプレビューにだけ入る）。
(function () {
  // プレビュー用の「生成」：入力した言葉から色と形を決めて、ブラウザの中でジャケットを描く。
  // （本物の AI 生成はプレビューでは動かないため。言葉は絵の雰囲気にだけ使い、文字としては書かない）
  const WORD_COLORS = [
    [/青|海|水|空|雨|涙|ブルー/, ["#0b2a5b", "#3d7cc9"]],
    [/赤|火|炎|血|夕|情熱|レッド/, ["#3a0b12", "#d2483c"]],
    [/夜|闇|地下|黒|深|底|影|眠/, ["#05050f", "#2b2f6b"]],
    [/光|金|朝|太陽|明|灯|星|ひかり/, ["#3b2a06", "#f2c45a"]],
    [/緑|森|草|木|葉|グリーン/, ["#06261a", "#4fa36c"]],
    [/桃|花|春|恋|ピンク|桜/, ["#3a1530", "#f19cb8"]],
    [/紫|夢|幻|月/, ["#1d0b33", "#9b7be0"]],
    [/白|雪|冬|雲|霧/, ["#2b3140", "#e9edf5"]],
    [/灰|コンクリート|街|都市|東京|鉄|ビル/, ["#121418", "#8a9099"]],
    [/寂|孤独|ひとり|一人|静/, ["#0c1220", "#5d6f8f"]],
  ];
  function makePreviewCover(text, n) {
    let h = 2166136261;
    for (const ch of text + "#" + n) { h ^= ch.codePointAt(0); h = Math.imul(h, 16777619) >>> 0; }
    const rnd = () => { h ^= h << 13; h >>>= 0; h ^= h >>> 17; h ^= h << 5; h >>>= 0; return h / 4294967296; };
    const hits = WORD_COLORS.filter(([re]) => re.test(text)).map(([, c]) => c);
    const pick = hits.length ? hits : [[`hsl(${Math.floor(rnd() * 360)},45%,12%)`, `hsl(${Math.floor(rnd() * 360)},60%,62%)`]];
    const [dark, light] = pick[0];
    const accent = (pick[1] || pick[0])[1];
    const W = 768, cv = document.createElement("canvas");
    cv.width = cv.height = W;
    const g = cv.getContext("2d");
    const lin = g.createLinearGradient(0, 0, W * rnd(), W);
    lin.addColorStop(0, dark); lin.addColorStop(1, light);
    g.fillStyle = lin; g.fillRect(0, 0, W, W);
    // にじむ光
    for (let i = 0; i < 3; i++) {
      const x = W * rnd(), y = W * rnd(), r = W * (0.25 + rnd() * 0.35);
      const rad = g.createRadialGradient(x, y, 0, x, y, r);
      rad.addColorStop(0, i === 0 ? accent : "rgba(255,255,255,0.55)");
      rad.addColorStop(1, "rgba(255,255,255,0)");
      g.globalAlpha = 0.55; g.fillStyle = rad; g.fillRect(0, 0, W, W);
    }
    g.globalAlpha = 1;
    // 言葉の長さで形の数が変わる
    const shapes = 3 + (text.length % 6);
    g.strokeStyle = "rgba(255,255,255,0.75)"; g.lineWidth = 2;
    for (let i = 0; i < shapes; i++) {
      g.beginPath();
      if (rnd() < 0.5) g.arc(W * rnd(), W * rnd(), 30 + W * 0.25 * rnd(), 0, Math.PI * 2);
      else { g.moveTo(0, W * rnd()); g.lineTo(W, W * rnd()); }
      g.stroke();
    }
    g.fillStyle = "#fff";
    g.font = '600 110px "Yu Mincho", "YuMincho", "Hiragino Mincho ProN", serif';
    g.fillText(settings.track.title, 46, 140);
    g.font = '20px sans-serif'; g.globalAlpha = 0.8;
    g.fillText("PREVIEW IMAGE", W - 190, W - 28);
    g.globalAlpha = 1;
    return cv.toDataURL("image/jpeg", 0.86);
  }

  function createMock(settings) {
    const now = () => Date.now() / 1000;
    const idleAudio = () => ({ owner: null, playing: false, position: 0, duration: null, seek_seq: 0, seek_to: 0, range_end: null, loop: false });
    const S = {
      desk: { screen: "D1", modal: null }, session: null, result: null,
      audio: idleAudio(), display: { screen: "S1", cover: null, mode: null },
      covers_rev: 0, next_card_no: settings.card_start_no, sound: { muted: false, volume: 1 },
      backup: { auto: true, last_at: null, dir: "（プレビューでは保存しません）", last_error: null },
      covers: settings.covers.map((c) => ({ ...c })), // 古い順
      genIndex: 0, timer: null,
    };
    S.next_jacket_no = Math.max(0, ...S.covers.map((c) => c.jacket_no)) + 1;
    const err = (msg) => { const e = new Error(msg); e.action = true; throw e; };
    const require_ = (...screens) => { if (!screens.includes(S.desk.screen)) err("not allowed on " + S.desk.screen); };
    const resetDesk = () => { S.desk = { screen: "D1", modal: null }; S.session = null; S.result = null; };
    // 体験の音を終えたら、待機中のループ再生（大型モニターが先頭から）に戻す
    const stopAudio = () => {
      const seq = S.audio.seek_seq + 1, duration = S.audio.duration;
      S.audio = { ...idleAudio(), owner: "display", playing: true, seek_seq: seq, duration, loop: true };
    };
    const setAudio = (owner, start = 0, playing = false, rangeEnd = null, loop = false) => {
      Object.assign(S.audio, { owner, playing, position: start, seek_to: start, range_end: rangeEnd, loop });
      S.audio.seek_seq++;
    };
    const showS1 = () => { S.display = { screen: "S1", cover: null, mode: null }; if (S.audio.owner === "display") stopAudio(); };
    const chorus = () => {
      const t = settings.track;
      if (t.chorus_start_sec == null) return [0, Number(t.s2_fallback_seconds)];
      return [Number(t.chorus_start_sec), t.chorus_end_sec != null ? Number(t.chorus_end_sec) : null];
    };
    const playOnDisplay = (cover, mode, start = null) => {
      const pub = { jacket_no: cover.jacket_no, image_url: cover.image_url, input: cover.input, favorite_sec: cover.favorite_sec };
      S.display = { screen: "S2", cover: pub, mode };
      if (mode === "confirm") setAudio("display", chorus()[0], true, null, true); // 持ち帰りの間はサビからループ
      else setAudio("display", start != null ? start : 0, true);
    };
    const IDLE = ["D1", "D2", "D9"], MAKING = ["D3", "D4", "D5"], RESULT = ["D6", "D7a", "D7b"];
    // 持ち帰りを終えたら、サビの終わりまで流して S1 に戻る
    const windDown = () => {
      const a = S.audio;
      if (S.display.mode !== "confirm" || a.owner !== "display") return;
      a.loop = false;
      const end = chorus()[1];
      if (end == null) a.range_end = null; else if (a.position < end) a.range_end = end; else showS1();
    };
    const finishGen = (s) => {
      if (S.session !== s) return;
      let img;
      try { img = makePreviewCover(s.input, S.genIndex++); } catch (_) { img = settings.generated[S.genIndex % settings.generated.length]; }
      s.attempts.push({ input: s.input, image_url: img });
      s.status = "done";
      if (S.desk.screen === "D4") S.desk.screen = "D5";
    };
    const acts = {
      menu_open() { require_(...IDLE); S.desk.modal = "menu"; },
      menu_close() { if (S.desk.modal === "menu") S.desk.modal = null; },
      start() {
        require_(...IDLE);
        S.session = { input: "", attempts: [], status: "idle", notice: null, error: null };
        S.desk = { screen: "D3", modal: null };
        if (S.display.mode === "confirm") showS1();
        setAudio("desk", 0, true, null, true); // 「聴く・言葉にする」は最初から自動再生
      },
      about() { require_(...IDLE); S.desk = { screen: "D2", modal: null }; },
      gallery() { require_(...IDLE, "D10"); if (S.desk.screen === "D10") showS1(); S.desk = { screen: "D9", modal: null }; },
      home() {
        const sc = S.desk.screen;
        if (MAKING.includes(sc)) { S.desk.modal = "abort"; return; }
        if (sc === "D10") showS1();
        if (RESULT.includes(sc)) { windDown(); resetDesk(); return; }
        resetDesk(); if (S.audio.owner === "desk") stopAudio();
      },
      abort_yes() { if (S.desk.modal !== "abort") err("no abort dialog"); resetDesk(); stopAudio(); },
      abort_no() { if (S.desk.modal === "abort") S.desk.modal = null; },
      generate(d) {
        require_("D3", "D4", "D5");
        const s = S.session;
        const text = String(("input" in d ? d.input : s.input) || "").trim();
        if (s.status === "generating") return;
        s.input = text;
        if (!text) { s.notice = "言葉を入力してください。"; S.desk = { screen: "D3", modal: null }; err(s.notice); }
        if (text.length > settings.max_chars) { s.notice = `${settings.max_chars}字以内で書いてください。`; S.desk = { screen: "D3", modal: null }; err(s.notice); }
        s.notice = null;
        s.status = "generating"; s.error = null;
        s.gen_started_at = now(); s.estimate_sec = settings.min_pressing_sec;
        S.desk = { screen: "D4", modal: null };
        setAudio("desk", chorus()[0], true, null, true); // 生成が始まったらサビから流す
        setTimeout(() => finishGen(s), settings.min_pressing_sec * 1000);
      },
      edit() {
        require_("D4", "D5");
        if (S.session.status === "generating") err("生成中です");
        S.session.status = S.session.attempts.length ? "done" : "idle"; S.session.notice = null;
        S.desk = { screen: "D3", modal: null };
        setAudio("desk", 0, true, null, true);
      },
      retry() { require_("D4", "D5"); acts.generate({}); },
      confirm() {
        require_("D5");
        const s = S.session, last = s.attempts[s.attempts.length - 1];
        const cover = { jacket_no: S.next_jacket_no++, image_url: last.image_url, input: last.input, confirmed_at: now(), favorite_sec: null };
        S.covers.push(cover); S.covers_rev++; S.session = null;
        const token = "preview";
        S.result = { jacket_no: cover.jacket_no, token, card_no: null, favorite_sec: null, mobile_url: settings.mobile_base_url + "?t=" + token };
        S.desk = { screen: "D6", modal: null };
        playOnDisplay(cover, "confirm");
      },
      get_it_now() { require_("D6"); S.desk.screen = "D7a"; },
      take_it_home() { require_("D6"); S.result.card_no = S.next_card_no++; S.desk.screen = "D7b"; },
      finish() { require_(...RESULT); windDown(); resetDesk(); },
      set_favorite(d) {
        require_(...RESULT);
        let pos = Math.max(0, Number(d.position));
        if (S.audio.duration) pos = Math.min(pos, S.audio.duration);
        pos = Math.round(pos * 10) / 10;
        const c = S.covers.find((x) => x.jacket_no === S.result.jacket_no);
        c.favorite_sec = pos; S.result.favorite_sec = pos;
        if (S.display.cover && S.display.cover.jacket_no === c.jacket_no) S.display.cover.favorite_sec = pos;
      },
      gallery_select(d) {
        require_("D9", "D10");
        const c = S.covers.find((x) => x.jacket_no === Number(d.jacket_no)); if (!c) err("cover not found");
        S.desk = { screen: "D10", modal: null, jacket_no: c.jacket_no };
        playOnDisplay(c, "gallery", c.favorite_sec != null ? c.favorite_sec : chorus()[0]); // お気に入り、なければサビから
      },
      idle_timeout() {
        const sc = S.desk.screen;
        if (["D2", "D6", "D7a", "D7b", "D9", "D10"].includes(sc)) {
          if (sc === "D10") showS1();
          if (RESULT.includes(sc)) windDown();
          resetDesk(); if (S.audio.owner === "desk") stopAudio();
        } else if (MAKING.includes(sc)) {
          if (S.session && S.session.status === "generating") return;
          S.desk.modal = "idle";
        }
      },
      idle_continue() { if (S.desk.modal === "idle") S.desk.modal = null; },
      idle_abort() { if (S.desk.modal !== "idle") err("no idle dialog"); resetDesk(); stopAudio(); },
    };
    const audioAct = (action, value) => {
      const a = S.audio;
      if (a.owner == null) err("no audio owner");
      if (action === "play") a.playing = true;
      else if (action === "pause") a.playing = false;
      else if (action === "seek" || action === "skip") {
        let t = action === "seek" ? Number(value) : a.position + Number(value);
        if (a.duration) t = Math.min(t, a.duration - 0.1);
        a.position = a.seek_to = Math.max(0, t); a.seek_seq++;
      } else if (action === "from_start") { a.position = a.seek_to = 0; a.seek_seq++; a.playing = true; }
      else if (action === "from_favorite") {
        const fav = S.display.cover && S.display.cover.favorite_sec;
        if (fav == null) err("no favorite point");
        a.position = a.seek_to = fav; a.seek_seq++; a.playing = true;
      } else err("unknown audio action");
    };
    const snapshot = () => {
      const s = S.session;
      let session = null;
      if (s) {
        const cur = s.attempts[s.attempts.length - 1];
        session = { input: s.input, status: s.status, error: s.error, notice: s.notice, gen_started_at: s.gen_started_at,
          estimate_sec: s.estimate_sec, image_url: cur ? cur.image_url : null, image_input: cur ? cur.input : null, attempts: s.attempts.length };
      }
      return { now: now(), desk: { ...S.desk }, session, result: S.result, audio: { ...S.audio }, display: { ...S.display },
        covers_rev: S.covers_rev, next_card_no: S.next_card_no, sound: { ...S.sound }, backup: { ...S.backup }, cards_left: Math.max(0, settings.card_start_no + settings.card_count - S.next_card_no) };
    };
    const report = (b) => {
      const a = S.audio;
      if (a.owner !== b.client) return;
      if (b.position != null) a.position = Number(b.position);
      if (b.duration) a.duration = Number(b.duration);
      if (b.ended) {
        a.playing = false;
        if (b.client === "display" && S.display.mode === "confirm") showS1();
        else if (b.client === "display" && S.display.mode === "gallery") a.position = 0;
      }
    };
    stopAudio(); // 起動したら待機中のループ再生から始める
    return {
      handle(path, body) {
        try {
          if (path === "/api/poll") { if (body.client && "position" in body) report(body); return [200, snapshot()]; }
          if (path === "/api/covers") return [200, S.covers.filter((c) => !c.hidden).slice().reverse()];
          let m = path.match(/^\/api\/desk\/(\w+)/);
          if (m) { if (!acts[m[1]]) err("unknown action"); acts[m[1]](body || {}); return [200, { ok: true, state: snapshot() }]; }
          // 管理者用（/admin/api/...）：音楽の停止・音量・リセット
          m = path.match(/^\/admin\/api\/(\w+)/);
          if (m) {
            if (m[1] === "sound") {
              if (body.muted != null) S.sound.muted = !!body.muted;
              if (body.volume != null) S.sound.volume = Math.min(1, Math.max(0, Number(body.volume)));
            } else if (m[1] === "auto_backup") {
              S.backup.auto = !!body.on;
            } else if (m[1] === "backup_now") {
              S.backup.last_at = new Date().toLocaleString("ja-JP");
            } else if (m[1] === "reset") {
              resetDesk(); S.display = { screen: "S1", cover: null, mode: null }; stopAudio();
            } else if (m[1] !== "status") return [404, { error: "not found" }];
            return [200, { sound: { ...S.sound }, backup: { ...S.backup }, desk_screen: S.desk.screen, display_screen: S.display.screen }];
          }
          m = path.match(/^\/api\/audio\/(\w+)/);
          if (m) { audioAct(m[1], (body || {}).value); return [200, { ok: true, state: snapshot() }]; }
          return [404, { error: "not found" }];
        } catch (e) {
          if (!e.action) throw e;
          return [409, { ok: false, error: e.message, state: snapshot() }];
        }
      },
    };
  }

  const settings = window.MYCOVER_PREVIEW;
  // index.html の中の iframe（desk.html#shared など）は、親ページの状態に postMessage で問い合わせる。
  // （プレビューの置き場所によっては親ページの変数に直接さわれないため）
  const shared = window.parent !== window && location.hash === "#shared";
  let handle;
  if (shared) {
    let seq = 0;
    const waiting = new Map();
    window.addEventListener("message", (e) => {
      const d = e.data;
      if (d && d.mycoverReply != null && waiting.has(d.mycoverReply)) { waiting.get(d.mycoverReply)(d.result); waiting.delete(d.mycoverReply); }
    });
    handle = (path, body) => new Promise((resolve) => {
      const id = ++seq;
      waiting.set(id, resolve);
      window.parent.postMessage({ mycoverCall: id, path, body }, "*");
    });
  } else {
    const mock = createMock(settings);
    handle = async (path, body) => mock.handle(path, body);
    // 子の iframe からの問い合わせに答える（index.html のとき）
    window.addEventListener("message", (e) => {
      const d = e.data;
      if (!d || d.mycoverCall == null || !e.source) return;
      let result;
      try { result = mock.handle(d.path, d.body); } catch (err) { result = [500, { error: String(err) }]; }
      e.source.postMessage({ mycoverReply: d.mycoverCall, result }, "*");
    });
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = async (input, opts) => {
    const url = typeof input === "string" ? input : input.url;
    const path = url.replace(/^https?:\/\/[^/]+/, "");
    if (path.startsWith("/api/") || path.startsWith("/admin/api/")) {
      let body = {};
      try { body = opts && opts.body ? JSON.parse(opts.body) : {}; } catch (_) { /* noop */ }
      const [status, data] = await handle(path.split("?")[0], body);
      return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
    }
    return realFetch(input, opts);
  };

  // QR コードの画像（本番はサーバーが作る）はプレビュー用の画像に差し替える
  document.addEventListener("DOMContentLoaded", () => {
    const fix = (img) => { if (img.getAttribute("src") && img.getAttribute("src").startsWith("/api/qr")) img.src = settings.qr_image; };
    new MutationObserver((list) => list.forEach((m) => m.target.tagName === "IMG" && fix(m.target)))
      .observe(document.body, { subtree: true, attributes: true, attributeFilter: ["src"] });
    document.querySelectorAll("img").forEach(fix);
  });
})();
