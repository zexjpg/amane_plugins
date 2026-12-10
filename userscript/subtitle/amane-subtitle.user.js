// ==UserScript==
// @name         Amane 外挂字幕
// @namespace    https://github.com/zexjpg/amane_plugins
// @version      0.2.1
// @description  Amane 详情页外挂字幕：迅雷 / SubtitleCat 搜索、试播校对、双语字号、时间偏移，纯浏览器实现，不需要任何服务
// @author       zexjpg
// @license      MIT
// @supportURL   https://github.com/zexjpg/amane_plugins/issues
// @updateURL    https://raw.githubusercontent.com/zexjpg/amane_plugins/main/userscript/subtitle/amane-subtitle.user.js
// @downloadURL  https://raw.githubusercontent.com/zexjpg/amane_plugins/main/userscript/subtitle/amane-subtitle.user.js
// @match        http://*/meta/*
// @match        https://*/meta/*
// @connect      api-shoulei-ssl.xunlei.com
// @connect      subtitlecat.com
// @connect      *
// @grant        GM_xmlhttpRequest
// @grant        GM_addStyle
// @run-at       document-idle
// @noframes
// ==/UserScript==

/*
 * 设计要点（与 amane-float-player 的关系：互不依赖，可单独装）
 *
 * - 全部在浏览器里完成，**不需要服务端**：搜字幕、解析、调轴、渲染都在这份脚本里，
 *   一次都不写服务器磁盘，也不依赖任何插件改动。
 * - 字幕显示自己画一层悬浮 div，不依赖 <track>，因此原播放器、浮窗播放器、独立窗口
 *   被替换成任何 <video> 都能用。样式/位置/双语分离全由我们控制。
 * - 视频与片名从 Amane 自己的接口拿，不猜 DOM：/api/playback/<源>/<meta>/streams 的
 *   key 是 f<media_id>，用它查 /api/media/<id> 就能得到绝对路径、文件名、有无字幕。
 * - 字幕不落盘：需要离线留存时用「下载」拿到 .srt，或把本地 .srt/.ass 拖进面板直接载入。
 */

(function () {
  "use strict";

  if (window.__amaneSubtitle) return;
  window.__amaneSubtitle = "0.2.1";

  const K = "asb";
  const $ = (id) => document.getElementById(`${K}-${id}`);

  const DEFAULTS = { zhSize: 30, enSize: 23, bottom: 9, opacity: 0, outline: true, inverted: false, autoSearch: true };
  const MIN_MATCH = 0.33;
  const SETTINGS_KEY = `${K}-settings`;
  const UI_KEY = `${K}-ui`;

  const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
  const VIDEO_EXT_RE = /\.(mp4|m4v|mov|webm|mkv|avi|wmv|flv|ts|m2ts|mts|mpg|mpeg|rmvb?)$/i;

  function readJSON(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw == null ? fallback : JSON.parse(raw) || fallback;
    } catch (e) {
      return fallback;
    }
  }

  function writeJSON(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (e) {
      /* 隐私模式写不进去，忽略 */
    }
  }

  const settings = Object.assign({}, DEFAULTS, readJSON(SETTINGS_KEY, {}));
  const ui = readJSON(UI_KEY, {});

  const state = {
    video: null,
    media: null,          // {id, path, name, dir, hasSubtitle}
    stream: null,         // 当前码流对象（含 subtitles）
    meta: null,           // {sourceId, metaId, key}
    overlay: null,
    panel: null,
    launcher: null,
    items: [],
    cues: [],
    active: null,
    keywordAuto: "",
    offset: 0,
    enabled: true,
    editing: false,
    searchToken: 0,
    fetchToken: 0,
    message: "打开视频后搜索外部字幕",
    busy: false,
    lastKey: "",
    lastPath: location.pathname + location.search,
    lastCue: ""
  };

  const saveSettings = () => writeJSON(SETTINGS_KEY, settings);
  const saveUI = () => writeJSON(UI_KEY, ui);

  /* ------------------------------------------------------------ 小工具 */

  function h(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  const stripExt = (s) => String(s || "").replace(VIDEO_EXT_RE, "");

  function basename(p) {
    const text = String(p || "").replace(/[\\/]+$/, "");
    const idx = Math.max(text.lastIndexOf("/"), text.lastIndexOf("\\"));
    return idx >= 0 ? text.slice(idx + 1) : text;
  }

  function dirname(p) {
    const text = String(p || "").replace(/[\\/]+$/, "");
    const idx = Math.max(text.lastIndexOf("/"), text.lastIndexOf("\\"));
    return idx > 0 ? text.slice(0, idx) : "";
  }

  function status(message, isError) {
    state.message = message;
    const el = $("status");
    if (el) {
      el.textContent = message;
      el.style.color = isError ? "#ff9898" : "";
    }
  }

  /* ------------------------------------------------------------ 片名 / 番号 */

  //: 115 播放页片名常带站点水印，如 4k688.com@FC2-PPV-5003320.mp4
  function cleanFileName(s) {
    return String(s || "")
      .replace(/^\s*(?:https?:\/\/)?(?:www\.)?[a-z0-9-]+(?:\.[a-z]{2,}){1,2}\s*[@＠]\s*/i, "")
      .replace(/[@＠][a-z0-9-]+(?:\.[a-z]{2,}){1,2}\s*/gi, " ")
      .replace(/[\u00a0\u3000]+/g, " ")
      .trim();
  }

  const normalize = (s) =>
    stripExt(s)
      .toLowerCase()
      .replace(/[\[【(（][^\]】)）]{0,60}[\]】)）]/g, " ")
      .replace(/\b(2160p|1080p|720p|480p|4k|uhd|bluray|blu-ray|bdrip|webrip|web-dl|hdtv|remux|x26[45]|h\.?26[45]|hevc|aac|dts|hdr|10bit)\b/gi, " ")
      .replace(/[._\-]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();

  function codeOf(s) {
    // 支持多段字母前缀（FC2-PPV）与 7~8 位数字番号（FC2-PPV-5003320）。
    const t = String(s).toUpperCase().replace(/[_\s]+/g, "-");
    const m = t.match(/(?:^|[^A-Z0-9])((?:[A-Z]{2,10}\d{0,2}-){0,2}[A-Z]{2,10}\d{0,2})-(\d{2,8})(?=$|[^A-Z0-9])/);
    return m ? `${m[1]}-${m[2]}` : "";
  }

  function episodeOf(s) {
    let m = String(s).match(/\bS(\d{1,2})[ ._-]*E(\d{1,3})\b/i);
    if (m) return [Number(m[1]), Number(m[2])];
    m = String(s).match(/第\s*(\d{1,3})\s*[集话]/);
    return m ? [null, Number(m[1])] : null;
  }

  function similarity(a, b) {
    const x = normalize(a);
    const y = normalize(b);
    if (!x || !y) return 0;
    const cx = codeOf(a);
    const cy = codeOf(b);
    if (cx && cy) {
      if (cx === cy) return 0.99;
      const nx = cx.split("-").pop();
      const ny = cy.split("-").pop();
      if (nx === ny && nx.length >= 4) return 0.9;
      return 0;
    }
    const ex = episodeOf(a);
    const ey = episodeOf(b);
    if (ex && ey && (ex[1] !== ey[1] || (ex[0] !== null && ey[0] !== null && ex[0] !== ey[0]))) return 0;
    if (x === y) return 1;
    const grams = (text) => {
      const v = text.replace(/\s/g, "");
      const out = new Set();
      for (let i = 0; i < v.length - 1; i++) out.add(v.slice(i, i + 2));
      return out;
    };
    const g1 = grams(x);
    const g2 = grams(y);
    let common = 0;
    g1.forEach((g) => {
      if (g2.has(g)) common++;
    });
    const dice = g1.size + g2.size ? (2 * common) / (g1.size + g2.size) : 0;
    const tx = new Set(x.split(" "));
    const ty = new Set(y.split(" "));
    const tokens = (2 * [...tx].filter((t) => ty.has(t)).length) / (tx.size + ty.size);
    return clamp(
      Math.max(dice * 0.78 + tokens * 0.22, x.includes(y) || y.includes(x) ? 0.79 : 0) + (ex && ey ? 0.05 : 0),
      0,
      1
    );
  }

  /* ------------------------------------------------------------ 网络请求 */

  function gmRequest(options) {
    return new Promise((resolve, reject) => {
      const api = typeof GM_xmlhttpRequest === "function" ? GM_xmlhttpRequest
        : (typeof GM !== "undefined" && GM.xmlHttpRequest) ? GM.xmlHttpRequest.bind(GM) : null;
      if (!api) {
        reject(new Error("脚本管理器没有提供跨域请求能力"));
        return;
      }
      api({
        method: options.method || "GET",
        url: options.url,
        headers: options.headers || {},
        data: options.body,
        responseType: options.responseType || "text",
        timeout: options.timeout || 30000,
        onload: (r) => resolve({ status: r.status, text: r.responseText, buffer: r.response }),
        onerror: () => reject(new Error("网络请求失败")),
        ontimeout: () => reject(new Error("请求超时"))
      });
    });
  }

  async function request(url, responseType, timeout) {
    if (!/^https:\/\//i.test(url)) throw new Error("只允许 HTTPS 字幕地址");
    const r = await gmRequest({ url, responseType: responseType || "text", timeout: timeout || 15000 });
    if (r.status < 200 || r.status >= 400) throw new Error(`请求失败 HTTP ${r.status}`);
    return responseType === "arraybuffer" ? r.buffer : r.text;
  }

  //: Amane 自己的接口：同源请求，浏览器自动带 amane_token cookie，脚本不碰 token。
  async function amaneJSON(path, options) {
    const resp = await fetch(path, Object.assign({ credentials: "same-origin" }, options || {}));
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return resp.json();
  }

  /* ------------------------------------------------------------ 字幕源 */

  //: 迅雷只认 PPV- 前缀和裸番号: 拿 FC2-4024599 去搜是空结果, 拿 PPV-4024599 才有。
  //: 所以按同一部片子的几种写法各搜一次, 结果合并去重——相似度仍然用原始搜索词算。
  function searchVariants(keyword) {
    const out = [keyword];
    const code = codeOf(String(keyword).toUpperCase());
    if (code) {
      const parts = code.split("-");
      const number = parts.pop();
      const prefix = parts.join("-");
      if (prefix === "FC2" || prefix === "FC2-PPV") {
        out.push(`PPV-${number}`, number);
      } else if (number.length >= 4) {
        out.push(number);
      }
    } else if (/^\d{4,8}$/.test(String(keyword).trim())) {
      out.push(String(keyword).trim());
    }
    return [...new Set(out.filter(Boolean))];
  }

  async function thunder(keyword) {
    const text = await request(
      `https://api-shoulei-ssl.xunlei.com/oracle/subtitle?name=${encodeURIComponent(keyword)}`,
      "text",
      15000
    );
    const json = JSON.parse(text);
    if (json.code !== 0 || json.result !== "ok" || !Array.isArray(json.data)) return [];
    return json.data
      .filter((x) => x.url && /^https:\/\//i.test(x.url))
      .map((x) => ({
        title: x.name || x.extra_name || "迅雷字幕",
        source: "迅雷",
        format: x.ext || "",
        score: Number(x.score) || 0,
        fetch: () => request(x.url, "arraybuffer", 20000)
      }));
  }

  async function subtitleCat(keyword) {
    const html = await request(`https://subtitlecat.com/index.php?search=${encodeURIComponent(keyword)}`, "text", 12000);
    const doc = new DOMParser().parseFromString(html, "text/html");
    return [...doc.querySelectorAll(".sub-table tbody tr")].slice(0, 12).flatMap((row, index) => {
      const link = row.querySelector("td:first-child a");
      const href = link && link.getAttribute("href");
      const title = link && link.textContent && link.textContent.trim();
      if (!href || !title) return [];
      const detailUrl = new URL(href, "https://subtitlecat.com/");
      if (!/^https?:$/.test(detailUrl.protocol) || !/(^|\.)subtitlecat\.com$/i.test(detailUrl.hostname)) return [];
      return [
        {
          title,
          source: "SubtitleCat",
          format: "srt",
          score: 0,
          index,
          fetch: async () => {
            const page = new DOMParser().parseFromString(await request(detailUrl.href), "text/html");
            const links = ["#download_zh-CN", "#download_zh", "#download_zh-TW"];
            const selected = links.map((sel) => page.querySelector(sel) && page.querySelector(sel).getAttribute("href")).find(Boolean);
            if (!selected) throw new Error("SubtitleCat 该条目没有可用的中文字幕下载链接");
            const download = new URL(selected, detailUrl);
            if (download.protocol !== "https:") throw new Error("字幕下载地址不是 HTTPS");
            return request(download.href, "arraybuffer");
          }
        }
      ];
    });
  }

  /* ------------------------------------------------------------ 解析 */

  function decodeSubtitle(buffer) {
    const bytes = new Uint8Array(buffer);
    if (bytes.length > 3e7) throw new Error("字幕文件过大");
    if (bytes[0] === 0xff && bytes[1] === 0xfe) return new TextDecoder("utf-16le").decode(buffer);
    if (bytes[0] === 0xfe && bytes[1] === 0xff) return new TextDecoder("utf-16be").decode(buffer);
    try {
      return new TextDecoder("utf-8", { fatal: true }).decode(buffer);
    } catch (e) {
      return new TextDecoder("gb18030").decode(buffer);
    }
  }

  function parseClock(s) {
    const m = String(s).trim().match(/^(\d{1,3}):(\d\d):(\d\d)[,.](\d{1,3})$/);
    if (!m) return NaN;
    return ((Number(m[1]) * 60 + Number(m[2])) * 60 + Number(m[3])) * 1000 + Number(m[4].padEnd(3, "0"));
  }

  function cleanTags(text) {
    return text
      .replace(/<[^>]*>/g, "")
      .replace(/\{\\[^}]*\}/g, "")
      .replace(/\\N|\\n/g, "\n")
      .trim();
  }

  function parseSRT(text) {
    return text
      .replace(/^\uFEFF/, "")
      .replace(/\r/g, "")
      .split(/\n\s*\n/)
      .flatMap((block) => {
        const lines = block.trim().split("\n");
        const i = lines.findIndex((line) => /-->/.test(line));
        if (i < 0) return [];
        const m = lines[i].match(/(\d{1,3}:\d\d:\d\d[,.]\d{1,3})\s*-->\s*(\d{1,3}:\d\d:\d\d[,.]\d{1,3})/);
        if (!m) return [];
        const start = parseClock(m[1]);
        const end = parseClock(m[2]);
        if (!(end > start)) return [];
        const body = cleanTags(lines.slice(i + 1).join("\n"));
        return body ? [{ start, end, text: body }] : [];
      });
  }

  function parseASS(text) {
    const lines = text.replace(/\r/g, "").split("\n");
    let inEvents = false;
    let format = null;
    const cues = [];
    for (const line of lines) {
      if (/^\s*\[Events\]/i.test(line)) {
        inEvents = true;
        continue;
      }
      if (/^\s*\[.+\]/.test(line)) {
        inEvents = false;
        continue;
      }
      if (!inEvents) continue;
      if (/^\s*Format\s*:/i.test(line)) {
        format = line.replace(/^\s*Format\s*:/i, "").split(",").map((x) => x.trim().toLowerCase());
      }
      if (!/^\s*Dialogue\s*:/i.test(line)) continue;
      const body = line.replace(/^\s*Dialogue\s*:/i, "");
      const cols = format || ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"];
      const parts = body.split(",");
      if (parts.length < cols.length) continue;
      const fixed = parts.slice(0, cols.length - 1).concat([parts.slice(cols.length - 1).join(",")]);
      const start = parseClock(fixed[cols.indexOf("start")]);
      const end = parseClock(fixed[cols.indexOf("end")]);
      const raw = fixed[cols.indexOf("text")];
      if (!(end > start) || !raw) continue;
      const value = cleanTags(raw);
      if (value) cues.push({ start, end, text: value });
    }
    return cues;
  }

  function parseSubtitle(text, format) {
    let kind = /^ass|ssa$/i.test(format) || /^\s*\[Script Info\]/mi.test(text) ? "ass" : "srt";
    let cues = kind === "ass" ? parseASS(text) : parseSRT(text);
    if (!cues.length) {
      kind = kind === "ass" ? "srt" : "ass";
      cues = kind === "ass" ? parseASS(text) : parseSRT(text);
    }
    return { kind, cues: cues.sort((a, b) => a.start - b.start) };
  }

  function srtStamp(ms) {
    const n = Math.max(0, Math.round(ms));
    const hh = Math.floor(n / 3600000);
    const mm = Math.floor(n / 60000) % 60;
    const ss = Math.floor(n / 1000) % 60;
    const milli = n % 1000;
    return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")},${String(milli).padStart(3, "0")}`;
  }

  function buildSRT(shiftMs) {
    const delta = Number(shiftMs) || 0;
    const lines = [];
    state.cues.forEach((cue) => {
      const start = cue.start + delta;
      const end = cue.end + delta;
      if (end <= 0) return;
      lines.push(`${lines.length + 1}\n${srtStamp(Math.max(0, start))} --> ${srtStamp(Math.max(0, end))}\n${cue.text}`);
    });
    return lines.join("\n\n") + "\n";
  }

  /* ------------------------------------------------------------ Amane 上下文 */

  //: 从播放地址里认出源、条目与文件：/api/playback/<源>/<meta>/streams/<key>
  function parsePlaybackUrl(url) {
    const m = String(url || "").match(/\/api\/playback\/([^/?#]+)\/(\d+)\/streams(?:\/([^/?#]+))?/);
    if (!m) return null;
    return { sourceId: decodeURIComponent(m[1]), metaId: Number(m[2]), key: m[3] ? decodeURIComponent(m[3]) : null };
  }

  function mediaIdOf(key) {
    const m = String(key || "").match(/^f(\d+)$/);
    return m ? Number(m[1]) : null;
  }

  const mediaCache = new Map();

  async function loadMedia(meta) {
    const id = mediaIdOf(meta.key);
    if (!id) return null;
    if (mediaCache.has(id)) return mediaCache.get(id);
    const data = await amaneJSON(`/api/media/${id}`);
    const path = data.path || "";
    const name = basename(path);
    const info = {
      id,
      path,
      name,
      dir: dirname(path),
      base: stripExt(name),
      size: data.size || 0
    };
    mediaCache.set(id, info);
    return info;
  }

  async function loadStream(meta) {
    const data = await amaneJSON(`/api/playback/${encodeURIComponent(meta.sourceId)}/${meta.metaId}/streams`);
    const items = (data && data.items) || [];
    const key = meta.key || (items[0] && items[0].key);
    const stream = items.find((it) => it.key === key) || items[0] || null;
    return { items, stream };
  }

  /* ------------------------------------------------------------ 视频识别 */

  function isVisible(v) {
    const r = v.getBoundingClientRect();
    return r.width > 160 && r.height > 90 && r.bottom > 0 && r.top < (innerHeight || 1) + 40;
  }

  function rankVideo(v) {
    const src = v.currentSrc || v.src || "";
    let score = 0;
    if (!v.paused && !v.ended) score += 40;
    if (v.closest && v.closest(".afp-win, .afp-mini")) score += 20;
    if (/\/api\/playback\//.test(src)) score += 25;
    if (isVisible(v)) score += 10;
    score += Math.min(10, (v.clientWidth * v.clientHeight) / 60000);
    return score;
  }

  function findVideo() {
    const list = [...document.querySelectorAll("video")].filter((v) => v.isConnected);
    if (!list.length) return null;
    return list.sort((a, b) => rankVideo(b) - rankVideo(a))[0] || null;
  }

  /* ------------------------------------------------------------ 悬浮字幕层 */

  function fullscreenHost() {
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    return fs && fs !== state.video ? fs : document.body;
  }

  function createOverlay() {
    if (state.overlay) return;
    const el = document.createElement("div");
    el.id = `${K}-overlay`;
    el.innerHTML = `<div id="${K}-zh"></div><div id="${K}-en"></div><div id="${K}-draglabel">拖动调整字幕位置</div>`;
    (document.body || document.documentElement).appendChild(el);
    state.overlay = el;
    el.addEventListener("pointerdown", (ev) => {
      if (!state.editing || !state.video) return;
      ev.preventDefault();
      ev.stopPropagation();
      const startY = ev.clientY;
      const startBottom = settings.bottom;
      el.setPointerCapture(ev.pointerId);
      const move = (e) => {
        const r = state.video.getBoundingClientRect();
        settings.bottom = clamp(startBottom + ((startY - e.clientY) * 100) / Math.max(1, r.height), 0, 65);
        if ($("bottom")) {
          $("bottom").value = String(settings.bottom);
          $("bottomValue").textContent = `${Math.round(settings.bottom)}%`;
        }
        saveSettings();
        placeOverlay();
      };
      const end = () => {
        el.removeEventListener("pointermove", move);
        el.removeEventListener("pointerup", end);
        el.removeEventListener("pointercancel", end);
      };
      el.addEventListener("pointermove", move);
      el.addEventListener("pointerup", end);
      el.addEventListener("pointercancel", end);
    });
  }

  function placeOverlay() {
    const el = state.overlay;
    const v = state.video;
    if (!el || !v || !el.isConnected) return;
    const host = fullscreenHost();
    if (el.parentNode !== host) host.appendChild(el);
    const rect = v.getBoundingClientRect();
    el.style.position = "fixed";
    el.style.left = `${rect.left}px`;
    el.style.top = `${rect.top}px`;
    el.style.width = `${rect.width}px`;
    el.style.height = `${rect.height}px`;
    el.style.paddingBottom = `${Math.round((rect.height * settings.bottom) / 100)}px`;
    el.classList.toggle("editing", state.editing);
    el.style.setProperty("--zh-size", `${settings.zhSize}px`);
    el.style.setProperty("--en-size", `${settings.enSize}px`);
    el.style.setProperty("--back-opacity", String(settings.opacity / 100));
    el.style.setProperty("--shadow", settings.outline ? "0 2px 4px #000, 0 0 8px #000" : "none");
  }

  function formatLines(text) {
    const zh = [];
    const en = [];
    text
      .split("\n")
      .map((x) => x.trim())
      .filter(Boolean)
      .forEach((line) => {
        // 日文假名不在 CJK 统一区里，会落到第二行——正好是「中文 / 原文」的常见排法
        if (/[\u3400-\u9fff]/.test(line)) zh.push(line);
        else en.push(line);
      });
    return [zh.join("\n"), en.join("\n")];
  }

  function cueAt(ms) {
    const cues = state.cues;
    let lo = 0;
    let hi = cues.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (cues[mid].start <= ms) lo = mid + 1;
      else hi = mid;
    }
    const hits = [];
    for (let i = lo - 1; i >= 0 && i >= lo - 16; i--) {
      if (cues[i].end >= ms) hits.unshift(cues[i].text);
      if (hits.length >= 3) break;
    }
    return hits.join("\n");
  }

  function updateCue() {
    if (!state.overlay) return;
    const v = state.video;
    const value = v && state.enabled && state.cues.length ? cueAt((v.currentTime - state.offset) * 1000) : "";
    if (value === state.lastCue) return;
    state.lastCue = value;
    const [zh, en] = formatLines(value);
    const zhNode = $("zh");
    const enNode = $("en");
    if (!zhNode || !enNode) return;
    zhNode.textContent = settings.inverted ? en : zh;
    enNode.textContent = settings.inverted ? zh : en;
    zhNode.style.fontSize = `${settings.inverted ? settings.enSize : settings.zhSize}px`;
    enNode.style.fontSize = `${settings.inverted ? settings.zhSize : settings.enSize}px`;
    state.overlay.classList.toggle("has-cue", !!value);
  }

  /* ------------------------------------------------------------ 本地文件 / 导出 */

  function defaultFileName() {
    const base = state.media ? state.media.base : "";
    if (!base) return "";
    return `${base}.chs.srt`;
  }

  //: 本地字幕直接拖进来：库里有字幕包的人不用再从网上搜一遍
  function adoptText(text, label, format) {
    const parsed = parseSubtitle(text, format);
    if (!parsed.cues.length) throw new Error("没解析到字幕条目");
    state.active = { title: label, source: "本地文件", format: format || "", score: 0, fetch: async () => text };
    state.cues = parsed.cues;
    state.offset = 0;
    state.lastCue = "";
    state.enabled = true;
    if ($("offset")) $("offset").value = "0.0";
    if ($("enabled")) $("enabled").checked = true;
    if ($("fileName") && state.media) $("fileName").value = defaultFileName();
    renderResults();
    updateCue();
    return parsed;
  }

  function loadLocalFile(file) {
    if (!file) return;
    if (!/\.(srt|ass|ssa|vtt)$/i.test(file.name || "")) {
      return status("只支持 .srt / .ass / .ssa / .vtt", true);
    }
    const format = (String(file.name).split(".").pop() || "").toLowerCase();
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = adoptText(decodeSubtitle(reader.result), file.name, format);
        status(`已载入 ${file.name}：${parsed.cues.length} 条`);
      } catch (e) {
        status(`载入失败：${e.message}`, true);
      }
    };
    reader.onerror = () => status("读取文件失败", true);
    reader.readAsArrayBuffer(file);
  }

  function bindDrop(fileHost) {
    const accept = (ev) => {
      const dt = ev.dataTransfer;
      if (!dt || !dt.types || [...dt.types].indexOf("Files") < 0) return false;
      ev.preventDefault();
      ev.stopPropagation();
      return true;
    };
    [fileHost, document].forEach((host) => {
      host.addEventListener("dragover", (ev) => {
        if (accept(ev) && host === fileHost) fileHost.classList.add("dropping");
      });
      host.addEventListener("dragleave", (ev) => {
        if (host === fileHost && !fileHost.contains(ev.relatedTarget)) fileHost.classList.remove("dropping");
      });
      host.addEventListener("drop", (ev) => {
        if (!accept(ev)) return;
        fileHost.classList.remove("dropping");
        const file = ev.dataTransfer.files && ev.dataTransfer.files[0];
        loadLocalFile(file);
      });
    });
  }

  function downloadText(text, name) {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = String(name).replace(/[\\/:*?"<>|]/g, "_");
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  function exportFile() {
    if (!state.active) return status("请先试播一条字幕", true);
    const name = (($("fileName") && $("fileName").value) || "").trim() || defaultFileName() || "subtitle.chs.srt";
    const text = buildSRT($("bakeOffset").checked ? state.offset * 1000 : 0);
    downloadText(text, name);
    status(`已下载 ${name}`);
    toast(`已下载 ${name}`);
  }

  /* ------------------------------------------------------------ 面板 */

  function renderResults() {
    const root = $("results");
    if (!root) return;
    root.replaceChildren();
    if (!state.items.length) {
      root.textContent = "没有符合当前匹配阈值的候选字幕";
      return;
    }
    state.items.forEach((item) => {
      const row = h("div", "asb-result");
      const info = h("div", "asb-result-text");
      const title = h("div", null, item.title);
      title.title = item.title;
      const note = h("small", null, `${item.source} · 相似度 ${Math.round(item.match * 100)}%${item === state.active ? " · 正在预览" : ""}`);
      info.append(title, note);
      const btn = h("button", null, item === state.active ? "已试播" : "试播");
      btn.type = "button";
      btn.addEventListener("click", () => preview(item));
      row.append(info, btn);
      root.append(row);
    });
  }

  async function search() {
    const keyword = ($("keyword").value || "").trim();
    if (!keyword) return status("请输入影片名或番号", true);
    const token = ++state.searchToken;
    state.busy = true;
    $("search").disabled = true;
    $("results").replaceChildren();
    const variants = searchVariants(keyword);
    status(`正在搜索迅雷与 SubtitleCat ……${variants.length > 1 ? `（${variants.join(" / ")}）` : ""}`);
    // 迅雷按各写法都查一遍；SubtitleCat 只查原词，省一轮请求
    const tasks = variants.map((v) => thunder(v));
    tasks.push(subtitleCat(keyword));
    const settled = await Promise.allSettled(tasks);
    if (token !== state.searchToken) return;
    state.busy = false;
    $("search").disabled = false;
    const entries = settled
      .filter((r) => r.status === "fulfilled")
      .flatMap((r) => r.value)
      .map((r) => Object.assign({}, r, { match: similarity(r.title, keyword) }))
      .filter((r) => r.match >= MIN_MATCH)
      .sort((a, b) => b.match - a.match || b.score - a.score);
    const known = new Set();
    state.items = entries.filter((r) => {
      const key = `${r.source}:${r.title.toLowerCase()}`;
      if (known.has(key)) return false;
      known.add(key);
      return true;
    });
    renderResults();
    const failed = settled.filter((r) => r.status === "rejected");
    if (failed.length) {
      status(`找到 ${state.items.length} 条；${failed.length} 个来源请求失败（接口变化或网络限制）`, true);
    } else {
      status(`找到 ${state.items.length} 条候选字幕，点「试播」校对`);
    }
  }

  async function preview(item) {
    const token = ++state.fetchToken;
    status(`正在获取并解析：${item.title}`);
    try {
      const buffer = await item.fetch();
      if (token !== state.fetchToken) return;
      const parsed = parseSubtitle(decodeSubtitle(buffer), item.format);
      if (!parsed.cues.length) throw new Error("未解析到有效字幕；可能是压缩包或不支持的格式");
      state.active = item;
      state.cues = parsed.cues;
      state.offset = 0;
      state.enabled = true;
      state.lastCue = "";
      if ($("offset")) $("offset").value = "0.0";
      if ($("enabled")) $("enabled").checked = true;
      renderResults();
      updateCue();
      status(`试播中：${parsed.cues.length} 条；末条结束 ${clock(parsed.cues[parsed.cues.length - 1].end)}`);
    } catch (e) {
      if (token === state.fetchToken) status(`预览失败：${e.message}`, true);
    }
  }

  function clock(ms) {
    const v = Math.max(0, Math.round(ms));
    const hh = Math.floor(v / 3600000);
    const mm = Math.floor(v / 60000) % 60;
    const ss = Math.floor(v / 1000) % 60;
    return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
  }

  function toast(message, isError) {
    let node = document.getElementById(`${K}-toast`);
    if (!node) {
      node = h("div");
      node.id = `${K}-toast`;
      document.body.appendChild(node);
    }
    node.textContent = message;
    node.dataset.error = isError ? "1" : "0";
    node.dataset.show = "1";
    clearTimeout(node.__timer);
    node.__timer = setTimeout(() => {
      node.dataset.show = "0";
    }, isError ? 5000 : 2800);
  }

  function refreshSubtitleHint() {
    const line = $("fileinfo");
    if (!line) return;
    const media = state.media;
    if (!media) {
      line.textContent = "未识别到 Amane 码流（在详情页打开影片后才有）";
      return;
    }
    const tracks = (state.stream && state.stream.subtitles) || [];
    const bits = [media.name];
    bits.push(media.dir);
    bits.push(tracks.length ? `已挂 ${tracks.length} 条字幕` : "同目录无字幕");
    line.textContent = bits.join(" · ");
    line.title = media.path;
    if ($("fileName") && !$("fileName").value) $("fileName").value = defaultFileName();
  }

  function addPanel() {
    const panel = document.createElement("aside");
    panel.id = `${K}-panel`;
    panel.innerHTML = `
      <header id="${K}-header">
        <strong>Amane 外挂字幕</strong>
        <div><button id="${K}-fold" type="button" title="收起为小图标">−</button><button id="${K}-close" type="button" title="收起面板，字幕继续播放">×</button></div>
      </header>
      <main id="${K}-body">
        <div id="${K}-fileinfo" class="asb-fileinfo">未识别到 Amane 码流</div>
        <div class="asb-label">影片名 / 搜索词（识别不准可手动改）</div>
        <div class="asb-row"><input id="${K}-keyword" placeholder="输入片名或番号"><button id="${K}-search" type="button">搜索</button></div>
        <div id="${K}-status" class="asb-status"></div>
        <div id="${K}-results" class="asb-results"></div>

        <section class="asb-controls">
          <div class="asb-row asb-between">
            <label><input type="checkbox" id="${K}-enabled" checked>显示外挂字幕</label>
            <label><input type="checkbox" id="${K}-drag">拖动字幕</label>
          </div>
          <label class="asb-label">中文字号 <output id="${K}-zhSizeValue">${settings.zhSize}px</output></label>
          <input type="range" id="${K}-zhSize" min="16" max="64" step="1" value="${settings.zhSize}">
          <label class="asb-label">英文字号 <output id="${K}-enSizeValue">${settings.enSize}px</output></label>
          <input type="range" id="${K}-enSize" min="14" max="52" step="1" value="${settings.enSize}">
          <label class="asb-label">距画面底部 <output id="${K}-bottomValue">${Math.round(settings.bottom)}%</output></label>
          <input type="range" id="${K}-bottom" min="0" max="65" step="1" value="${settings.bottom}">
          <label class="asb-label">底色透明度 <output id="${K}-opacityValue">${settings.opacity}%</output></label>
          <input type="range" id="${K}-opacity" min="0" max="80" step="5" value="${settings.opacity}">
          <div class="asb-row asb-between">
            <label><input type="checkbox" id="${K}-outline" ${settings.outline ? "checked" : ""}>描边阴影</label>
            <label><input type="checkbox" id="${K}-inverted" ${settings.inverted ? "checked" : ""}>交换中英位置</label>
          </div>
          <div class="asb-row asb-between"><span>时间偏移（秒）</span><input type="number" id="${K}-offset" step="0.1" value="0.0"></div>
          <div class="asb-row asb-between">
            <button id="${K}-earlier" type="button">提前 0.5s</button>
            <button id="${K}-later" type="button">延后 0.5s</button>
            <button id="${K}-reset" type="button">重置样式</button>
          </div>
          <div class="asb-hint">播放时按 Alt + ←/→ 微调 0.5 秒，Alt + 0 归零</div>
        </section>

        <section class="asb-save">
          <div class="asb-label">导出文件名</div>
          <input id="${K}-fileName" placeholder="NAME.chs.srt">
          <label class="asb-tight"><input type="checkbox" id="${K}-bakeOffset" checked>把当前偏移烘进时间轴</label>
          <div class="asb-row">
            <button id="${K}-download" type="button" class="asb-primary">下载字幕</button>
          </div>
          <div class="asb-hint">本地已有字幕？把 .srt / .ass 拖到页面或这个面板上即可载入</div>
        </section>

        <small class="asb-disclaimer">试播只把字幕读进内存，不写任何文件；相似度高不代表字幕一定对得上，务必拖到片头对一下。ASS 只取文本，样式丢弃。</small>
      </main>`;
    document.body.append(panel);
    state.panel = panel;
    bindDrop(panel);

    $("status").textContent = state.message;
    $("search").addEventListener("click", search);
    $("keyword").addEventListener("keydown", (e) => {
      if (e.key === "Enter") search();
    });
    $("close").addEventListener("click", () => setPanelOpen(false));
    $("fold").addEventListener("click", () => setPanelOpen(false));
    $("enabled").addEventListener("change", (e) => {
      state.enabled = e.target.checked;
      state.lastCue = "";
      updateCue();
    });
    $("drag").addEventListener("change", (e) => {
      state.editing = e.target.checked;
      placeOverlay();
    });
    [
      ["zhSize", "px"],
      ["enSize", "px"],
      ["bottom", "%"],
      ["opacity", "%"]
    ].forEach(([name, suffix]) => {
      $(name).addEventListener("input", (e) => {
        settings[name] = Number(e.target.value);
        $(`${name}Value`).textContent = `${settings[name]}${suffix}`;
        saveSettings();
        placeOverlay();
        state.lastCue = "";
        updateCue();
      });
    });
    $("outline").addEventListener("change", (e) => {
      settings.outline = e.target.checked;
      saveSettings();
      placeOverlay();
    });
    $("inverted").addEventListener("change", (e) => {
      settings.inverted = e.target.checked;
      saveSettings();
      state.lastCue = "";
      updateCue();
    });
    $("offset").addEventListener("input", (e) => {
      state.offset = clamp(Number(e.target.value) || 0, -3600, 3600);
      state.lastCue = "";
      updateCue();
    });
    $("earlier").addEventListener("click", () => adjustOffset(-0.5));
    $("later").addEventListener("click", () => adjustOffset(0.5));
    $("reset").addEventListener("click", () => {
      Object.assign(settings, DEFAULTS);
      saveSettings();
      ["zhSize", "enSize", "bottom", "opacity"].forEach((key) => {
        $(key).value = settings[key];
        $(`${key}Value`).textContent = `${settings[key]}${key === "bottom" || key === "opacity" ? "%" : "px"}`;
      });
      $("outline").checked = settings.outline;
      $("inverted").checked = settings.inverted;
      placeOverlay();
      state.lastCue = "";
      updateCue();
    });
    $("download").addEventListener("click", exportFile);
  }

  function adjustOffset(delta) {
    state.offset = Math.round((state.offset + delta) * 10) / 10;
    if ($("offset")) $("offset").value = state.offset.toFixed(1);
    state.lastCue = "";
    updateCue();
  }

  /* ------------------------------------------------------------ 位置与显隐 */

  function viewportSize() {
    return { w: document.documentElement.clientWidth || innerWidth, h: document.documentElement.clientHeight || innerHeight };
  }

  function moveIntoView(el, x, y) {
    const { w, h } = viewportSize();
    const width = el.offsetWidth || 44;
    const height = el.offsetHeight || 44;
    el.style.left = `${clamp(x, 0, Math.max(0, w - width))}px`;
    el.style.top = `${clamp(y, 0, Math.max(0, h - height))}px`;
    el.style.right = "auto";
    el.style.bottom = "auto";
  }

  function rememberPosition(el, name) {
    ui[name] = { x: parseFloat(el.style.left) || 0, y: parseFloat(el.style.top) || 0 };
    saveUI();
  }

  function positionPanel() {
    const el = state.panel;
    if (!el) return;
    const { w, h } = viewportSize();
    const edge = 12;
    el.style.position = "fixed";
    el.style.left = `${Math.max(edge, w - Math.min(390, w - 2 * edge) - edge)}px`;
    el.style.top = `${edge}px`;
    el.style.right = "auto";
    el.style.bottom = "auto";
    el.style.maxHeight = `${Math.max(120, h - 2 * edge)}px`;
  }

  function applySavedPosition(el, name) {
    if (name === "panel") return positionPanel();
    const stored = ui[name];
    const { w, h } = viewportSize();
    // 默认贴左下，避开播放器原生控制条与浮窗右下角的胶囊
    moveIntoView(el, Number.isFinite(stored && stored.x) ? stored.x : 14, Number.isFinite(stored && stored.y) ? stored.y : Math.max(0, h - 120));
  }

  function enableDrag(el, handle, name) {
    let down = null;
    handle.style.touchAction = "none";
    handle.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || event.target.closest("button,input,a,select")) return;
      const rect = el.getBoundingClientRect();
      down = { id: event.pointerId, x: event.clientX, y: event.clientY, left: rect.left, top: rect.top, moved: false };
      handle.setPointerCapture(event.pointerId);
      event.preventDefault();
      event.stopPropagation();
    });
    handle.addEventListener("pointermove", (event) => {
      if (!down || event.pointerId !== down.id) return;
      const dx = event.clientX - down.x;
      const dy = event.clientY - down.y;
      if (Math.abs(dx) + Math.abs(dy) > 5) down.moved = true;
      if (down.moved) moveIntoView(el, down.left + dx, down.top + dy);
    });
    const end = (event) => {
      if (!down || event.pointerId !== down.id) return;
      if (down.moved) {
        rememberPosition(el, name);
        if (name === "launcher") el.dataset.justDragged = "1";
      }
      down = null;
    };
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
  }

  function setPanelOpen(open) {
    ui.open = open;
    saveUI();
    if (!state.panel || !state.launcher) return;
    state.panel.hidden = !open;
    state.launcher.hidden = open;
    if (open) applySavedPosition(state.panel, "panel");
    else applySavedPosition(state.launcher, "launcher");
  }

  function createLauncher() {
    const launcher = document.createElement("button");
    launcher.id = `${K}-launcher`;
    launcher.type = "button";
    launcher.title = "Amane 外挂字幕（点击打开，按住拖动位置）";
    launcher.textContent = "字幕";
    document.body.appendChild(launcher);
    state.launcher = launcher;
    enableDrag(launcher, launcher, "launcher");
    launcher.addEventListener("click", (event) => {
      event.stopPropagation();
      if (launcher.dataset.justDragged === "1") {
        launcher.dataset.justDragged = "";
        return;
      }
      setPanelOpen(true);
    });
    launcher.addEventListener("dblclick", (e) => e.stopPropagation());
    applySavedPosition(launcher, "launcher");
    setPanelOpen(ui.open !== false);
  }

  function placeUI() {
    if (!state.panel || !state.launcher) return;
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    const host = fs && fs !== state.video ? fs : document.body;
    if (host && state.panel.parentNode !== host) host.appendChild(state.panel);
    if (host && state.launcher.parentNode !== host) host.appendChild(state.launcher);
    if (!state.panel.hidden) applySavedPosition(state.panel, "panel");
    if (!state.launcher.hidden) applySavedPosition(state.launcher, "launcher");
  }

  /* ------------------------------------------------------------ 生命周期 */

  async function updateLifeCycle() {
    const video = findVideo();
    const meta = video ? parsePlaybackUrl(video.currentSrc || video.src || "") : null;
    const key = meta ? `${meta.sourceId}/${meta.metaId}/${meta.key || ""}` : "";
    const pageChanged = state.lastPath !== location.pathname + location.search;
    const fileChanged = key !== state.lastKey;

    if (fileChanged) {
      // 换片/换源：字幕必须清掉，否则会用上一部的时间轴盖这一部
      state.active = null;
      state.cues = [];
      state.offset = 0;
      state.lastCue = "";
      state.fetchToken++;
      state.stream = null;
      if ($("offset")) $("offset").value = "0.0";
      if ($("fileName")) $("fileName").value = "";
      if ($("keyword") && $("keyword").value === state.keywordAuto) $("keyword").value = "";
      state.keywordAuto = "";
      state.media = null;
      renderResults();
      state.lastKey = key;
    }
    state.video = video;
    state.meta = meta;
    state.lastPath = location.pathname + location.search;

    if (meta && (!state.media || fileChanged)) {
      try {
        const [media, streams] = await Promise.all([loadMedia(meta), loadStream(meta)]);
        if (state.lastKey !== key) return;
        state.media = media;
        state.stream = streams.stream;
        if (media) {
          const keyword = codeOf(media.base) || normalize(media.base);
          const input = $("keyword");
          if (input && keyword && (!input.value.trim() || input.value === state.keywordAuto)) {
            input.value = keyword;
            state.keywordAuto = keyword;
          }
          if ($("fileName") && !$("fileName").value) $("fileName").value = defaultFileName();
        }
        refreshSubtitleHint();
        const tracks = (streams.stream && streams.stream.subtitles) || [];
        if (!tracks.length && media && settings.autoSearch && state.keywordAuto && fileChanged) {
          status("这部片子同目录还没有字幕，正在自动搜索 ……");
          search();
        } else if (tracks.length) {
          status(`同目录已有 ${tracks.length} 条字幕（播放器字幕菜单里可直接选）`);
        }
      } catch (e) {
        if (state.lastKey === key) {
          state.media = null;
          refreshSubtitleHint();
        }
      }
    }

    if (state.overlay) {
      placeOverlay();
      updateCue();
    }
  }

  function boot() {
    if (!document.body) {
      setTimeout(boot, 200);
      return;
    }
    if (!/^\/meta\//.test(location.pathname)) {
      // 只有详情页有播放器；从片库点进来是前端路由不刷新页面，这种情况刷新一次即可
      return;
    }
    addPanel();
    createLauncher();
    createOverlay();
    updateLifeCycle();
    setInterval(updateLifeCycle, 400);
    // 字幕跟着时间轴走：timeupdate 约 4 次/秒，边界处可能晚几十毫秒，所以播放时用 rAF 补
    setInterval(() => {
      if (state.video && !state.video.paused) updateCue();
    }, 80);
    document.addEventListener("fullscreenchange", () => setTimeout(() => { placeOverlay(); placeUI(); }, 50));
    document.addEventListener("webkitfullscreenchange", () => setTimeout(() => { placeOverlay(); placeUI(); }, 50));
    window.addEventListener("resize", () => {
      if (!state.panel.hidden) applySavedPosition(state.panel, "panel");
      if (!state.launcher.hidden) applySavedPosition(state.launcher, "launcher");
    });
    // Alt + ←/→ 调偏移；Alt + 0 归零。输入框里不劫持。
    document.addEventListener("keydown", (e) => {
      if (!e.altKey || !state.cues.length) return;
      const tag = (e.target && e.target.tagName) || "";
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        adjustOffset(-0.5);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        adjustOffset(0.5);
      } else if (e.key === "0") {
        e.preventDefault();
        state.offset = 0;
        if ($("offset")) $("offset").value = "0.0";
        state.lastCue = "";
        updateCue();
      }
    }, true);
  }

  /* ------------------------------------------------------------ 样式 */

  const CSS = `
    #${K}-panel[hidden],#${K}-launcher[hidden]{display:none!important}
    #${K}-launcher{position:fixed;z-index:2147483500;width:46px;height:46px;border:1px solid #3c4453;
      border-radius:50%;background:#1b1d22;color:#e6e8eb;box-shadow:0 4px 16px #000a;cursor:grab;touch-action:none;
      user-select:none;font:500 12px system-ui,-apple-system,'Segoe UI',sans-serif;opacity:.92}
    #${K}-launcher:hover{opacity:1;border-color:#4dabf7;color:#d7ecff}
    #${K}-launcher:active{cursor:grabbing}
    #${K}-panel{position:fixed!important;z-index:2147483500;width:min(392px,calc(100vw - 24px));overflow-y:auto;
      overflow-x:hidden;background:#16181d;color:#e9ecef;border:1px solid #3f4653;border-radius:11px;
      box-shadow:0 14px 44px #000b;font:12px/1.55 system-ui,-apple-system,'Segoe UI',sans-serif}
    #${K}-panel *{box-sizing:border-box}
    #${K}-panel.dropping{outline:2px dashed #4dabf7;outline-offset:-4px}
    #${K}-panel header{position:sticky;top:0;z-index:2;background:#22252c;display:flex;justify-content:space-between;
      align-items:center;padding:9px 12px;user-select:none}
    #${K}-panel header strong{font-weight:500;font-size:13px}
    #${K}-panel header button{margin-left:5px}
    #${K}-body{padding:12px}
    #${K}-panel button{color:#fff;background:#2f4f86;border:0;border-radius:6px;padding:6px 9px;cursor:pointer;
      font:inherit;white-space:nowrap}
    #${K}-panel button:hover{background:#3a62a4}
    #${K}-panel button:disabled{opacity:.4;cursor:default}
    #${K}-panel input:not([type=checkbox]):not([type=range]){width:100%;min-width:0;background:#0d0f13;
      border:1px solid #444c5a;color:#fff;border-radius:6px;padding:6px 7px;font:inherit}
    #${K}-panel input[type=range]{width:100%;accent-color:#4dabf7}
    #${K}-panel input[type=checkbox]{accent-color:#4dabf7;cursor:pointer}
    #${K}-panel label{cursor:pointer}
    #${K}-keyword{flex:1}
    #${K}-offset{width:82px}
    .asb-row{display:flex;gap:7px;align-items:center}
    .asb-between{justify-content:space-between}
    .asb-label{display:block;margin:8px 0 3px;color:#c3ccd9}
    .asb-label output{float:right;color:#8fb8ff}
    .asb-fileinfo{margin-bottom:8px;padding:7px 9px;border-radius:7px;background:#0f1116;border:1px solid #2b323e;
      color:#9fb0c6;font-size:11px;line-height:1.5;word-break:break-all}
    .asb-status{margin:8px 0;color:#a8c1e2;min-height:18px}
    .asb-results{max-height:168px;overflow:auto;border-top:1px solid #ffffff1f;border-bottom:1px solid #ffffff1f}
    .asb-result{display:flex;gap:6px;align-items:center;padding:7px 0;border-bottom:1px solid #ffffff14}
    .asb-result-text{min-width:0;flex:1}
    .asb-result-text>div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .asb-result-text small{color:#93a3b8}
    .asb-controls{padding-top:4px;border-top:1px solid #ffffff1f;margin-top:8px}
    .asb-controls .asb-row{margin:8px 0}
    .asb-controls .asb-row button{flex:1}
    .asb-hint{margin-top:6px;color:#8b98a9;font-size:11px}
    .asb-save{margin-top:10px;padding-top:8px;border-top:1px solid #ffffff1f}
    .asb-tight{display:block;margin:7px 0;color:#c3ccd9}
    .asb-primary{background:#267451!important;flex:1}
    .asb-primary:hover{background:#2e8a5f!important}
    .asb-disclaimer{display:block;margin-top:10px;color:#8b98a9;font-size:11px;line-height:1.6}
    #${K}-overlay{position:fixed;z-index:2147483400;pointer-events:none;display:flex;flex-direction:column;
      justify-content:flex-end;align-items:center;box-sizing:border-box;text-align:center;padding-left:3%;padding-right:3%;
      color:#fff;text-shadow:var(--shadow);font-family:Arial,'Microsoft YaHei',sans-serif;white-space:pre-line;overflow:hidden}
    #${K}-overlay #${K}-zh,#${K}-overlay #${K}-en{line-height:1.36;max-width:95%;overflow-wrap:anywhere;
      background:rgba(0,0,0,var(--back-opacity));border-radius:4px;padding:0 4px}
    #${K}-overlay #${K}-draglabel{display:none;font-size:12px;background:#2f4f86c0;border-radius:5px;padding:3px 7px}
    #${K}-overlay.editing{pointer-events:auto;cursor:grab;outline:2px dashed #62aaffaa;touch-action:none}
    #${K}-overlay.editing #${K}-draglabel{display:block}
    #${K}-overlay.editing:active{cursor:grabbing}
    #${K}-toast{position:fixed;left:50%;bottom:22px;transform:translate(-50%,10px);z-index:2147483600;
      max-width:min(520px,90vw);padding:10px 14px;border-radius:8px;background:#1b1d22;border:1px solid #373a40;
      color:#e9ecef;font:13px/1.45 system-ui,-apple-system,'Segoe UI',sans-serif;box-shadow:0 10px 28px #000a;
      opacity:0;pointer-events:none;transition:opacity .16s,transform .16s}
    #${K}-toast[data-show='1']{opacity:1;transform:translate(-50%,0)}
    #${K}-toast[data-error='1']{border-color:#e03131;color:#ffc9c9}
  `;

  if (typeof GM_addStyle === "function") GM_addStyle(CSS);
  else {
    const style = document.createElement("style");
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  boot();
})();
