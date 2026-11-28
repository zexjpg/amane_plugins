// ==UserScript==
// @name         Amane 浮窗播放器
// @namespace    https://github.com/zexjpg/amane_plugins
// @version      0.3.2
// @description  把 Amane 详情页的播放器换成浮窗或独立窗口：点击文件才加载，关闭即停流，内置面板自动收起
// @author       zexjpg
// @license      MIT
// @supportURL   https://github.com/zexjpg/amane_plugins/issues
// @updateURL    https://raw.githubusercontent.com/zexjpg/amane_plugins/main/userscript/amane-float-player.user.js
// @downloadURL  https://raw.githubusercontent.com/zexjpg/amane_plugins/main/userscript/amane-float-player.user.js
// @match        http://*/meta/*
// @match        https://*/meta/*
// @grant        none
// @run-at       document-idle
// ==/UserScript==

/*
 * 设计要点
 * - 不转码、不新增服务：视频与字幕都走 Amane 自己的 /api/playback 端点，同源 cookie 鉴权，
 *   解码全部在浏览器完成，服务端只负责按 Range 吐字节。
 * - 懒加载：窗口里没有 src，点「播放」才把地址挂上去，所以进详情页不会自己开始播。
 * - 关闭即停流：close() 里 pause + 移除 src + load()，立刻断开连接，不用切页面。
 * - 注入点不依赖组件结构：扫文本节点找「像路径的字符串」，命中后按文件名与码流列表对上，
 *   Amane 前端改版只要路径还是纯文本就仍然有效。
 */

(function () {
  "use strict";

  if (window.__amaneFloatPlayer) return;
  window.__amaneFloatPlayer = "0.3.2";

  var CFG = {
    //: 播放源 ID，与插件 descriptor 的 id 一致
    sourceId: "nas.local",
    //: 路径文本里允许的视频扩展名
    videoExt: /\.(mp4|m4v|mov|webm|mkv|avi|wmv|flv|ts|m2ts|mts|mpg|mpeg|strm|iso)$/i,
    //: 码流列表缓存时长（毫秒）
    streamTtl: 20000,
    //: 窗口默认几何
    defaultRect: { x: 0, y: 0, w: 880, h: 520 },
    minSize: { w: 360, h: 220 },
    maxState: "amane-fp-rect",
    maxVolume: "amane-fp-volume",
    maxTrack: "amane-fp-track",
    maxHidePanel: "amane-fp-hide-panel",
    maxMode: "amane-fp-mode2",
    maxWinRect: "amane-fp-win-rect",
    //: 内置播放面板里 video 的地址前缀. 预告片的 src 是站外直链, 不含这段, 因此不会被误伤.
    panelMarker: "/api/playback/"
  };

  var STORE = {
    get: function (key, fallback) {
      try {
        var raw = localStorage.getItem(key);
        return raw == null ? fallback : JSON.parse(raw);
      } catch (e) {
        return fallback;
      }
    },
    set: function (key, value) {
      try {
        localStorage.setItem(key, JSON.stringify(value));
      } catch (e) {
        /* 隐私模式下写不了，忽略 */
      }
    }
  };

  /* ------------------------------------------------------------ 小工具 */

  function h(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function icon(path, size) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", size || 14);
    svg.setAttribute("height", size || 14);
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    var p = document.createElementNS(ns, "path");
    p.setAttribute("d", path);
    svg.appendChild(p);
    return svg;
  }

  function shortName(item) {
    var label = String((item && item.name) || (item && item.key) || "");
    var sep = label.lastIndexOf(" · ");
    return sep >= 0 ? label.slice(sep + 3).trim() : label;
  }

  function basename(path) {
    var text = String(path || "").replace(/[\\/]+$/, "");
    var idx = Math.max(text.lastIndexOf("\\"), text.lastIndexOf("/"));
    return idx >= 0 ? text.slice(idx + 1) : text;
  }

  function toast(message, isError) {
    var node = document.querySelector(".afp-toast");
    if (!node) {
      node = h("div", "afp-toast");
      document.body.appendChild(node);
    }
    node.textContent = message;
    node.setAttribute("data-error", isError ? "1" : "0");
    node.setAttribute("data-show", "1");
    clearTimeout(node.__timer);
    node.__timer = setTimeout(function () {
      node.setAttribute("data-show", "0");
    }, isError ? 5000 : 2400);
  }

  /* ------------------------------------------------------------ 样式 */

  function injectStyle() {
    if (document.getElementById("afp-style")) return;
    var css = [
      /* 行内按钮 */
      ".afp-btn{display:inline-flex;align-items:center;gap:6px;height:26px;padding:0 9px;margin-left:8px;",
      "border-radius:6px;border:1px solid rgba(120,130,150,.35);background:transparent;color:inherit;",
      "font:inherit;font-size:12px;line-height:1;cursor:pointer;vertical-align:middle;white-space:nowrap;",
      "opacity:.85;flex:none;align-self:center;transition:background .15s,opacity .15s,border-color .15s}",
      ".afp-btn:hover{opacity:1;background:rgba(77,171,247,.14);border-color:#4dabf7}",
      ".afp-btn svg{flex:none}",
      /* 悬浮入口 */
      ".afp-fab{position:fixed;right:18px;bottom:18px;z-index:2147482900;display:flex;align-items:center;gap:8px;",
      "height:40px;padding:0 14px;border-radius:20px;border:1px solid rgba(255,255,255,.14);",
      "background:#1b1d22;color:#e6e8eb;font:500 13px/1 system-ui,-apple-system,'Segoe UI',sans-serif;",
      "cursor:pointer;box-shadow:0 6px 20px rgba(0,0,0,.35);opacity:.92}",
      ".afp-fab:hover{opacity:1;border-color:#4dabf7}",
      ".afp-fab[data-active='1']{background:#12324d;border-color:#4dabf7;color:#d7ecff}",
      /* 码流选择面板 */
      ".afp-picker{position:fixed;right:18px;bottom:66px;z-index:2147482901;width:340px;max-height:52vh;",
      "overflow:auto;border-radius:10px;border:1px solid rgba(255,255,255,.12);background:#1b1d22;",
      "box-shadow:0 12px 32px rgba(0,0,0,.45);padding:8px;display:none;",
      "font:13px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;color:#e6e8eb}",
      ".afp-picker[data-open='1']{display:block}",
      ".afp-picker-item{display:flex;flex-direction:column;gap:2px;padding:8px 10px;border-radius:7px;cursor:pointer}",
      ".afp-picker-item:hover{background:rgba(77,171,247,.14)}",
      ".afp-picker-item[data-disabled='1']{cursor:not-allowed;opacity:.55}",
      ".afp-picker-name{font-weight:500;word-break:break-all}",
      ".afp-picker-meta{font-size:11px;opacity:.6}",
      /* 播放窗口 */
      ".afp-win{position:fixed;z-index:2147483000;display:none;flex-direction:column;",
      "border-radius:10px;overflow:hidden;background:#101114;border:1px solid rgba(255,255,255,.14);",
      "box-shadow:0 18px 48px rgba(0,0,0,.55);color:#e6e8eb;",
      "font:13px/1.4 system-ui,-apple-system,'Segoe UI',sans-serif}",
      ".afp-win[data-open='1']{display:flex}",
      ".afp-win[data-max='1']{border-radius:0}",
      ".afp-bar{display:flex;align-items:center;gap:8px;height:34px;padding:0 6px 0 10px;",
      "background:#181a1f;cursor:move;user-select:none;flex:none}",
      ".afp-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;opacity:.85}",
      ".afp-act{width:26px;height:24px;display:inline-flex;align-items:center;justify-content:center;",
      "border-radius:5px;border:0;background:transparent;color:#c9ced6;cursor:pointer}",
      ".afp-act:hover{background:rgba(255,255,255,.1);color:#fff}",
      ".afp-act[data-close='1']:hover{background:#c92a2a;color:#fff}",
      ".afp-body{position:relative;flex:1;min-height:0;background:#000}",
      ".afp-body video{width:100%;height:100%;display:block;background:#000}",
      ".afp-resize{position:absolute;right:0;bottom:0;width:16px;height:16px;cursor:nwse-resize;",
      "background:linear-gradient(135deg,transparent 50%,rgba(255,255,255,.35) 50%);z-index:2}",
      ".afp-win[data-max='1'] .afp-resize{display:none}",
      /* 最小化后的胶囊 */
      ".afp-mini{position:fixed;right:18px;bottom:66px;z-index:2147483000;display:none;align-items:center;gap:10px;",
      "height:40px;padding:0 6px 0 14px;border-radius:20px;background:#181a1f;color:#e6e8eb;",
      "border:1px solid rgba(255,255,255,.16);box-shadow:0 8px 24px rgba(0,0,0,.45);",
      "font:12px/1 system-ui,-apple-system,'Segoe UI',sans-serif}",
      ".afp-mini[data-open='1']{display:flex}",
      ".afp-mini-label{max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer}",
      /* 提示条 */
      ".afp-toast{position:fixed;right:18px;bottom:66px;z-index:2147483001;max-width:420px;padding:10px 14px;",
      "border-radius:8px;background:#1b1d22;border:1px solid #373a40;color:#e9ecef;font-size:13px;line-height:1.45;",
      "box-shadow:0 10px 28px rgba(0,0,0,.5);opacity:0;transform:translateY(8px);transition:opacity .16s,transform .16s;",
      "pointer-events:none;font-family:system-ui,-apple-system,'Segoe UI',sans-serif}",
      ".afp-toast[data-show='1']{opacity:1;transform:translateY(0)}",
      ".afp-toast[data-error='1']{border-color:#e03131;color:#ffc9c9}",
      /* 内置播放面板: 由浮窗接管时整块收起 */
      ".afp-panel-hidden{display:none!important}",
      /* 打开方式切换 */
      ".afp-modes{display:flex;gap:6px;padding:8px 10px 0}",
      ".afp-mode{flex:1;height:26px;border-radius:6px;border:1px solid rgba(255,255,255,.15);",
      "background:transparent;color:#cfd4da;font:12px/1 system-ui,sans-serif;cursor:pointer}",
      ".afp-mode[data-on='1']{background:#12324d;border-color:#4dabf7;color:#d7ecff}",
      /* 面板里的开关 */
      ".afp-picker-tip{padding:6px 10px 0;font-size:11px;opacity:.5}",
      ".afp-picker-foot{margin-top:6px;padding:8px 10px 4px;border-top:1px solid rgba(255,255,255,.1);",
      "display:flex;align-items:center;gap:8px;font-size:12px;opacity:.75;cursor:pointer}",
      ".afp-picker-foot input{accent-color:#4dabf7;cursor:pointer}",
      /* 拖拽/缩放时全局禁选 */
      "body[data-afp-dragging='1']{user-select:none!important}"
    ].join("");
    var style = h("style");
    style.id = "afp-style";
    style.textContent = css;
    (document.head || document.documentElement).appendChild(style);
  }

  /* ------------------------------------------------------------ 码流列表 */

  var streamCache = { metaId: null, at: 0, items: null };
  //: 已经报过「没匹配到码流」的路径, 避免 MutationObserver 反复扫时刷屏
  var warnedPaths = {};

  function metaIdFromUrl() {
    var match = location.pathname.match(/^\/meta\/(\d+)/);
    return match ? Number(match[1]) : null;
  }

  function fetchStreams(metaId, force) {
    var now = Date.now();
    if (
      !force &&
      streamCache.metaId === metaId &&
      streamCache.items &&
      now - streamCache.at < CFG.streamTtl
    ) {
      return Promise.resolve(streamCache.items);
    }
    var url = "/api/playback/" + encodeURIComponent(CFG.sourceId) + "/" + metaId + "/streams";
    return fetch(url, { credentials: "same-origin" })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function (data) {
        var items = (data && data.items) || [];
        streamCache = { metaId: metaId, at: now, items: items };
        return items;
      });
  }

  /**
   * 按文件名找码流.
   *
   * 接口返回的 ``name`` 不是裸文件名: 主机会拼成「来源名 · 流的展示名」
   * (例如 ``本机文件 · ABC-123.mp4``), 所以先按整串比, 再剥掉 ``· `` 前缀比, 最后按后缀兜底.
   */
  function streamByName(items, name) {
    var target = String(name || "").trim().toLowerCase();
    if (!target) return null;
    var fallback = null;
    for (var i = 0; i < items.length; i++) {
      var label = String(items[i].name || "");
      var lower = label.trim().toLowerCase();
      if (lower === target) return items[i];
      var sep = lower.lastIndexOf(" · ");
      if (sep >= 0 && lower.slice(sep + 3).trim() === target) return items[i];
      if (!fallback && lower.slice(-target.length) === target) fallback = items[i];
    }
    return fallback;
  }

  //: 诊断模式: 地址里带 ?afp_debug=1 就打开, 用来定位"按钮没插进去"这类问题
  var DEBUG = false;
  try {
    DEBUG = /[?&]afp_debug=1/.test(location.search) || window.localStorage.getItem("amane-fp-debug") === "1";
  } catch (e) {}

  var debugLines = [];
  function afpDebug(line) {
    if (!DEBUG) return;
    debugLines.push(line);
    if (debugLines.length > 40) debugLines.shift();
    var box = document.getElementById("afp-debug");
    if (!box) {
      box = h("pre");
      box.id = "afp-debug";
      box.style.cssText = "position:fixed;left:8px;bottom:8px;z-index:2147483647;max-width:52vw;max-height:46vh;" +
        "overflow:auto;margin:0;padding:8px 10px;border-radius:6px;background:rgba(0,0,0,.86);color:#7ee787;" +
        "font:11px/1.5 ui-monospace,Consolas,monospace;white-space:pre-wrap;pointer-events:none";
      document.body.appendChild(box);
    }
    box.textContent = debugLines.join("\n");
  }

  /* ------------------------------------------------------------ 打开方式 */

  //: 直接点击的默认行为就是浮窗：不弹窗、不打断当前页；要独立窗口按 Shift 或在这里切换
  var DEFAULT_MODE = "float";

  function defaultMode() {
    return DEFAULT_MODE;
  }

  function currentMode() {
    var stored = STORE.get(CFG.maxMode, null);
    return stored === "window" || stored === "float" ? stored : defaultMode();
  }

  function otherMode() {
    return currentMode() === "window" ? "float" : "window";
  }

  function setMode(mode) {
    STORE.set(CFG.maxMode, mode);
  }

  function esc(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function absolute(href) {
    try {
      return new URL(href, location.href).href;
    } catch (e) {
      return href;
    }
  }

  /**
   * 播放进度记录.
   *
   * 这个函数必须**自包含**：独立窗口里是把它的源码 `toString()` 塞进子文档执行的，
   * 子窗口是 about:blank、继承 opener 的同源身份，所以两边读写的是同一份 localStorage。
   */
  function progressRuntime(video, onResume) {
    var KEY = "amane-fp-progress";
    var MAX_ENTRIES = 500;
    var TAIL_GUARD = 15;          // 距片尾多少秒算看完（短片段会按比例缩小）
    var MIN_KEEP = 5;             // 开头 5 秒不值得记
    var THROTTLE = 5000;          // 5 秒写一次，localStorage 是同步 IO
    var DURATION_TOLERANCE = 60;  // 时长差超过 60 秒判定换了文件

    function readAll() {
      try {
        return JSON.parse(window.localStorage.getItem(KEY)) || {};
      } catch (e) {
        return {};
      }
    }

    function writeAll(data) {
      try {
        window.localStorage.setItem(KEY, JSON.stringify(data));
      } catch (e) {
        /* 隐私模式或超配额，放弃记录 */
      }
    }

    function fileKey() {
      return video.getAttribute("data-afp-key") || "";
    }

    // 20 秒的短片若固定留 15 秒尾巴，几乎所有位置都会被判"看完"，所以按 5% 收缩、封顶 15 秒
    function tailGuard(total) {
      return Math.min(TAIL_GUARD, Math.max(2, total * 0.05));
    }

    function save() {
      var key = fileKey();
      var total = video.duration;
      if (!key || !total || !isFinite(total)) return;
      var at = video.currentTime;
      var data = readAll();
      if (at < MIN_KEEP || at > total - tailGuard(total)) {
        if (data[key]) {
          delete data[key];
          writeAll(data);
        }
        return;
      }
      data[key] = { t: Math.round(at), d: Math.round(total), at: Date.now() };
      var keys = Object.keys(data);
      if (keys.length > MAX_ENTRIES) {
        keys.sort(function (a, b) {
          return (data[a].at || 0) - (data[b].at || 0);
        });
        for (var i = 0; i < keys.length - MAX_ENTRIES; i++) delete data[keys[i]];
      }
      writeAll(data);
    }

    var lastWrite = 0;
    video.addEventListener("timeupdate", function () {
      var now = Date.now();
      if (now - lastWrite < THROTTLE) return;
      lastWrite = now;
      save();
    });
    video.addEventListener("pause", save);
    video.addEventListener("ended", save);
    // 关闭浮窗时 src 会被立刻摘掉，pause 事件可能来不及派发，用自定义事件兜一次
    video.addEventListener("afp-save", save);
    window.addEventListener("beforeunload", save);

    video.addEventListener("loadedmetadata", function () {
      var key = fileKey();
      var data = readAll();
      var entry = data[key];
      if (!entry) return;
      if (Math.abs((entry.d || 0) - video.duration) > DURATION_TOLERANCE) {
        delete data[key];
        writeAll(data);
        return;
      }
      if (entry.t >= video.duration - tailGuard(video.duration)) return;
      try {
        video.currentTime = entry.t;
      } catch (e) {
        return;
      }
      if (typeof onResume === "function") onResume(entry.t);
    });
  }

  //: 读一条进度（给按钮文案与列表用）
  function readProgress(key) {
    if (!key) return null;
    try {
      var data = JSON.parse(window.localStorage.getItem("amane-fp-progress")) || {};
      var entry = data[key];
      if (!entry || !entry.d) return null;
      if (entry.t >= entry.d - Math.min(15, Math.max(2, entry.d * 0.05))) return null;
      return entry;
    } catch (e) {
      return null;
    }
  }

  function fmtClock(seconds) {
    var total = Math.max(0, Math.round(seconds || 0));
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    var mm = h ? ("0" + m).slice(-2) : String(m);
    var ss = ("0" + s).slice(-2);
    return h ? h + ":" + mm + ":" + ss : mm + ":" + ss;
  }

  /**
   * 独立播放窗口的文档.
   *
   * 用 about:blank + document.write 而不是自己起服务：空白页继承 opener 的同源身份，
   * /api/playback 的 cookie 鉴权照旧有效，也不需要额外端口。地址一律转成绝对路径，
   * 因为 about:blank 没有可用的 base URL。
   */
  function buildWindowDocument(item) {
    var title = esc(shortName(item));
    var tracks = (item.subtitles || [])
      .map(function (track, index) {
        return (
          '<track kind="subtitles" label="' + esc(track.label || "字幕 " + (index + 1)) + '"' +
          ' srclang="' + esc(track.language || "") + '"' +
          ' src="' + esc(absolute(track.href)) + '"' + (index === 0 ? " default" : "") + ">"
        );
      })
      .join("");
    // 把进度运行时的源码塞进子文档: 子窗口是 about:blank, 与父页同源, 共用一份 localStorage
    var runtime = "(" + progressRuntime.toString() + ")(document.querySelector('video'));";
    return [
      "<!doctype html><html lang=zh-CN><head><meta charset=utf-8>",
      "<title>" + title + "</title>",
      "<style>",
      "html,body{margin:0;height:100%;background:#0b0c0f;overflow:hidden}",
      "video{width:100%;height:100%;display:block;background:#000;outline:0}",
      "#hud{position:fixed;top:0;left:0;right:0;padding:8px 14px;pointer-events:none;",
      "font:12px/1.4 system-ui,-apple-system,'Segoe UI',sans-serif;color:#e6e8eb;",
      "background:linear-gradient(180deg,rgba(0,0,0,.72),rgba(0,0,0,0));opacity:0;transition:opacity .2s}",
      "body:hover #hud,body[data-paused='1'] #hud{opacity:1}",
      "#hud b{font-weight:500}",
      "#hud span{opacity:.65;margin-left:10px}",
      "</style></head><body>",
      '<video controls autoplay playsinline preload="metadata" data-afp-key="' + esc(item.key || "") + '"',
      ' src="' + esc(absolute(item.href)) + '">',
      tracks,
      "</video>",
      '<div id="hud"><b>' + title + "</b><span>空格 播放/暂停 · ←/→ 5 秒 · M 静音 · F 全屏</span></div>",
      "<script>",
      "(function(){",
      "var v=document.querySelector('video');",
      runtime,
      "document.title=document.title;",
      "function sync(){document.body.setAttribute('data-paused', v.paused?'1':'0');}",
      "v.addEventListener('play',sync);v.addEventListener('pause',sync);sync();",
      "window.addEventListener('keydown',function(e){",
      "if(e.target.tagName==='INPUT')return;",
      "var k=e.key;",
      "if(k===' '||k==='k'){e.preventDefault();v.paused?v.play():v.pause();}",
      "else if(k==='ArrowLeft'){v.currentTime=Math.max(0,v.currentTime-5);}",
      "else if(k==='ArrowRight'){v.currentTime=Math.min(v.duration||1e9,v.currentTime+5);}",
      "else if(k==='m'||k==='M'){v.muted=!v.muted;}",
      "else if(k==='f'||k==='F'){if(document.fullscreenElement){document.exitFullscreen();}else{document.documentElement.requestFullscreen().catch(function(){});}}",
      "});",
      "try{window.opener.postMessage({afp:'win-ready',title:document.title},'*');}catch(err){}",
      "window.addEventListener('beforeunload',function(){",
      "try{window.opener.postMessage({afp:'win-size',w:window.outerWidth,h:window.outerHeight},'*');}catch(err){}",
      "});",
      "})();",
      "<\/script>",
      "</body></html>"
    ].join("");
  }

  function openInWindow(item) {
    var rect = STORE.get(CFG.maxWinRect, null) || { w: 1180, h: 720 };
    var features = [
      "popup=yes",
      "width=" + Math.max(480, Math.min(rect.w || 1180, 3840)),
      "height=" + Math.max(320, Math.min(rect.h || 720, 2160))
    ].join(",");
    var win = null;
    try {
      win = window.open("", "amane-player-" + (item.key || "x"), features);
    } catch (e) {
      win = null;
    }
    if (!win) return false;
    try {
      win.document.open();
      win.document.write(buildWindowDocument(item));
      win.document.close();
      win.focus();
    } catch (e) {
      return false;
    }
    return true;
  }

  window.addEventListener("message", function (event) {
    var data = event.data || {};
    if (data.afp === "win-size") {
      var w = Number(data.w);
      var h = Number(data.h);
      if (w > 320 && h > 240) STORE.set(CFG.maxWinRect, { w: Math.round(w), h: Math.round(h) });
      scheduleScan();
      return;
    }
    if (data.afp === "win-ready") {
      // 子窗口的文档真的跑起来了才回报; 收不到这条说明被拦或写入失败
      toast("已在新窗口播放：" + (data.title || ""), false);
    }
  });

  /* ------------------------------------------------------------ 行内按钮 */


  function looksLikePath(text) {
    var value = String(text || "").trim();
    if (value.length < 5 || value.length > 300) return false;
    if (!CFG.videoExt.test(value)) return false;
    if (/^[A-Za-z]:[\\/]/.test(value)) return true;
    if (/^\\\\[^\\/]+[\\/]/.test(value)) return true;
    // 之前写成 indexOf("/") > 0 —— 以 / 开头时它恒为 0，导致所有 Linux 绝对路径都被否掉
    return value.charAt(0) === "/";
  }

  function scanRows() {
    var metaId = metaIdFromUrl();
    if (metaId == null) {
      removeButtons();
      return;
    }
    afpDebug("meta=" + metaId);
    fetchStreams(metaId)
      .then(function (items) {
        afpDebug("streams=" + items.length + "  " + items.map(function (x) { return x.name; }).join(" | "));
        if (!items.length) return;
        var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
          acceptNode: function (node) {
            var value = node.nodeValue;
            if (!value || value.length < 6 || value.length > 320) return NodeFilter.FILTER_REJECT;
            if (value.indexOf(".") === -1) return NodeFilter.FILTER_REJECT;
            return NodeFilter.FILTER_ACCEPT;
          }
        });
        var node;
        var guard = 0;
        while ((node = walker.nextNode()) && guard++ < 20000) {
          if (!looksLikePath(node.nodeValue)) continue;
          var anchor = node.parentElement;
          if (!anchor || anchor.closest(".afp-win, .afp-picker, .afp-toast")) continue;
          var item = streamByName(items, basename(node.nodeValue));
          afpDebug("path: " + node.nodeValue.trim() + "\n   base=" + basename(node.nodeValue) + " → " + (item ? "命中 " + item.key : "未命中"));
          if (!item) {
            // 只在控制台报一次, 方便对不上时排查 (不打扰页面)
            var path = node.nodeValue.trim();
            if (!warnedPaths[path]) {
              warnedPaths[path] = 1;
              console.warn("[afp] 没有匹配到码流:", path, "接口返回:", items.map(function (x) { return x.name; }));
            }
            continue;
          }
          placeButton(anchor, item);
        }
      })
      .catch(function (error) {
        /* 没有播放源插件、未登录等：静默，不打扰用户（诊断模式下才显示） */
        afpDebug("fetch 失败: " + (error && error.message));
      });
  }

  /**
   * 找一个「横排」的容器：路径文字往上最近的一层 flex row.
   *
   * 真机上路径是 ``<Text truncate>``（overflow:hidden + ellipsis），把按钮塞进去会被裁掉，
   * 所以只能插到这一行里。找不到横排容器时退回文字所在元素的父级.
   */
  function rowOf(element) {
    var node = element && element.parentElement;
    var depth = 0;
    while (node && node !== document.body && depth < 6) {
      try {
        var style = window.getComputedStyle(node);
        if (style.display === "flex" && String(style.flexDirection || "").indexOf("row") === 0) return node;
      } catch (e) {
        /* 隐藏节点取不到样式，继续往上 */
      }
      node = node.parentElement;
      depth++;
    }
    return null;
  }

  function childOf(row, element) {
    var node = element;
    while (node && node.parentElement !== row) node = node.parentElement;
    return node;
  }

  function placeButton(anchor, item) {
    var row = rowOf(anchor);
    var host = row || anchor.parentElement;
    if (!host) return;
    // 一行只放一个按钮；值不同（换了文件）时重建
    var existing = host.querySelector(":scope > .afp-btn");
    if (existing) {
      if (existing.getAttribute("data-afp-name") === (item.name || "")) {
        // 按钮复用了，但进度可能变了（刚关掉播放），文案要跟着更新
        applyButtonLabel(existing, item);
        return;
      }
      existing.parentNode.removeChild(existing);
    }
    var button = makeRowButton(item);
    button.setAttribute("data-afp-name", item.name || "");
    if (row) {
      // 放在这一行的末尾图标之前：既在路径右侧，也不打乱右侧的徽标与图标
      var ref = childOf(row, anchor);
      var after = ref && ref.nextSibling;
      row.insertBefore(button, after);
    } else {
      anchor.parentNode.insertBefore(button, anchor.nextSibling);
    }
  }

  //: key -> 码流对象. 按钮只带 key, 点击由 document 上的委托统一处理 —— SPA 重渲染
  //: 会把按钮节点换掉, 挂在按钮自己的监听会因为 mousedown/click 落在不同节点而丢事件.
  var itemByKey = {};

  function applyButtonLabel(button, item) {
    var resume = readProgress(item.key);
    var label = button.querySelector("span");
    if (label) label.textContent = resume ? "继续 " + fmtClock(resume.t) : "播放";
    button.title = (resume ? "从 " + fmtClock(resume.t) + " 继续" : "播放") + "（Shift+点击用另一种方式打开）";
  }

  function makeRowButton(item) {
    var btn = h("button", "afp-btn");
    btn.type = "button";
    btn.title = "播放（Shift+点击用另一种方式打开）";
    btn.setAttribute("data-afp-key", item.key || "");
    btn.appendChild(icon("M8 5.14v13.72a1 1 0 0 0 1.5.86l11-6.86a1 1 0 0 0 0-1.72l-11-6.86A1 1 0 0 0 8 5.14z", 11));
    btn.appendChild(h("span"));
    applyButtonLabel(btn, item);
    if (item.key) itemByKey[item.key] = item;
    return btn;
  }

  function bindRowButtons() {
    document.addEventListener(
      "click",
      function (event) {
        var target = event.target;
        var btn = target && target.closest ? target.closest(".afp-btn") : null;
        if (!btn) return;
        var item = itemByKey[btn.getAttribute("data-afp-key") || ""];
        if (!item) return;
        event.preventDefault();
        event.stopPropagation();
        if (item.available === false) {
          toast(item.detail || "这条码流当前不可播放", true);
          return;
        }
        play(item, event.shiftKey ? otherMode() : null);
      },
      true
    );
  }

  function removeButtons() {
    var list = document.querySelectorAll(".afp-btn");
    for (var i = 0; i < list.length; i++) list[i].parentNode.removeChild(list[i]);
  }

  /* ------------------------------------------------------------ 内置面板 */

  function hidePanelEnabled() {
    // 默认隐藏：浮窗接手后，页面上那整块播放卡片就是重复的排版
    return STORE.get(CFG.maxHidePanel, true) !== false;
  }

  /**
   * 收起内置播放面板.
   *
   * 定位方式是「src 指向 /api/playback 的 <video>」→ 最近的 Mantine Card。不按标题文字或组件结构找，
   * 因为预告片也用同一个播放器组件、但 src 是站外直链，用 src 前缀能把它排除掉。
   */
  function applyPanelVisibility() {
    var hide = hidePanelEnabled();
    var videos = document.querySelectorAll('video[src*="' + CFG.panelMarker + '"]');
    for (var i = 0; i < videos.length; i++) {
      var card = videos[i].closest('[class*="mantine-Card-root"]');
      if (!card) continue;
      if (hide) card.classList.add("afp-panel-hidden");
      else card.classList.remove("afp-panel-hidden");
    }
  }

  function appendPickerFooter(host) {
    var modes = h("div", "afp-modes");
    [
      { key: "window", text: "独立窗口" },
      { key: "float", text: "浮窗" }
    ].forEach(function (option) {
      var button = h("button", "afp-mode", option.text);
      button.type = "button";
      button.setAttribute("data-on", currentMode() === option.key ? "1" : "0");
      button.addEventListener("click", function (event) {
        event.stopPropagation();
        setMode(option.key);
        var siblings = modes.querySelectorAll(".afp-mode");
        for (var i = 0; i < siblings.length; i++) {
          siblings[i].setAttribute("data-on", siblings[i] === button ? "1" : "0");
        }
        toast(option.key === "window" ? "之后的播放打开独立窗口" : "之后的播放用页面内浮窗");
      });
      modes.appendChild(button);
    });
    host.appendChild(modes);
    host.appendChild(h("div", "afp-picker-tip", "点击「播放」用上面选的方式；按住 Shift 点击则用另一种。"));

    var foot = h("label", "afp-picker-foot");
    var box = document.createElement("input");
    box.type = "checkbox";
    box.checked = hidePanelEnabled();
    box.addEventListener("change", function () {
      STORE.set(CFG.maxHidePanel, box.checked);
      applyPanelVisibility();
      toast(box.checked ? "已隐藏内置播放面板" : "已恢复内置播放面板");
    });
    foot.appendChild(box);
    foot.appendChild(h("span", null, "隐藏 Amane 内置播放面板"));
    host.appendChild(foot);
  }

  /* ------------------------------------------------------------ 悬浮入口 */

  var fab = null;
  var picker = null;

  function buildFab() {
    fab = h("button", "afp-fab");
    fab.type = "button";
    fab.title = "播放器（点开选码流）";
    fab.appendChild(icon("M8 5.14v13.72a1 1 0 0 0 1.5.86l11-6.86a1 1 0 0 0 0-1.72l-11-6.86A1 1 0 0 0 8 5.14z", 16));
    fab.appendChild(h("span", null, "播放器"));
    fab.addEventListener("click", function () {
      if (picker.getAttribute("data-open") === "1") {
        picker.setAttribute("data-open", "0");
        return;
      }
      openPicker();
    });
    document.body.appendChild(fab);

    picker = h("div", "afp-picker");
    document.body.appendChild(picker);
    document.addEventListener("click", function (event) {
      if (picker.getAttribute("data-open") !== "1") return;
      if (picker.contains(event.target) || fab.contains(event.target)) return;
      picker.setAttribute("data-open", "0");
    });
  }

  function openPicker() {
    var metaId = metaIdFromUrl();
    picker.textContent = "";
    if (metaId == null) {
      picker.appendChild(h("div", "afp-picker-item", "请在影片详情页使用"));
      appendPickerFooter(picker);
      picker.setAttribute("data-open", "1");
      return;
    }
    picker.appendChild(h("div", "afp-picker-item", "读取码流…"));
    picker.setAttribute("data-open", "1");
    fetchStreams(metaId, true)
      .then(function (items) {
        picker.textContent = "";
        if (!items.length) {
          picker.appendChild(h("div", "afp-picker-item", "这个条目没有可播放的文件"));
          appendPickerFooter(picker);
          return;
        }
        items.forEach(function (item) {
          var row = h("div", "afp-picker-item");
          row.appendChild(h("div", "afp-picker-name", shortName(item)));
          var bits = [];
          if (item.available === false) bits.push(item.detail || "不可播放");
          else bits.push(item.content_type || "video");
          var tracks = (item.subtitles || []).length;
          if (tracks) bits.push("字幕 " + tracks + " 条");
          var watch = readProgress(item.key);
          if (watch) bits.push("已看 " + Math.round((watch.t / watch.d) * 100) + "%");
          row.appendChild(h("div", "afp-picker-meta", bits.join(" · ")));
          if (item.available === false) {
            row.setAttribute("data-disabled", "1");
          } else {
            row.addEventListener("click", function () {
              picker.setAttribute("data-open", "0");
              play(item);
            });
          }
          picker.appendChild(row);
        });
        appendPickerFooter(picker);
      })
      .catch(function (error) {
        picker.textContent = "";
        picker.appendChild(h("div", "afp-picker-item", "读取失败：" + error.message));
        appendPickerFooter(picker);
      });
  }

  /* ------------------------------------------------------------ 播放窗口 */

  var win = null;
  var video = null;
  var titleNode = null;
  var mini = null;
  var miniLabel = null;
  var current = null;
  var rect = null;
  var maximized = false;
  var savedRect = null;

  function buildWindow() {
    win = h("div", "afp-win");
    win.setAttribute("data-open", "0");
    win.setAttribute("data-max", "0");

    var bar = h("div", "afp-bar");
    titleNode = h("div", "afp-title", "");
    bar.appendChild(titleNode);

    var actPip = h("button", "afp-act");
    actPip.type = "button";
    actPip.title = "画中画";
    actPip.appendChild(icon("M8 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-3", 13));
    actPip.appendChild(icon("M15 3h6v6", 13));
    actPip.addEventListener("click", function (event) {
      event.stopPropagation();
      if (!video) return;
      if (document.pictureInPictureElement) {
        document.exitPictureInPicture().catch(function () {});
      } else if (video.requestPictureInPicture) {
        video.requestPictureInPicture().catch(function () {
          toast("这个浏览器不支持画中画", true);
        });
      }
    });

    var actMin = h("button", "afp-act");
    actMin.type = "button";
    actMin.title = "最小化（继续播放）";
    actMin.appendChild(icon("M5 12h14", 13));
    actMin.addEventListener("click", function (event) {
      event.stopPropagation();
      minimize();
    });

    var actMax = h("button", "afp-act");
    actMax.type = "button";
    actMax.title = "最大化（双击标题栏也可以）";
    actMax.appendChild(icon("M4 9V4h5M20 15v5h-5", 13));
    actMax.addEventListener("click", function (event) {
      event.stopPropagation();
      toggleMax();
    });

    var actClose = h("button", "afp-act");
    actClose.type = "button";
    actClose.title = "关闭（立即停止播放）";
    actClose.setAttribute("data-close", "1");
    actClose.appendChild(icon("M6 6l12 12M18 6L6 18", 13));
    actClose.addEventListener("click", function (event) {
      event.stopPropagation();
      close();
    });

    [actPip, actMin, actMax, actClose].forEach(function (b) {
      bar.appendChild(b);
    });

    var body = h("div", "afp-body");
    video = h("video");
    video.setAttribute("controls", "");
    video.setAttribute("playsinline", "");
    video.setAttribute("preload", "none");
    video.style.background = "#000";
    progressRuntime(video, function (at) {
      toast("从 " + fmtClock(at) + " 继续", false);
    });
    body.appendChild(video);
    body.appendChild(h("div", "afp-resize"));

    win.appendChild(bar);
    win.appendChild(body);
    document.body.appendChild(win);

    video.volume = Math.min(1, Math.max(0, Number(STORE.get(CFG.maxVolume, 1)) || 1));
    video.addEventListener("volumechange", function () {
      STORE.set(CFG.maxVolume, video.volume);
    });
    video.addEventListener("error", function () {
      if (!video.currentSrc) return;
      toast("播放失败：浏览器可能不支持这个容器或编码", true);
    });

    bar.addEventListener("pointerdown", startDrag);
    bar.addEventListener("dblclick", function (event) {
      if (event.target.closest(".afp-act")) return;
      toggleMax();
    });
    win.querySelector(".afp-resize").addEventListener("pointerdown", startResize);

    mini = h("div", "afp-mini");
    mini.setAttribute("data-open", "0");
    miniLabel = h("span", "afp-mini-label", "");
    miniLabel.addEventListener("click", restore);
    var miniClose = h("button", "afp-act");
    miniClose.type = "button";
    miniClose.title = "关闭";
    miniClose.setAttribute("data-close", "1");
    miniClose.appendChild(icon("M6 6l12 12M18 6L6 18", 13));
    miniClose.addEventListener("click", function (event) {
      event.stopPropagation();
      close();
    });
    var miniPlay = h("button", "afp-act");
    miniPlay.type = "button";
    miniPlay.title = "暂停/继续";
    miniPlay.appendChild(icon("M6 5h4v14H6zM14 5h4v14h-4z", 13));
    miniPlay.addEventListener("click", function (event) {
      event.stopPropagation();
      if (video.paused) video.play().catch(function () {});
      else video.pause();
      syncMini();
    });
    mini.appendChild(icon("M8 5.14v13.72a1 1 0 0 0 1.5.86l11-6.86a1 1 0 0 0 0-1.72l-11-6.86A1 1 0 0 0 8 5.14z", 12));
    mini.appendChild(miniLabel);
    mini.appendChild(miniPlay);
    mini.appendChild(miniClose);
    document.body.appendChild(mini);

    video.addEventListener("play", syncMini);
    video.addEventListener("pause", syncMini);
    video.addEventListener("timeupdate", syncMini);

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (win.getAttribute("data-open") !== "1") return;
      if (document.fullscreenElement) return;
      close();
    });
  }

  function syncMini() {
    if (!mini || !video) return;
    var paused = video.paused ? "已暂停" : "播放中";
    miniLabel.textContent = (current ? current.name : "") + " · " + paused;
  }

  function clampRect(value) {
    // 先把尺寸压进视口, 再用尺寸算 x/y 的上限 —— 否则记住的窗口比屏幕还大时会滑出右侧
    var w = Math.max(CFG.minSize.w, Math.min(value.w, window.innerWidth - 16));
    var h = Math.max(CFG.minSize.h, Math.min(value.h, window.innerHeight - 16));
    var maxX = Math.max(0, window.innerWidth - w);
    var maxY = Math.max(0, window.innerHeight - h);
    return {
      x: Math.min(Math.max(0, value.x), maxX),
      y: Math.min(Math.max(0, value.y), maxY),
      w: w,
      h: h
    };
  }

  function applyRect() {
    win.style.left = rect.x + "px";
    win.style.top = rect.y + "px";
    win.style.width = rect.w + "px";
    win.style.height = rect.h + "px";
  }

  function defaultRect() {
    var w = Math.min(CFG.defaultRect.w, window.innerWidth - 40);
    var hh = Math.min(CFG.defaultRect.h, window.innerHeight - 120);
    return {
      x: Math.max(16, Math.round((window.innerWidth - w) / 2)),
      y: Math.max(60, Math.round((window.innerHeight - hh) / 3)),
      w: w,
      h: hh
    };
  }

  var dragState = null;

  function startDrag(event) {
    if (event.target.closest(".afp-act")) return;
    if (event.button !== 0) return;
    if (maximized) return;
    dragState = {
      mode: "move",
      startX: event.clientX,
      startY: event.clientY,
      originX: rect.x,
      originY: rect.y
    };
    document.body.setAttribute("data-afp-dragging", "1");
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", endDrag, { once: true });
    event.preventDefault();
  }

  function startResize(event) {
    if (event.button !== 0) return;
    dragState = {
      mode: "resize",
      startX: event.clientX,
      startY: event.clientY,
      originW: rect.w,
      originH: rect.h
    };
    document.body.setAttribute("data-afp-dragging", "1");
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", endDrag, { once: true });
    event.preventDefault();
    event.stopPropagation();
  }

  function onPointerMove(event) {
    if (!dragState) return;
    var dx = event.clientX - dragState.startX;
    var dy = event.clientY - dragState.startY;
    if (dragState.mode === "move") {
      rect = clampRect({
        x: dragState.originX + dx,
        y: dragState.originY + dy,
        w: rect.w,
        h: rect.h
      });
    } else {
      rect = clampRect({
        x: rect.x,
        y: rect.y,
        w: dragState.originW + dx,
        h: dragState.originH + dy
      });
    }
    applyRect();
  }

  function endDrag() {
    dragState = null;
    document.body.removeAttribute("data-afp-dragging");
    window.removeEventListener("pointermove", onPointerMove);
    if (!maximized && rect) STORE.set(CFG.maxState, rect);
  }

  function toggleMax() {
    if (!maximized) {
      savedRect = rect;
      maximized = true;
      win.setAttribute("data-max", "1");
      win.style.left = "0px";
      win.style.top = "0px";
      win.style.width = "100vw";
      win.style.height = "100vh";
    } else {
      maximized = false;
      win.setAttribute("data-max", "0");
      rect = clampRect(savedRect || defaultRect());
      applyRect();
    }
  }

  function minimize() {
    win.setAttribute("data-open", "0");
    mini.setAttribute("data-open", "1");
    syncMini();
  }

  function restore() {
    mini.setAttribute("data-open", "0");
    win.setAttribute("data-open", "1");
  }

  function close() {
    if (video) {
      try {
        video.dispatchEvent(new Event("afp-save"));
        // 记完这一笔就把 key 摘掉: 残留的 pause/ended 事件晚到时，
        // duration 还是旧值，会把刚写好的进度当成"看到片尾"删掉
        video.removeAttribute("data-afp-key");
      } catch (e) {}
      try {
        video.pause();
      } catch (e) {}
      // 断开连接的关键：移除 src 再 load()，浏览器会立刻中止 Range 请求
      video.removeAttribute("src");
      var tracks = video.querySelectorAll("track");
      for (var i = 0; i < tracks.length; i++) tracks[i].parentNode.removeChild(tracks[i]);
      try {
        video.load();
      } catch (e) {}
    }
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(function () {});
    win.setAttribute("data-open", "0");
    win.setAttribute("data-max", "0");
    mini.setAttribute("data-open", "0");
    maximized = false;
    current = null;
    if (fab) fab.setAttribute("data-active", "0");
    titleNode.textContent = "";
    scheduleScan(); // 让按钮从「播放」变成「继续 12:34」
  }

  /**
   * 按当前「打开方式」播放；被拦截时自动退回浮窗，不让用户点了没反应.
   */
  function play(item, modeOverride) {
    var mode = modeOverride || currentMode();
    if (mode === "window" && openInWindow(item)) return;
    if (mode === "window") toast("浏览器拦了弹窗，已改用浮窗播放", true);
    playFloat(item);
  }

  function playFloat(item) {
    if (!win) buildWindow();
    current = item;
    titleNode.textContent = shortName(item) || "播放";
    titleNode.title = titleNode.textContent;

    var savedIndex = Number(STORE.get(CFG.maxTrack, 0)) || 0;
    var tracks = item.subtitles || [];
    var existing = video.querySelectorAll("track");
    for (var i = 0; i < existing.length; i++) existing[i].parentNode.removeChild(existing[i]);
    tracks.forEach(function (track, index) {
      var node = h("track");
      node.kind = "subtitles";
      node.label = track.label || "字幕 " + (index + 1);
      node.srclang = track.language || "";
      node.src = track.href;
      if (index === Math.min(savedIndex, tracks.length - 1)) node.setAttribute("default", "");
      node.addEventListener("load", function () {
        STORE.set(CFG.maxTrack, index);
      });
      video.appendChild(node);
    });

    video.setAttribute("data-afp-key", item.key || "");
    video.src = item.href;
    win.setAttribute("data-open", "1");
    mini.setAttribute("data-open", "0");
    if (fab) fab.setAttribute("data-active", "1");
    if (!rect || !win.style.left) {
      rect = clampRect(STORE.get(CFG.maxState, null) || defaultRect());
      applyRect();
    } else {
      rect = clampRect(rect);
      applyRect();
    }
    var attempt = video.play();
    if (attempt && attempt.catch) {
      attempt.catch(function () {
        // 浏览器拦自动播放时先静音再试一次：至少画面能起来，用户自己开声音
        video.muted = true;
        var retry = video.play();
        if (retry && retry.catch) {
          retry.catch(function () {
            toast("浏览器拦截了自动播放，点一下画面上的播放键", true);
          });
        }
      });
    }
  }

  /* ------------------------------------------------------------ 路由挂钩 */

  var scanTimer = 0;

  function scheduleScan() {
    clearTimeout(scanTimer);
    scanTimer = setTimeout(function () {
      scanRows();
      applyPanelVisibility();
      var onMeta = metaIdFromUrl() != null;
      if (fab) fab.style.display = onMeta ? "flex" : "none";
    }, 300);
  }

  function hookHistory() {
    ["pushState", "replaceState"].forEach(function (name) {
      var original = history[name];
      history[name] = function () {
        var result = original.apply(this, arguments);
        scheduleScan();
        return result;
      };
    });
    window.addEventListener("popstate", scheduleScan);
  }

  function boot() {
    if (!document.body) {
      setTimeout(boot, 200);
      return;
    }
    injectStyle();
    buildFab();
    bindRowButtons();
    hookHistory();
    var observer = new MutationObserver(function () {
      scheduleScan();
    });
    observer.observe(document.body, { childList: true, subtree: true });
    scheduleScan();
  }

  boot();
})();
