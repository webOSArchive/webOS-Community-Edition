// eslower DOM shims for WebKit 534 (ES5 only). Each one is feature-detected.
(function (w) {
  var d = w.document;
  if (!d) return;
  var EP = w.Element && w.Element.prototype;

  // matchMedia (absent from this WebKit build; apple.com's header, footer and most
  // responsive scripts call it first thing). Evaluated with window.styleMedia when it
  // exists, else with a probe rule. Listeners fire on resize when the answer changes.
  if (!w.matchMedia) (function () {
    var probe, sheet, el, n = 0;
    var test = function (q) {
      if (w.styleMedia && w.styleMedia.matchMedium) return !!w.styleMedia.matchMedium(q || 'all');
      var root = d.documentElement;
      if (!root) return false;
      if (!probe) {
        probe = d.createElement('style'); (d.head || root).appendChild(probe);
        el = d.createElement('div'); el.id = '__eslmm';
        el.style.cssText = 'position:absolute;top:-100px;width:0;height:0;overflow:hidden';
        root.appendChild(el);
      }
      probe.textContent = '@media ' + (q || 'all') + '{#__eslmm{width:' + (++n % 9 + 1) + 'px}}';
      return el.offsetWidth > 0;
    };
    var lists = [];
    w.matchMedia = function (q) {
      q = String(q);
      var fns = [], mql = { media: q, onchange: null, _m: test(q) };
      Object.defineProperty(mql, 'matches', { get: function () { return mql._m = test(q); }, enumerable: true });
      mql.addListener = function (f) { if (f && fns.indexOf(f) < 0) fns.push(f); };
      mql.removeListener = function (f) { var i = fns.indexOf(f); if (i >= 0) fns.splice(i, 1); };
      mql.addEventListener = function (t, f) { if (t === 'change') mql.addListener(f && f.handleEvent ? function (e) { f.handleEvent(e); } : f); };
      mql.removeEventListener = function (t, f) { if (t === 'change') mql.removeListener(f); };
      mql.dispatchEvent = function () { return true; };
      mql._fire = function () {
        var m = test(q);
        if (m === mql._m) return;
        mql._m = m;
        var ev = { matches: m, media: q, type: 'change', target: mql, currentTarget: mql };
        if (typeof mql.onchange === 'function') mql.onchange(ev);
        var c = fns.slice(); for (var i = 0; i < c.length; i++) c[i].call(mql, ev);
      };
      lists.push(mql);
      return mql;
    };
    w.addEventListener('resize', function () { for (var i = 0; i < lists.length; i++) lists[i]._fire(); }, false);
  })();

  // AbortController / AbortSignal (fetch from whatwg-fetch honours signal.aborted and
  // the abort event)
  if (!w.AbortController) (function () {
    function AbortSignal() { this.aborted = false; this.reason = undefined; this.onabort = null; this._l = []; }
    AbortSignal.prototype.addEventListener = function (t, f) { if (t === 'abort' && f) this._l.push(f); };
    AbortSignal.prototype.removeEventListener = function (t, f) { var i = this._l.indexOf(f); if (i >= 0) this._l.splice(i, 1); };
    AbortSignal.prototype.dispatchEvent = function (e) {
      if (typeof this.onabort === 'function') this.onabort(e);
      var l = this._l.slice();
      for (var i = 0; i < l.length; i++) { if (l[i].handleEvent) l[i].handleEvent(e); else l[i].call(this, e); }
      return true;
    };
    AbortSignal.prototype.throwIfAborted = function () { if (this.aborted) throw this.reason; };
    var abortErr = function () { var e = new Error('signal is aborted without reason'); e.name = 'AbortError'; return e; };
    var fire = function (s, why) {
      if (s.aborted) return;
      s.aborted = true; s.reason = why === undefined ? abortErr() : why;
      s.dispatchEvent({ type: 'abort', target: s, currentTarget: s });
    };
    AbortSignal.abort = function (why) { var s = new AbortSignal(); fire(s, why); return s; };
    AbortSignal.timeout = function (ms) {
      var s = new AbortSignal();
      setTimeout(function () { var e = new Error('signal timed out'); e.name = 'TimeoutError'; fire(s, e); }, ms);
      return s;
    };
    AbortSignal.any = function (list) {
      var s = new AbortSignal();
      for (var i = 0; i < list.length; i++) {
        if (list[i].aborted) { fire(s, list[i].reason); break; }
        (function (o) { o.addEventListener('abort', function () { fire(s, o.reason); }); })(list[i]);
      }
      return s;
    };
    function AbortController() { this.signal = new AbortSignal(); }
    AbortController.prototype.abort = function (why) { fire(this.signal, why); };
    w.AbortController = AbortController;
    w.AbortSignal = AbortSignal;
  })();

  // Event / CustomEvent constructors
  function mkEvent(kind) {
    return function (type, init) {
      init = init || {};
      var e = d.createEvent(kind === 'CustomEvent' ? 'CustomEvent' : 'Event');
      if (kind === 'CustomEvent')
        e.initCustomEvent(type, !!init.bubbles, !!init.cancelable, init.detail === undefined ? null : init.detail);
      else
        e.initEvent(type, !!init.bubbles, !!init.cancelable);
      return e;
    };
  }
  try { new w.CustomEvent('x'); } catch (e) {
    var CE = mkEvent('CustomEvent');
    if (w.Event) CE.prototype = w.Event.prototype;
    w.CustomEvent = CE;
  }
  try { new w.Event('x'); } catch (e) {
    var Orig = w.Event, EV = mkEvent('Event');
    if (Orig) {
      EV.prototype = Orig.prototype;
      for (var k in Orig) try { EV[k] = Orig[k]; } catch (e2) {}
    }
    w.Event = EV;
  }

  if (EP) {
    if (!EP.matches)
      EP.matches = EP.webkitMatchesSelector || function (s) {
        var m = (this.ownerDocument || d).querySelectorAll(s), i = m.length;
        while (--i >= 0 && m[i] !== this) {}
        return i > -1;
      };
    if (!EP.closest)
      EP.closest = function (s) {
        var el = this;
        while (el && el.nodeType === 1) { if (el.matches(s)) return el; el = el.parentNode; }
        return null;
      };
    if (!EP.toggleAttribute)
      EP.toggleAttribute = function (n, force) {
        var has = this.hasAttribute(n);
        if (force === undefined) force = !has;
        if (force) { if (!has) this.setAttribute(n, ''); } else if (has) this.removeAttribute(n);
        return force;
      };
  }

  // ChildNode / ParentNode convenience methods
  function toNode(args) {
    if (args.length === 1) return typeof args[0] === 'string' ? d.createTextNode(args[0]) : args[0];
    var f = d.createDocumentFragment();
    for (var i = 0; i < args.length; i++)
      f.appendChild(typeof args[i] === 'string' ? d.createTextNode(args[i]) : args[i]);
    return f;
  }
  var protos = [w.Element, w.CharacterData, w.DocumentType, w.DocumentFragment, w.Document];
  for (var p = 0; p < protos.length; p++) {
    var P = protos[p] && protos[p].prototype;
    if (!P) continue;
    if (protos[p] !== w.DocumentFragment && protos[p] !== w.Document) {
      if (!P.remove) P.remove = function () { if (this.parentNode) this.parentNode.removeChild(this); };
      if (!P.before) P.before = function () { if (this.parentNode) this.parentNode.insertBefore(toNode(arguments), this); };
      if (!P.after) P.after = function () { if (this.parentNode) this.parentNode.insertBefore(toNode(arguments), this.nextSibling); };
      if (!P.replaceWith) P.replaceWith = function () { if (this.parentNode) this.parentNode.replaceChild(toNode(arguments), this); };
    }
    if (protos[p] !== w.CharacterData && protos[p] !== w.DocumentType) {
      if (!P.append) P.append = function () { this.appendChild(toNode(arguments)); };
      if (!P.prepend) P.prepend = function () { this.insertBefore(toNode(arguments), this.firstChild); };
      if (!P.replaceChildren) P.replaceChildren = function () {
        while (this.lastChild) this.removeChild(this.lastChild);
        if (arguments.length) this.appendChild(toNode(arguments));
      };
    }
  }

  // requestAnimationFrame
  if (!w.requestAnimationFrame) {
    w.requestAnimationFrame = w.webkitRequestAnimationFrame && w.webkitRequestAnimationFrame.bind ?
      w.webkitRequestAnimationFrame.bind(w) : (function () {
        var last = 0;
        return function (cb) {
          var now = +new Date(), next = Math.max(last + 16, now);
          return setTimeout(function () { cb(last = next); }, next - now);
        };
      })();
    w.cancelAnimationFrame = w.webkitCancelAnimationFrame || w.webkitCancelRequestAnimationFrame ||
      function (id) { clearTimeout(id); };
  }

  // This WebKit is built without SVG and MathML. Frameworks test elements with
  // instanceof against these, which throws when the name is undefined; an
  // unrelated constructor makes the test false, which is the truth.
  var stubs = ['SVGElement', 'SVGSVGElement', 'MathMLElement', 'ShadowRoot'];
  for (var si = 0; si < stubs.length; si++)
    if (!w[stubs[si]]) w[stubs[si]] = function () { throw new TypeError('Illegal constructor'); };

  // performance: pages read performance.timing and performance.now(); an object
  // with only one of them is worse than none, so fill both in.
  var t0 = +new Date();
  if (!w.performance) w.performance = {};
  var perf = w.performance;
  if (!perf.now) perf.now = function () { return +new Date() - t0; };
  if (!perf.timing) {
    var tm = {}, names = ['navigationStart', 'fetchStart', 'domainLookupStart', 'domainLookupEnd',
      'connectStart', 'connectEnd', 'requestStart', 'responseStart', 'responseEnd', 'domLoading',
      'domInteractive', 'domContentLoadedEventStart', 'domContentLoadedEventEnd', 'domComplete',
      'loadEventStart', 'loadEventEnd'];
    for (var ni = 0; ni < names.length; ni++) tm[names[ni]] = t0;
    perf.timing = tm;
  }
  if (!perf.getEntriesByType) perf.getEntriesByType = function (type) {
    if (type !== 'navigation') return [];
    var t = perf.timing, e = { name: String(w.location), entryType: 'navigation', startTime: 0, type: 'navigate', duration: 0 };
    for (var k in t) if (typeof t[k] === 'number') e[k] = t[k] - t.navigationStart;
    return [e];
  };
  if (!perf.getEntriesByName) perf.getEntriesByName = function () { return []; };
  if (!perf.getEntries) perf.getEntries = function () { return []; };
  if (!perf.mark) perf.mark = function () {};
  if (!perf.measure) perf.measure = function () {};
  if (!perf.clearMarks) perf.clearMarks = function () {};
  if (!perf.clearMeasures) perf.clearMeasures = function () {};

  // Window / Document as constructor names (WebKit 534 calls them DOMWindow …)
  if (!w.Window && w.constructor) w.Window = w.constructor;

  // load / error events on <link rel=stylesheet>. WebKit 534 never fires them (they
  // came in WebKit 535), and loaders that are told the browser has them wait forever:
  // Facebook's CSSLoader, with loadEventSupported true for the KaiOS user agent,
  // never displayed its two-step verification page. Poll link.sheet, which appears
  // when the sheet has loaded, and fire the event once; a native event, if one ever
  // comes, marks the link done first.
  if (d.addEventListener && EP) (function () {
    var pending = [], timer = 0, KEY = '__eslLinkDone';
    var isSheet = function (n) { return n && n.nodeType === 1 && n.nodeName === 'LINK' && /(^|\s)stylesheet(\s|$)/i.test(n.rel || '') && n.href; };
    var fire = function (el, type) {
      el[KEY] = 1;
      try { var ev = d.createEvent('Event'); ev.initEvent(type, false, false); el.dispatchEvent(ev); } catch (e) {}
      var h = el['on' + type];
      if (typeof h === 'function' && !('on' + type in HTMLElement.prototype || 'on' + type in d.createElement('link'))) try { h.call(el); } catch (e) { setTimeout(function () { throw e; }, 0); }
    };
    var tick = function () {
      var keep = [], now = +new Date();
      for (var i = 0; i < pending.length; i++) {
        var p = pending[i], el = p.el;
        if (el[KEY]) continue;
        if (el.sheet) fire(el, 'load');
        else if (now - p.t > 20000) fire(el, 'error');
        else keep.push(p);
      }
      pending = keep;
      timer = pending.length ? setTimeout(tick, 50) : 0;
    };
    var watch = function (el) {
      if (!isSheet(el) || el[KEY] || el.__eslLinkWatch) return;
      el.__eslLinkWatch = 1;
      pending.push({ el: el, t: +new Date() });
      if (!timer) timer = setTimeout(tick, 50);
    };
    var watchTree = function (n) {
      if (!n || n.nodeType !== 1) return;
      if (n.nodeName === 'LINK') watch(n);
      else if (n.getElementsByTagName) { var l = n.getElementsByTagName('link'); for (var i = 0; i < l.length; i++) watch(l[i]); }
    };
    d.addEventListener('load', function (e) { var t = e.target; if (t && t.nodeName === 'LINK') t[KEY] = 1; }, true);
    d.addEventListener('error', function (e) { var t = e.target; if (t && t.nodeName === 'LINK') t[KEY] = 1; }, true);
    var NP = w.Node && Node.prototype;
    if (NP) {
      var wrap = function (name, idx) {
        var orig = NP[name];
        if (typeof orig !== 'function') return;
        NP[name] = function () { var r = orig.apply(this, arguments); try { watchTree(arguments[idx]); } catch (e) {} return r; };
      };
      wrap('appendChild', 0); wrap('insertBefore', 0); wrap('replaceChild', 0);
    }
    // Links the parser put in the page.
    var scan = function () { var l = d.getElementsByTagName('link'); for (var i = 0; i < l.length; i++) watch(l[i]); };
    scan();
    d.addEventListener('DOMContentLoaded', scan, false);
  })();

  // history.pushState / replaceState: the TouchPad browser has neither. Single-page
  // apps call them unguarded (Facebook's two-step verification renderer died on
  // replaceState, and React swallowed the error). Keep the state object for
  // history.state; apply a URL change only when it differs in the hash (a path
  // change would need a reload), and leave the address as it is otherwise.
  var H = w.history;
  if (H && typeof H.replaceState !== 'function') (function () {
    var cur = null;
    var go = function (url) {
      if (url == null) return;
      try {
        var a = d.createElement('a'); a.href = String(url);
        var here = location.href.replace(/#.*$/, ''), there = a.href.replace(/#.*$/, '');
        if (there === here && a.hash !== location.hash) location.hash = a.hash;
      } catch (e) {}
    };
    var def = function (name, fn) { try { Object.defineProperty(H, name, { configurable: true, writable: true, value: fn }); } catch (e) { H[name] = fn; } };
    def('replaceState', function replaceState(state, title, url) { cur = state === undefined ? null : state; go(url); });
    def('pushState', function pushState(state, title, url) { cur = state === undefined ? null : state; go(url); });
    if (!('state' in H)) try { Object.defineProperty(H, 'state', { configurable: true, get: function () { return cur; } }); } catch (e) {}
  })();

  // location.origin (WebKit 534 lacks it; Facebook's reCAPTCHA calls
  // location.origin.toString()).
  if (w.location && w.location.origin === undefined) {
    var originGet = function () { var l = this && this.protocol ? this : location; return l.protocol + '//' + l.host; };
    try { Object.defineProperty(w.location, 'origin', { configurable: true, get: originGet }); } catch (e) {}
    if (w.location.origin === undefined && w.Location && Location.prototype) try { Object.defineProperty(Location.prototype, 'origin', { configurable: true, get: originGet }); } catch (e) {}
  }

  // reportError: React 19 sends uncaught render errors here when it exists; rethrow
  // asynchronously so they reach window.onerror (and the shim's debug log).
  if (typeof w.reportError !== 'function') w.reportError = function reportError(e) { setTimeout(function () { throw e; }, 0); };

  // navigator.sendBeacon (analytics on Facebook and others call it unguarded): an
  // async POST, fire and forget.
  if (w.navigator && !w.navigator.sendBeacon && w.XMLHttpRequest) {
    try {
      Object.defineProperty(w.navigator, 'sendBeacon', { configurable: true, writable: true, value: function sendBeacon(url, data) {
        try { var x = new XMLHttpRequest(); x.open('POST', String(url), true); x.withCredentials = true; x.send(data == null ? null : data); return true; } catch (e) { return false; }
      } });
    } catch (e) {}
  }

  // dataset
  // DOMStringMap must be a function: pages test `el.dataset instanceof DOMStringMap`
  // (Facebook's loader does), and V8 throws when instanceof's right side is not one.
  if (typeof w.DOMStringMap !== 'function') {
    var nativeDs = d.createElement('i').dataset, DSM = function DOMStringMap() { throw new TypeError('Illegal constructor'); };
    if (nativeDs && Object.getPrototypeOf(nativeDs) !== Object.prototype) DSM.prototype = Object.getPrototypeOf(nativeDs);
    try { Object.defineProperty(w, 'DOMStringMap', { configurable: true, writable: true, value: DSM }); } catch (e) { w.DOMStringMap = DSM; }
  }
  if (EP && !('dataset' in d.createElement('i'))) {
    Object.defineProperty(EP, 'dataset', { configurable: true, get: function () {
      var el = this, ds = Object.create(w.DOMStringMap.prototype), a = el.attributes;
      var camel = function (n) { return n.slice(5).replace(/-([a-z])/g, function (m, c) { return c.toUpperCase(); }); };
      for (var i = 0; i < a.length; i++) if (/^data-/.test(a[i].name)) (function (attr) {
        Object.defineProperty(ds, camel(attr), { enumerable: true, configurable: true,
          get: function () { return el.getAttribute(attr); },
          set: function (v) { el.setAttribute(attr, String(v)); } });
      })(a[i].name);
      return ds;
    } });
  }

  // classList (WebKit 534.6 predates it)
  if (EP && !('classList' in d.createElement('i'))) {
    var TokenList = function (el) { this._el = el; };
    var tokens = function (el) { var c = (el.getAttribute('class') || '').replace(/^\s+|\s+$/g, ''); return c ? c.split(/\s+/) : []; };
    var setTokens = function (el, t) { el.setAttribute('class', t.join(' ')); };
    TokenList.prototype = {
      contains: function (c) { return tokens(this._el).indexOf(String(c)) >= 0; },
      add: function () { var t = tokens(this._el); for (var i = 0; i < arguments.length; i++) if (t.indexOf(String(arguments[i])) < 0) t.push(String(arguments[i])); setTokens(this._el, t); },
      remove: function () { var t = tokens(this._el), r = []; for (var i = 0; i < arguments.length; i++) r.push(String(arguments[i])); var o = []; for (var j = 0; j < t.length; j++) if (r.indexOf(t[j]) < 0) o.push(t[j]); setTokens(this._el, o); },
      toggle: function (c, force) { var has = this.contains(c); if (force === undefined) force = !has; if (force) this.add(c); else this.remove(c); return force; },
      replace: function (a, b) { if (!this.contains(a)) return false; var t = tokens(this._el); t[t.indexOf(String(a))] = String(b); setTokens(this._el, t); return true; },
      item: function (i) { return tokens(this._el)[i] || null; },
      toString: function () { return this._el.getAttribute('class') || ''; },
      forEach: function (f, th) { var t = tokens(this._el); for (var i = 0; i < t.length; i++) f.call(th, t[i], i, this); }
    };
    Object.defineProperty(TokenList.prototype, 'length', { get: function () { return tokens(this._el).length; } });
    Object.defineProperty(TokenList.prototype, 'value', { get: function () { return this.toString(); } });
    Object.defineProperty(EP, 'classList', { configurable: true, get: function () { return new TokenList(this); } });
  }

  // MutationObserver over DOM mutation events (childList, characterData) plus
  // wrapped setAttribute/removeAttribute (WebKit never had DOMAttrModified, so
  // attribute changes made by the HTML parser are not seen). Records are delivered
  // asynchronously, batched, like the real thing.
  if (!w.MutationObserver && !w.WebKitMutationObserver) {
    var observers = [];
    var deliver = function (mo) {
      mo._t = 0;
      var r = mo._q; mo._q = [];
      if (r.length) try { mo._cb.call(mo, r, mo); } catch (e) { setTimeout(function () { throw e; }, 0); }
    };
    var queue = function (rec, node) {
      for (var i = 0; i < observers.length; i++) {
        var mo = observers[i];
        for (var j = 0; j < mo._targets.length; j++) {
          var tg = mo._targets[j], o = tg.opts, n = node, hit = false;
          while (n) { if (n === tg.node) { hit = n === node || o.subtree; break; } n = n.parentNode; }
          if (!hit) continue;
          if (rec.type === 'childList' && !o.childList) continue;
          if (rec.type === 'characterData' && !o.characterData) continue;
          if (rec.type === 'attributes' && (!o.attributes || (o.attributeFilter && o.attributeFilter.indexOf(rec.attributeName) < 0))) continue;
          mo._q.push(rec);
          if (!mo._t) mo._t = setTimeout((function (m) { return function () { deliver(m); }; })(mo), 0);
          break;
        }
      }
    };
    var rec = function (type, target, extra) {
      var r = { type: type, target: target, addedNodes: [], removedNodes: [], previousSibling: null,
                nextSibling: null, attributeName: null, attributeNamespace: null, oldValue: null };
      for (var k in extra) r[k] = extra[k];
      return r;
    };
    d.addEventListener('DOMNodeInserted', function (e) {
      var n = e.target, p = n.parentNode; if (!p || !observers.length) return;
      queue(rec('childList', p, { addedNodes: [n], previousSibling: n.previousSibling, nextSibling: n.nextSibling }), p);
    }, true);
    d.addEventListener('DOMNodeRemoved', function (e) {
      var n = e.target, p = n.parentNode; if (!p || !observers.length) return;
      queue(rec('childList', p, { removedNodes: [n], previousSibling: n.previousSibling, nextSibling: n.nextSibling }), p);
    }, true);
    d.addEventListener('DOMCharacterDataModified', function (e) {
      if (observers.length) queue(rec('characterData', e.target, { oldValue: e.prevValue }), e.target);
    }, true);
    if (EP) {
      var sa = EP.setAttribute, ra = EP.removeAttribute;
      EP.setAttribute = function (n, v) {
        var old = observers.length ? this.getAttribute(n) : null;
        sa.call(this, n, v);
        if (observers.length) queue(rec('attributes', this, { attributeName: String(n).toLowerCase(), oldValue: old }), this);
      };
      EP.removeAttribute = function (n) {
        var old = observers.length ? this.getAttribute(n) : null;
        ra.call(this, n);
        if (observers.length && old !== null) queue(rec('attributes', this, { attributeName: String(n).toLowerCase(), oldValue: old }), this);
      };
    }
    var MO = function MutationObserver(cb) { this._cb = cb; this._targets = []; this._q = []; this._t = 0; };
    MO.prototype.observe = function (node, opts) {
      opts = opts || {};
      if (opts.attributeFilter || opts.attributeOldValue) opts.attributes = true;
      if (opts.characterDataOldValue) opts.characterData = true;
      for (var i = 0; i < this._targets.length; i++) if (this._targets[i].node === node) { this._targets[i].opts = opts; return; }
      this._targets.push({ node: node, opts: opts });
      if (observers.indexOf(this) < 0) observers.push(this);
    };
    MO.prototype.disconnect = function () {
      this._targets = []; this._q = [];
      var i = observers.indexOf(this); if (i >= 0) observers.splice(i, 1);
    };
    MO.prototype.takeRecords = function () { var r = this._q; this._q = []; return r; };
    w.MutationObserver = MO;
  } else if (!w.MutationObserver) w.MutationObserver = w.WebKitMutationObserver;

  // crypto.randomUUID, only on top of a real CSPRNG
  if (w.crypto && w.crypto.getRandomValues && !w.crypto.randomUUID)
    w.crypto.randomUUID = function () {
      var b = new Uint8Array(16); w.crypto.getRandomValues(b);
      b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
      var h = []; for (var i = 0; i < 16; i++) h.push((b[i] + 256).toString(16).slice(1));
      return h.slice(0, 4).join('') + '-' + h.slice(4, 6).join('') + '-' + h.slice(6, 8).join('') + '-' + h.slice(8, 10).join('') + '-' + h.slice(10).join('');
    };

  // Inline SVG. This WebKit's HTML parser leaves <svg> in the HTML namespace, and the
  // build draws no SVG at all (not inline, not as an image), so every icon on GitHub
  // and most current sites was missing. If a test SVG doesn't render, each visible
  // <svg> is drawn onto a <canvas> put in its place (the <svg> stays, hidden, for
  // scripts): paths (all commands, arcs too), circle, ellipse, rect, line, polyline,
  // polygon and <g>, with fill/stroke/opacity, currentColor and the viewBox.
  (function () {
    var canvasOk = !!(d.createElement('canvas').getContext);
    if (!canvasOk) return;
    var native = null;
    var check = function () {
      if (native !== null || !d.body) return native;
      var t = d.createElement('div');
      t.style.cssText = 'position:absolute;left:-100px;top:0;width:20px;height:20px';
      t.innerHTML = '<svg width="10" height="10"><rect width="10" height="10"/></svg>';
      d.body.appendChild(t);
      var sv = t.firstChild;
      native = !!(sv && sv.namespaceURI === 'http://www.w3.org/2000/svg' && sv.getBoundingClientRect().width === 10);
      d.body.removeChild(t);
      return native;
    };
    var num = function (v, dflt) { var n = parseFloat(v); return isNaN(n) ? dflt : n; };
    var attr = function (el, n) { var v = el.getAttribute(n); if (v != null) return v; var st = el.style && el.style.getPropertyValue && el.style.getPropertyValue(n); return st || null; };
    var arcTo = function (c, x1, y1, rx, ry, phi, large, sweep, x2, y2) {
      if (!rx || !ry) { c.lineTo(x2, y2); return; }
      rx = Math.abs(rx); ry = Math.abs(ry);
      var cp = Math.cos(phi), sp = Math.sin(phi);
      var dx = (x1 - x2) / 2, dy = (y1 - y2) / 2;
      var xp = cp * dx + sp * dy, yp = -sp * dx + cp * dy;
      var lam = xp * xp / (rx * rx) + yp * yp / (ry * ry);
      if (lam > 1) { var sq = Math.sqrt(lam); rx *= sq; ry *= sq; }
      var num2 = rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp;
      var den = rx * rx * yp * yp + ry * ry * xp * xp;
      var k = Math.sqrt(Math.max(0, num2 / den)) * (large === sweep ? -1 : 1);
      var cxp = k * rx * yp / ry, cyp = -k * ry * xp / rx;
      var cx = cp * cxp - sp * cyp + (x1 + x2) / 2, cy = sp * cxp + cp * cyp + (y1 + y2) / 2;
      var ang = function (ux, uy, vx, vy) { var a = Math.atan2(ux * vy - uy * vx, ux * vx + uy * vy); return a; };
      var t1 = ang(1, 0, (xp - cxp) / rx, (yp - cyp) / ry);
      var dt = ang((xp - cxp) / rx, (yp - cyp) / ry, (-xp - cxp) / rx, (-yp - cyp) / ry);
      if (!sweep && dt > 0) dt -= 2 * Math.PI; else if (sweep && dt < 0) dt += 2 * Math.PI;
      ell(c, cx, cy, rx, ry, phi, t1, dt);
    };
    // an elliptical arc as cubic Beziers of at most 90 degrees each (this WebKit's
    // canvas arc() draws some anticlockwise arcs the long way round)
    var ell = function (c, cx, cy, rx, ry, phi, t1, dt) {
      var n = Math.ceil(Math.abs(dt) / (Math.PI / 2) - 1e-9) || 1, h = dt / n, k = 4 / 3 * Math.tan(h / 4);
      var cp = Math.cos(phi), sp = Math.sin(phi);
      var pt = function (ex, ey) { return [cx + rx * ex * cp - ry * ey * sp, cy + rx * ex * sp + ry * ey * cp]; };
      for (var i = 0; i < n; i++) {
        var a = t1 + i * h, b = a + h, ca = Math.cos(a), sa = Math.sin(a), cb = Math.cos(b), sb = Math.sin(b);
        var p1 = pt(ca - k * sa, sa + k * ca), p2 = pt(cb + k * sb, sb - k * cb), p3 = pt(cb, sb);
        c.bezierCurveTo(p1[0], p1[1], p2[0], p2[1], p3[0], p3[1]);
      }
    };
    var path = function (c, dstr) {
      var tok = String(dstr).match(/[a-zA-Z]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?/g) || [];
      var i = 0, cmd = '', x = 0, y = 0, sx = 0, sy = 0, cx2 = 0, cy2 = 0, qx = 0, qy = 0, prev = '';
      var n = function () { return parseFloat(tok[i++]); };
      var flag = function () {   // arc flags may be written without separators: "a1 1 0 011 1"
        var t = tok[i];
        if (t.length > 1 && (t.charAt(0) === '0' || t.charAt(0) === '1') && t.charAt(1) !== '.') { tok[i] = t.slice(1); return +t.charAt(0); }
        i++; return +t;
      };
      while (i < tok.length) {
        if (/[a-zA-Z]/.test(tok[i])) cmd = tok[i++];
        else if (!cmd) { i++; continue; }
        var rel = cmd === cmd.toLowerCase() && cmd !== 'z' ? 1 : 0, C = cmd.toUpperCase();
        var ox = rel ? x : 0, oy = rel ? y : 0;
        if (C === 'M') { x = ox + n(); y = oy + n(); c.moveTo(x, y); sx = x; sy = y; cmd = rel ? 'l' : 'L'; }
        else if (C === 'L') { x = ox + n(); y = oy + n(); c.lineTo(x, y); }
        else if (C === 'H') { x = ox + n(); c.lineTo(x, y); }
        else if (C === 'V') { y = oy + n(); c.lineTo(x, y); }
        else if (C === 'C') { var a1 = ox + n(), b1 = oy + n(); cx2 = ox + n(); cy2 = oy + n(); x = ox + n(); y = oy + n(); c.bezierCurveTo(a1, b1, cx2, cy2, x, y); }
        else if (C === 'S') { var r1 = /[CS]/.test(prev) ? 2 * x - cx2 : x, r2 = /[CS]/.test(prev) ? 2 * y - cy2 : y; cx2 = ox + n(); cy2 = oy + n(); x = ox + n(); y = oy + n(); c.bezierCurveTo(r1, r2, cx2, cy2, x, y); }
        else if (C === 'Q') { qx = ox + n(); qy = oy + n(); x = ox + n(); y = oy + n(); c.quadraticCurveTo(qx, qy, x, y); }
        else if (C === 'T') { qx = /[QT]/.test(prev) ? 2 * x - qx : x; qy = /[QT]/.test(prev) ? 2 * y - qy : y; x = ox + n(); y = oy + n(); c.quadraticCurveTo(qx, qy, x, y); }
        else if (C === 'A') { var rx = n(), ry = n(), ph = n() * Math.PI / 180, lg = flag(), sw = flag(), ex = ox + n(), ey = oy + n(); arcTo(c, x, y, rx, ry, ph, lg, sw, ex, ey); x = ex; y = ey; }
        else if (C === 'Z') { c.closePath(); x = sx; y = sy; }
        else { i++; }
        prev = C;
        if (isNaN(x) || isNaN(y)) return;
      }
    };
    var paint = function (c, el, inh, color) {
      var tag = (el.tagName || '').toLowerCase();
      if (!tag || tag === 'title' || tag === 'desc' || tag === 'defs' || tag === 'clippath' || tag === 'mask') return;
      if (el.getAttribute('display') === 'none' || el.getAttribute('visibility') === 'hidden') return;
      // CSS fill/stroke (read in the measure phase) beat attributes, as in SVG
      var cf = el.__eslPaint;
      var st = {
        fill: (cf && cf[0]) || attr(el, 'fill') || inh.fill, stroke: (cf && cf[1]) || attr(el, 'stroke') || inh.stroke,
        sw: num(attr(el, 'stroke-width'), inh.sw), op: inh.op * num(attr(el, 'opacity'), 1),
        fo: num(attr(el, 'fill-opacity'), inh.fo), so: num(attr(el, 'stroke-opacity'), inh.so),
        lc: attr(el, 'stroke-linecap') || inh.lc, lj: attr(el, 'stroke-linejoin') || inh.lj
      };
      var tf = el.getAttribute('transform'), saved = false;
      if (tf) {
        c.save(); saved = true;
        var m, re = /(translate|scale|rotate|matrix)\s*\(([^)]*)\)/g;
        while ((m = re.exec(tf))) {
          var v = m[2].split(/[\s,]+/).filter(function (q) { return q !== ''; }).map(parseFloat);
          if (m[1] === 'translate') c.translate(v[0] || 0, v[1] || 0);
          else if (m[1] === 'scale') c.scale(v[0], v.length > 1 ? v[1] : v[0]);
          else if (m[1] === 'rotate') { if (v.length > 2) c.translate(v[1], v[2]); c.rotate(v[0] * Math.PI / 180); if (v.length > 2) c.translate(-v[1], -v[2]); }
          else if (m[1] === 'matrix' && v.length === 6) c.transform(v[0], v[1], v[2], v[3], v[4], v[5]);
        }
      }
      if (tag === 'g' || tag === 'svg' || tag === 'a') {
        for (var k = el.firstChild; k; k = k.nextSibling) if (k.nodeType === 1) paint(c, k, st, color);
      } else {
        c.beginPath();
        var g = function (n) { return num(el.getAttribute(n), 0); };
        if (tag === 'path') path(c, el.getAttribute('d') || '');
        else if (tag === 'circle') { c.moveTo(g('cx') + g('r'), g('cy')); ell(c, g('cx'), g('cy'), g('r'), g('r'), 0, 0, 2 * Math.PI); c.closePath(); }
        else if (tag === 'ellipse') { c.moveTo(g('cx') + g('rx'), g('cy')); ell(c, g('cx'), g('cy'), g('rx'), g('ry'), 0, 0, 2 * Math.PI); c.closePath(); }
        else if (tag === 'rect') {
          var rx = g('rx') || g('ry'), ry = g('ry') || rx, X = g('x'), Y = g('y'), W = g('width'), H = g('height');
          if (rx) { c.moveTo(X + rx, Y); c.lineTo(X + W - rx, Y); c.quadraticCurveTo(X + W, Y, X + W, Y + ry); c.lineTo(X + W, Y + H - ry); c.quadraticCurveTo(X + W, Y + H, X + W - rx, Y + H); c.lineTo(X + rx, Y + H); c.quadraticCurveTo(X, Y + H, X, Y + H - ry); c.lineTo(X, Y + ry); c.quadraticCurveTo(X, Y, X + rx, Y); c.closePath(); }
          else c.rect(X, Y, W, H);
        }
        else if (tag === 'line') { c.moveTo(g('x1'), g('y1')); c.lineTo(g('x2'), g('y2')); }
        else if (tag === 'polyline' || tag === 'polygon') {
          var pts = (el.getAttribute('points') || '').split(/[\s,]+/).filter(function (q) { return q !== ''; }).map(parseFloat);
          for (var p = 0; p + 1 < pts.length; p += 2) { if (p) c.lineTo(pts[p], pts[p + 1]); else c.moveTo(pts[p], pts[p + 1]); }
          if (tag === 'polygon') c.closePath();
        }
        else { for (var u = el.firstChild; u; u = u.nextSibling) if (u.nodeType === 1) paint(c, u, inh, color); if (saved) c.restore(); return; }
        var col = function (v) { return v === 'currentColor' ? color : v; };
        if (st.fill !== 'none' && tag !== 'line' && tag !== 'polyline') { c.globalAlpha = st.op * st.fo; c.fillStyle = col(st.fill); c.fill(); }
        if (st.stroke && st.stroke !== 'none') {
          c.globalAlpha = st.op * st.so; c.strokeStyle = col(st.stroke); c.lineWidth = st.sw;
          c.lineCap = st.lc || 'butt'; c.lineJoin = st.lj || 'miter'; c.stroke();
        }
        // the HTML parser doesn't self-close <path/>: later shapes nest inside it
        for (var q = el.firstChild; q; q = q.nextSibling) if (q.nodeType === 1) paint(c, q, inh, color);
      }
      if (saved) c.restore();
    };
    // two phases, like the layout passes below: every read first (one layout), then
    // every write; a read after each inserted canvas relaid GitHub out per icon
    var SVG_COPY = ['margin-top', 'margin-right', 'margin-bottom', 'margin-left', 'float', 'position', 'top', 'left', 'right', 'bottom', '-webkit-box-ordinal-group'];
    var measure = function (sv) {
      if (!sv.offsetParent && sv.parentNode !== d.body) return null;   // in a hidden subtree
      var cs = w.getComputedStyle(sv, null);
      if (!cs || cs.getPropertyValue('display') === 'none') return null;
      var vb = (sv.getAttribute('viewBox') || '').split(/[\s,]+/).map(parseFloat);
      var W = num(sv.getAttribute('width'), 0), H = num(sv.getAttribute('height'), 0);
      var cw = parseFloat(cs.getPropertyValue('width')), ch = parseFloat(cs.getPropertyValue('height'));
      if (cw > 0) W = cw; if (ch > 0) H = ch;
      if (vb.length === 4 && !isNaN(vb[2])) { if (!W && H) W = H * vb[2] / vb[3]; if (!H && W) H = W * vb[3] / vb[2]; if (!W) { W = vb[2]; H = vb[3]; } }
      if (!W || !H) return null;
      var va = cs.getPropertyValue('vertical-align');
      // rules that select the svg by tag (`.btn svg{margin-right:4px}`) miss the canvas:
      // carry over what they set
      // computed fill/stroke of every shape: pages colour icons from CSS
      // (`.icon{fill:#fff}`, `fill:currentColor`). Black is also the default, so only
      // other values count as set by CSS.
      var shapes = sv.getElementsByTagName('*');
      for (var si = 0; si < shapes.length && si < 400; si++) {
        var sh = shapes[si], sc = w.getComputedStyle(sh, null);
        if (!sc) continue;
        var f = sc.getPropertyValue('fill'), k = sc.getPropertyValue('stroke');
        var norm = function (v) {
          if (!v || /^url/.test(v)) return '';
          if (/^currentcolor$/i.test(v)) return 'currentColor';
          if (v === '#000000' || v === 'black' || v === 'rgb(0, 0, 0)') return '';
          return v;
        };
        sh.__eslPaint = [norm(f), k === 'none' ? '' : norm(k)];
      }
      var box = {};
      for (var q = 0; q < SVG_COPY.length; q++) { var v = cs.getPropertyValue(SVG_COPY[q]); if (v && v !== '0px' && v !== 'none' && v !== 'auto' && v !== 'static') box[SVG_COPY[q]] = v; }
      return { sv: sv, vb: vb, W: W, H: H, color: cs.getPropertyValue('color'), va: va === 'baseline' ? 'middle' : va, box: box };
    };
    var draw = function (m) {
      var sv = m.sv, W = m.W, H = m.H, vb = m.vb;
      var cv = sv.__eslCanvas;
      if (!cv) {
        cv = d.createElement('canvas');
        cv.className = (sv.getAttribute('class') || '') + ' __eslsvg';
        var vs = sv.getAttribute('style'); if (vs) cv.setAttribute('style', vs);
        cv.style.display = 'inline-block';
        if (!cv.style.verticalAlign) cv.style.verticalAlign = m.va;
        for (var bp in m.box) if (!cv.style.getPropertyValue(bp)) cv.style.setProperty(bp, m.box[bp], '');
        var lab = sv.getAttribute('aria-label'); if (lab) cv.setAttribute('aria-label', lab);
        sv.__eslCanvas = cv;
      }
      cv.width = Math.round(W); cv.height = Math.round(H);
      cv.style.width = Math.round(W) + 'px'; cv.style.height = Math.round(H) + 'px';
      var c = cv.getContext('2d');
      if (vb.length === 4 && vb[2] > 0 && vb[3] > 0) {
        var s = Math.min(W / vb[2], H / vb[3]);
        c.translate((W - vb[2] * s) / 2, (H - vb[3] * s) / 2); c.scale(s, s); c.translate(-vb[0], -vb[1]);
      }
      var fill0 = sv.getAttribute('fill') || 'black';
      paint(c, sv, { fill: fill0, stroke: sv.getAttribute('stroke') || 'none', sw: 1, op: 1, fo: 1, so: 1, lc: '', lj: '' }, m.color);
      if (cv.parentNode !== sv.parentNode) sv.parentNode.insertBefore(cv, sv);
      sv.style.display = 'none';
      sv.__eslSvgDone = 1;
    };
    var run = function () {
      if (check() !== false) return;
      var t0 = Date.now();
      var list = d.getElementsByTagName('svg'), todo = [];
      for (var i = 0; i < list.length; i++) if (!list[i].__eslSvgDone && list[i].parentNode && (!list[i].parentNode.tagName || list[i].parentNode.tagName.toLowerCase() !== 'svg')) todo.push(list[i]);
      var ms = [];
      for (var j = 0; j < todo.length; j++) { try { var m = measure(todo[j]); if (m) ms.push(m); } catch (e) { todo[j].__eslSvgDone = 1; } }
      for (var k = 0; k < ms.length; k++) { try { draw(ms[k]); } catch (e2) { ms[k].sv.__eslSvgDone = 1; } }
      var lm = w.__eslLayoutMs; if (lm) { lm.svg = (lm.svg || 0) + Date.now() - t0; lm.svgs = (lm.svgs || 0) + ms.length; }
    };
    w.__eslSvgRun = run;
    d.addEventListener('DOMContentLoaded', run, false);
    w.addEventListener('load', run, false);
  })();

  // CSS custom properties set at run time (layer 3). csslower resolves var() ahead of
  // time from the sheets; values a page sets on an element (`style="--x:…"`, React's
  // style.setProperty('--x', …)) it can't see. For those it sends a table (through the
  // shim, into window.__eslRTq): the declarations that use a name with no static
  // value, the sheets' scoped definitions, and the global values they reference.
  // Here: find the elements that set custom properties, work out which declarations
  // that affects, resolve them for each element they match (inheritance: the nearest
  // ancestor defining a name wins; a value is computed where it's defined), and write
  // each as a rule with the original selector plus a per-element attribute, so
  // :hover, ::before, !important and the cascade still behave. Also answers
  // getPropertyValue('--x') on inline styles. (Not computed ones: wrapping
  // getComputedStyle slowed every layout read, and pages rarely ask.)
  if (d.addEventListener && EP && d.querySelectorAll) (function () {
    var R = [], byName = {}, defsByName = {}, G = {}, timer = 0, styleEl = null, lastCss = '', nextId = 0, busy = 0;
    var usedBy = {}, writes = 0, loaded = false, defSeq = 0, runStamp = 0, lastRun = 0, lastSig = '', BUDGET_MS = 800, MAX_TARGETS = 400;
    var definers = [], decls = [], badSel = {}, MAX_RULES = 3000;
    var NAME = /var\(\s*(--[\w-]+)/g;
    var namesIn = function (v) { var out = [], m; NAME.lastIndex = 0; while ((m = NAME.exec(v))) out.push(m[1]); return out; };
    var trim = function (s) { return String(s).replace(/^\s+|\s+$/g, ''); };
    var isVar = function (n) { return typeof n === 'string' && n.charAt(0) === '-' && n.charAt(1) === '-'; };
    var ingest = function () {
      var q = w.__eslRTq;
      if (!q || !q.length) return;
      for (var i = 0; i < q.length; i++) {
        var t = q[i], j, k, ns;
        for (j = 0; j < t.r.length; j++) {
          var e = t.r[j];
          R.push(e); ns = namesIn(e[4]);
          for (k = 0; k < ns.length; k++) (byName[ns[k]] || (byName[ns[k]] = [])).push(e);
        }
        for (j = 0; j < t.d.length; j++) {
          var df = t.d[j]; df.id = ++defSeq; (defsByName[df[2]] || (defsByName[df[2]] = [])).push(df);
          ns = namesIn(df[3]);
          for (k = 0; k < ns.length; k++) (usedBy[ns[k]] || (usedBy[ns[k]] = [])).push(df[2]);
        }
        for (var g in t.g) if (t.g.hasOwnProperty(g)) G[g] = t.g[g];
      }
      q.length = 0;
    };
    // top-level split (outside parens and quotes)
    var split = function (s, ch) {
      var out = [], lvl = 0, st = 0, qt = '';
      for (var i = 0; i < s.length; i++) {
        var c = s.charAt(i);
        if (qt) { if (c === qt) qt = ''; continue; }
        if (c === '"' || c === "'") qt = c;
        else if (c === '(' || c === '[') lvl++;
        else if (c === ')' || c === ']') lvl--;
        else if (c === ch && !lvl) { out.push(s.slice(st, i)); st = i + 1; }
      }
      out.push(s.slice(st));
      return out;
    };
    var parseStyle = function (txt) {
      var o = null, parts = split(txt || '', ';');
      for (var i = 0; i < parts.length; i++) {
        var p = parts[i], c = p.indexOf(':');
        if (c < 0) continue;
        var n = trim(p.slice(0, c));
        if (isVar(n)) (o || (o = {}))[n] = trim(p.slice(c + 1)).replace(/\s*!important$/, '');
      }
      return o;
    };
    var mqCache = {};
    // csslower lowered these to min/max-width/height in px: evaluated here directly
    // (matchMedia's probe <style> restyles the whole page, per query)
    var mq = function (q) {
      if (!q) return true;
      if (q in mqCache) return mqCache[q];
      var de = d.documentElement, W = (de && de.clientWidth) || w.innerWidth, H = (de && de.clientHeight) || w.innerHeight;
      var any = false, list = split(q, ',');
      for (var i = 0; i < list.length && !any; i++) {
        var t = trim(list[i]).toLowerCase(), neg = false, ok = true;
        if (/^not\s/.test(t)) { neg = true; t = t.slice(4); }
        t = t.replace(/^only\s+/, '');
        var parts = t.split(/\s+and\s+/);
        for (var j = 0; j < parts.length && ok; j++) {
          var c = trim(parts[j]), m;
          if (c === 'screen' || c === 'all' || c === '') continue;
          if (c === 'print' || c === 'speech') { ok = false; continue; }
          m = c.match(/^\(\s*(min|max)-(width|height)\s*:\s*([\d.]+)px\s*\)$/);
          if (m) {
            var v = m[2] === 'width' ? W : H, n = parseFloat(m[3]);
            ok = m[1] === 'min' ? v >= n : v <= n;
          } else if (/^\(\s*orientation\s*:\s*landscape\s*\)$/.test(c)) ok = W >= H;
          else if (/^\(\s*orientation\s*:\s*portrait\s*\)$/.test(c)) ok = H > W;
          else ok = false;   // features this browser can't have (hover, color schemes, ...)
        }
        any = neg ? !ok : ok;
      }
      return (mqCache[q] = any);
    };
    var matches = function (el, sel) {
      if (badSel[sel]) return false;
      try { return el.matches ? el.matches(sel) : el.webkitMatchesSelector(sel); } catch (e) { badSel[sel] = 1; return false; }
    };
    // [value, element it's defined on] for name n as seen from el
    // a definition's elements, marked once per run (testing each ancestor with
    // matches() for every definition cost seconds on GitHub)
    var deadline = 0, where = '', OVER = {};
    var tick = function (at) { where = at; if (deadline && Date.now() > deadline) throw OVER; };
    var defOn = function (df, a) {
      if (df.stamp !== runStamp) {
        tick('def ' + df[0].slice(0, 80));
        df.stamp = runStamp;
        var key = '__eslD' + df.id, els = null;
        if (!badSel[df[0]] && mq(df[1])) { try { els = d.querySelectorAll(df[0]); } catch (e) { badSel[df[0]] = 1; } }
        if (els) for (var i = 0; i < els.length; i++) els[i][key] = runStamp;
      }
      return a['__eslD' + df.id] === runStamp;
    };
    var lookup = function (n, el) {
      var ds = defsByName[n];
      for (var a = el; a && a.nodeType === 1; a = a.parentNode) {
        if (a.__eslRV && a.__eslRV.hasOwnProperty(n)) return [a.__eslRV[n], a];
        if (ds) for (var i = ds.length - 1; i >= 0; i--) if (defOn(ds[i], a)) return [ds[i][3], a];
      }
      return G.hasOwnProperty(n) ? [G[n], d.documentElement] : null;
    };
    // a name's value where it's defined, computed once per pass (memo on the
    // defining element); a name that refers back to itself is invalid, as in CSS
    var memoStamp = 1, BUSY = {};
    var noInset = function (v) {
      var k = [], ls = split(v, ',');
      for (var i = 0; i < ls.length; i++) if (!/(^|\s)inset(\s|$)/.test(trim(ls[i]))) k.push(trim(ls[i]));
      return k.length ? k.join(',') : 'none';
    };
    var resolveName = function (n, el, depth) {
      var f = lookup(n, el);
      if (!f) return null;
      var a = f[1], m = a.__eslM;
      if (!m || m.s !== memoStamp) m = a.__eslM = { s: memoStamp, v: {} };
      if (m.v.hasOwnProperty(n)) return m.v[n] === BUSY ? null : m.v[n];
      m.v[n] = BUSY;
      var r = subst(f[0], a, depth + 1);
      m.v[n] = r;
      return r;
    };
    var subst = function (v, el, depth) {
      if (depth > 16) return null;
      tick('subst ' + v.slice(0, 60));
      var out = '', i = 0;
      for (;;) {
        var k = v.indexOf('var(', i);
        if (k < 0) { out += v.slice(i); break; }
        out += v.slice(i, k);
        var p = k + 4, lvl = 1;
        while (p < v.length && lvl) { var c = v.charAt(p); if (c === '(') lvl++; else if (c === ')') lvl--; p++; }
        if (lvl) return null;
        var parts = split(v.slice(k + 4, p - 1), ','), name = trim(parts[0]);
        var fb = parts.length > 1 ? trim(parts.slice(1).join(',')) : null, r = resolveName(name, el, depth);
        if (r === null && fb !== null) r = subst(fb, el, depth + 1);
        if (r === null) return null;
        out += r; i = p;
      }
      return out;
    };
    var PSEUDO_EL = /::?(before|after|first-line|first-letter|selection|placeholder|marker|backdrop|-webkit-[a-z-]+|-moz-[a-z-]+)(\([^)]*\))?\s*$/i;
    var DYNAMIC = /:(hover|focus-visible|focus-within|focus|active|visited)\b/g;
    // the elements that set custom properties now
    var collect = function () {
      var i, el, rv, names = {}, n = 0;
      for (i = 0; i < definers.length; i++) definers[i].__eslRV = null;
      definers = [];
      var els = d.querySelectorAll('[style*="--"]');
      for (i = 0; i < els.length; i++) {
        el = els[i]; rv = parseStyle(el.getAttribute('style'));
        if (rv) { el.__eslRV = rv; definers.push(el); }
      }
      if (decls.length) {
        var all = d.getElementsByTagName('*');
        for (i = 0; i < all.length; i++) {
          el = all[i]; var st = el.style;
          if (st && st.__eslv) {
            rv = el.__eslRV || (el.__eslRV = {});
            for (var k in st.__eslv) if (st.__eslv.hasOwnProperty(k)) rv[k] = st.__eslv[k];
            if (definers.indexOf(el) < 0) definers.push(el);
          }
        }
      }
      for (i = 0; i < definers.length; i++) for (var nm in definers[i].__eslRV) if (!names[nm]) { names[nm] = 1; n++; }
      return n ? names : null;
    };
    var run = function () {
      timer = 0;
      ingest();
      if (!R.length || !d.body) return;
      var t0 = Date.now();
      runStamp = t0; lastRun = t0; memoStamp++;
      mqCache = {};
      tick('collect');
      var aff = collect();
      if (!aff) { if (lastCss) write(''); return; }
      // nothing that matters changed since the last run: skip (GitHub inserts nodes
      // for a minute after load, and a run costs ~0.5 s)
      tick('sig');
      var sig = R.length + '|' + d.getElementsByTagName('*').length + '|' + decls.length;
      for (var si = 0; si < definers.length; si++) sig += '|' + definers[si].getAttribute('style');
      if (sig === lastSig) return;
      lastSig = sig;
      // names whose definitions depend on the ones set at run time
      var work = [];
      for (var an in aff) work.push(an);
      while (work.length) {
        var up = usedBy[work.pop()];
        if (up) for (var ui = 0; ui < up.length; ui++) if (!aff[up[ui]]) { aff[up[ui]] = 1; work.push(up[ui]); }
      }
      var rules = [], stamp = {}, mark = [];
      for (var name in aff) {
        var es = byName[name];
        if (!es) continue;
        for (var e = 0; e < es.length && rules.length < MAX_RULES && Date.now() - t0 < BUDGET_MS; e++) {
          var en = es[e];
          if (en.__eslRun === t0) continue;
          en.__eslRun = t0;
          var parts = split(en[0], ',');
          for (var pi = 0; pi < parts.length; pi++) {
            var part = trim(parts[pi]), pm = part.match(PSEUDO_EL);
            var host = trim((pm ? part.slice(0, pm.index) : part).replace(DYNAMIC, ''));
            if (!host || host === '*' || badSel[host]) continue;   // every element: not worth it
            var ts;
            try { ts = d.querySelectorAll(host); } catch (x) { badSel[host] = 1; continue; }
            for (var ti = 0; ti < ts.length && ti < MAX_TARGETS && rules.length < MAX_RULES; ti++) {
              var t = ts[ti], v = subst(en[4], t, 0);
              if (v === null) continue;
              // inset layers paint an opaque copy of a rounded box (csslower's no_inset)
              if (/box-shadow$/.test(en[3]) && /\binset\b/.test(v)) v = noInset(v);
              var id = t.__eslRid || (t.__eslRid = ++nextId);
              if (!stamp[id]) { stamp[id] = 1; mark.push(t); }
              var sel = pm ? part.slice(0, pm.index) + '[data-eslrt="' + id + '"]' + part.slice(pm.index) : part + '[data-eslrt="' + id + '"]';
              var rule = sel + '{' + en[3] + ':' + v + (en[2] ? '!important' : '') + '}';
              rules.push(en[1] ? '@media ' + en[1] + '{' + rule + '}' : rule);
            }
          }
        }
      }
      for (var mi = 0; mi < mark.length; mi++)
        if (mark[mi].getAttribute('data-eslrt') !== String(mark[mi].__eslRid)) mark[mi].setAttribute('data-eslrt', String(mark[mi].__eslRid));
      write(rules.join('\n'));
      var lm = w.__eslLayoutMs; if (lm) { lm.vars = (lm.vars || 0) + Date.now() - t0; lm.varRules = rules.length; }
    };
    var write = function (css) {
      if (css === lastCss) return;
      lastCss = css;
      busy++; writes++;
      if (!styleEl) {
        styleEl = d.createElement('style');
        styleEl.setAttribute('data-esl', 'vars');
        (d.head || d.documentElement).appendChild(styleEl);
      }
      styleEl.textContent = css;
      busy--;
    };
    var safeRun = function () {
      var t = Date.now();
      deadline = t + 3 * BUDGET_MS;
      try { run(); } catch (e) {
        timer = 0;
        w.__eslRTerr = e === OVER ? 'over budget at ' + where : String(e && e.stack || e);
      }
      deadline = 0;
      var lm = w.__eslLayoutMs;
      if (lm) { lm.vMax = Math.max(lm.vMax || 0, Date.now() - t); lm.vWrites = writes; }
    };
    // Every rewrite of the sheet makes WebKit restyle the whole page (over a second on
    // GitHub): runs prompted by page growth alone are spaced 8 s apart once loaded
    var schedule = function (ms, growth) {
      if (timer) return;
      var gap = lastRun ? (growth && loaded ? 8000 : 2000) - (Date.now() - lastRun) : 0;
      timer = setTimeout(safeRun, Math.max(ms, gap));
    };
    w.__eslRTrun = safeRun;
    // ask the shim for tables queued since the last script: compiling any script does it
    var flush = function () {
      busy++;
      try {
        var s = d.createElement('script');
        s.text = ';';
        (d.head || d.documentElement).appendChild(s);
        s.parentNode.removeChild(s);
      } catch (e) {}
      busy--;
    };
    w.__eslRTgo = function () { schedule(30); };
    var CSD = w.CSSStyleDeclaration && w.CSSStyleDeclaration.prototype;
    if (CSD && CSD.setProperty) {
      var oSet = CSD.setProperty, oGet = CSD.getPropertyValue, oRem = CSD.removeProperty;
      CSD.setProperty = function (n, v) {
        if (!isVar(n)) return oSet.apply(this, arguments);
        (this.__eslv || (this.__eslv = {}))[n] = trim(v == null ? '' : v);
        lastSig = '';
        if (decls.indexOf(this) < 0) decls.push(this);
        if (R.length) schedule(50);
      };
      CSD.getPropertyValue = function (n) {
        if (!isVar(n)) return oGet.apply(this, arguments);
        return this.__eslv && this.__eslv.hasOwnProperty(n) ? this.__eslv[n] : '';
      };
      CSD.removeProperty = function (n) {
        if (!isVar(n)) return oRem.apply(this, arguments);
        var old = this.__eslv && this.__eslv[n];
        if (this.__eslv) delete this.__eslv[n];
        lastSig = '';
        if (R.length) schedule(50);
        return old || '';
      };
    }
    var later = 0;
    var onInsert = function () {
      if (later || busy) return;   // our own <script>/<style> inserts don't count
      later = setTimeout(function () { later = 0; flush(); if (R.length || (w.__eslRTq && w.__eslRTq.length)) schedule(0, true); }, 400);
    };
    // directly, not on a timer: GitHub's timers fire late or not at all during a load,
    // and the layout pass after this (its listeners come later) needs the values
    // (Primer's sidebar width is a runtime custom property)
    d.addEventListener('DOMContentLoaded', function () { flush(); safeRun(); }, false);
    w.addEventListener('load', function () { loaded = true; flush(); safeRun(); }, false);
    d.addEventListener('DOMNodeInserted', onInsert, false);
  })();

  // flex-wrap. The 2009 -webkit-box can't wrap, so a wrapping row of tiles becomes
  // one endless line and the browser zooms the whole page out to fit it. csslower
  // marks every rule that asks for wrapping with -webkit-box-lines:multiple, which
  // WebKit 534 cascades but never lays out, so the cascade has already decided which
  // elements wrap, even when display:flex and flex-wrap:wrap sit in separate utility
  // rules. Here, a horizontal box that carries the marker becomes a block whose
  // children float left: they fill a line and wrap, as flex-wrap would (no grow,
  // shrink or justify). Elements the page hides stay hidden: an element is only
  // marked while its own computed display is a box, and a resize starts over.
  if (d.addEventListener && w.getComputedStyle && d.getElementsByTagName) (function () {
    var CLS = '__eslw', re = /(^|\s)__eslw(\s|$)/, styled = 0, timer = 0;
    var style = function () {
      if (styled) return;
      var h = d.head || d.getElementsByTagName('head')[0];
      if (!h) return;
      var s = d.createElement('style');
      // three classes outrank the single-class utility that made it a box
      s.appendChild(d.createTextNode(
        '.__eslw.__eslw.__eslw{display:block!important}' +
        '.__eslw.__eslw.__eslwi{display:inline-block!important}' +
        '.__eslw.__eslw.__eslw>*{float:left}' +
        '.__eslw.__eslw.__eslw:after{content:"";display:table;clear:both}' +
        '.__eslw.__eslw.__eslw>.__eslwc{clear:left}' +
        '.__esls.__esls.__esls{-webkit-box-flex:0.0001!important}' +
        '.__eslr:after{content:"";display:table;clear:both}'));
      h.appendChild(s);
      styled = 1;
    };
    var scan = function () {
      timer = 0;
      if (!d.body) return;
      var t0 = Date.now(), all = d.body.getElementsByTagName('*'), hits = [], boxes = [], cts = [], rowc = [];
     
      for (var i = 0; i < all.length; i++) {
        var el = all[i];
        if (re.test(el.className || '')) continue;
        var cs = w.getComputedStyle(el, null);
        if (!cs) continue;
        var disp = cs.getPropertyValue('display');
        if (el.__eslCt || (cs.getPropertyValue('-webkit-marquee-style') === 'alternate' && disp !== 'none')) cts.push([el, cs]);
        if (disp === 'block' && el.__eslRow !== 2 && cs.getPropertyValue('-webkit-box-lines') === 'multiple'
            && cs.getPropertyValue('-webkit-box-orient') !== 'vertical') rowc.push(el);
        if (disp !== '-webkit-box' && disp !== '-webkit-inline-box') continue;
        boxes.push(el);
        if (cs.getPropertyValue('-webkit-box-lines') !== 'multiple') continue;
        if (cs.getPropertyValue('-webkit-box-orient') === 'vertical') continue;   // a column doesn't widen the page
        hits.push([el, disp === '-webkit-inline-box']);
      }
      // display:contents (csslower marks it): in a horizontal box, the element's
      // children should be that box's items; an inline horizontal box that grows
      // lays them out in a row the same way. Elsewhere a block is the nearest match.
      var ctw = [];
      for (var c = 0; c < cts.length; c++) {
        var ce = cts[c][0], on = cts[c][1].getPropertyValue('-webkit-marquee-style') === 'alternate', want = 0;
        if (on && ce.parentNode && ce.parentNode.nodeType === 1) {
          var pc = w.getComputedStyle(ce.parentNode, null), pd = pc && pc.getPropertyValue('display');
          if ((pd === '-webkit-box' || pd === '-webkit-inline-box') && pc.getPropertyValue('-webkit-box-orient') !== 'vertical') want = pc.getPropertyValue('-webkit-box-align') || 'stretch';
        }
        if (want !== (ce.__eslCt || 0)) ctw.push([ce, want]);
      }
      for (c = 0; c < ctw.length; c++) {
        var cx = ctw[c][0], st = cx.style;
        if (ctw[c][1]) { st.display = '-webkit-box'; st.webkitBoxFlex = '1'; st.webkitBoxAlign = ctw[c][1]; cx.__eslCt = ctw[c][1]; }
        else { st.display = ''; st.webkitBoxFlex = ''; st.webkitBoxAlign = ''; cx.__eslCt = 0; }
      }
     
      rows1(rowc);
      if (hits.length) {
        style();
        for (var j = 0; j < hits.length; j++)
          hits[j][0].className += ' ' + CLS + (hits[j][1] ? ' __eslwi' : '');
      }
     
      if (w.__eslSvgRun) w.__eslSvgRun();
     
      var t1 = Date.now();
      shrink();
     
      var t2 = Date.now(), marked = d.getElementsByClassName ? d.getElementsByClassName(CLS) : [], ml = [];
      for (var r = 0; r < marked.length; r++) ml.push(marked[r]);
      rowsAll(ml);
     
      var t3 = Date.now(), pb = [];
      for (var b = 0; b < boxes.length; b++) if (boxes[b].className.indexOf(CLS) < 0) pb.push(boxes[b]);
      placeAll(pb);
      var t4 = Date.now(), lt = w.__eslLayoutMs || (w.__eslLayoutMs = { runs: 0, scan: 0, shrink: 0, rows: 0, place: 0 });
      lt.runs++; lt.scan += t1 - t0; lt.shrink += t2 - t1; lt.rows += t3 - t2; lt.place += t4 - t3;
     
    };
    // Absolutely positioned children of a flex container. With left/right (or
    // top/bottom) both auto, a modern flex container puts such a child where
    // justify-content and align-items say, as if it were the only item: Apple's hero
    // images (width:100%, justify-content:center) sit at x 0. The 2009 box puts it
    // after the in-flow items instead (x 599 there), and the tile's overflow clip cuts
    // it off. Set left/top to the flex position, in the child's containing block.
    var owned = [];
    // reads first, writes after: a write between two reads makes the next read lay
    // out the whole page again, and GitHub has thousands of flex boxes
    var placeAll = function (boxes) {
      var writes = [];
      var at = function (how, room) { return how === 'center' ? room / 2 : how === 'end' ? room : 0; };
      for (var b = 0; b < boxes.length; b++) {
        var box = boxes[b], abs = [];
        for (var k = box.firstChild; k; k = k.nextSibling) {
          if (k.nodeType !== 1) continue;
          var kc = w.getComputedStyle(k, null);
          if (kc && kc.getPropertyValue('position') === 'absolute' && kc.getPropertyValue('display') !== 'none') abs.push([k, kc]);
          // A flex item is its own formatting context, so a child's negative margin
          // stays inside it (GitHub's nav: margin-block:-20px + padding-block:20px
          // gives a 28px item); here it collapsed through and the item was 68px tall.
          // A vertical -webkit-box keeps child margins in, as a flex item does.
          else if (kc && !k.__eslUnc && /^(block|list-item)$/.test(kc.getPropertyValue('display'))) {
            var f = k.firstElementChild || null, l = k.lastElementChild || null;
            if (f && !px(kc, 'padding-top') && !px(kc, 'border-top-width')) {
              var fc = w.getComputedStyle(f, null), lc = f === l ? fc : (l && w.getComputedStyle(l, null));
              if ((fc && px(fc, 'margin-top') < 0) || (lc && !px(kc, 'padding-bottom') && !px(kc, 'border-bottom-width') && px(lc, 'margin-bottom') < 0)) writes.push([k, 'u']);
            }
          }
        }
        if (!abs.length) continue;
        var bc = w.getComputedStyle(box, null);
        if (!bc) continue;
        var vert = bc.getPropertyValue('-webkit-box-orient') === 'vertical',
            pack = bc.getPropertyValue('-webkit-box-pack'), align = bc.getPropertyValue('-webkit-box-align'),
            br = box.getBoundingClientRect(),
            cx = br.left + px(bc, 'border-left-width') + px(bc, 'padding-left'),
            cy = br.top + px(bc, 'border-top-width') + px(bc, 'padding-top'),
            cw = box.clientWidth - px(bc, 'padding-left') - px(bc, 'padding-right'),
            ch = box.clientHeight - px(bc, 'padding-top') - px(bc, 'padding-bottom');
        for (var a = 0; a < abs.length; a++) {
          var c = abs[a][0], cc = abs[a][1], mine = c.__eslAbs || {};
          var cb = c.offsetParent || d.body, cr = cb.getBoundingClientRect();
          var ox = cr.left + (cb.clientLeft || 0), oy = cr.top + (cb.clientTop || 0);
          if (mine.x || (cc.getPropertyValue('left') === 'auto' && cc.getPropertyValue('right') === 'auto'))
            writes.push([c, 'x', Math.round(cx + at(vert ? align : pack, cw - c.offsetWidth) - px(cc, 'margin-left') - ox) + 'px']);
          if (mine.y || (cc.getPropertyValue('top') === 'auto' && cc.getPropertyValue('bottom') === 'auto'))
            writes.push([c, 'y', Math.round(cy + at(vert ? pack : align, ch - c.offsetHeight) - px(cc, 'margin-top') - oy) + 'px']);
        }
      }
      for (var i = 0; i < writes.length; i++) {
        if (writes[i][1] === 'u') { var u = writes[i][0]; u.__eslUnc = 1; u.style.display = '-webkit-box'; u.style.webkitBoxOrient = 'vertical'; continue; }
        var el = writes[i][0], ax = writes[i][1], v = writes[i][2], m = el.__eslAbs || (el.__eslAbs = {});
        var prop = ax === 'x' ? 'left' : 'top';
        if (el.style[prop] !== v) el.style[prop] = v;
        if (!m[ax]) { m[ax] = 1; owned.push(el); }
      }
    };
    // A wrapping row whose display:flex sat in the same rule as flex-wrap is a plain
    // block here (csslower drops the box so it can't overflow), and its items stack.
    // Often everything would fit on one line: Primer's page body is ContentWrapper
    // (flex:1 1 0; width:100%) beside the sidebar, which went below the README.
    // When the items fit by their flex-basis (csslower's marker, see flex_basis) and
    // one of them grows, lay the line out with floats: rigid items shrink to fit, the
    // growing ones share the room left. (Not a horizontal -webkit-box: 534 lays its
    // flexible children out again and again, and around GitHub's nested boxes that
    // layout never finished.)
    var basisOf = function (kc, avail) {
      var m = kc.getPropertyValue('-webkit-marquee-increment');
      if (!m || m === '6px') return null;
      var v = parseFloat(m);
      if (isNaN(v)) return null;
      return /%$/.test(m) ? avail * v / 100 : v;
    };
    var rowsOn = [];
    var unrow = function (el) {
      el.className = el.className.replace(/(^|\s)__eslr(?=\s|$)/g, '');
      for (var k = el.firstChild; k; k = k.nextSibling) if (k.nodeType === 1 && k.__eslRk) {
        k.style.cssFloat = ''; k.style.width = ''; k.style.maxWidth = ''; k.__eslRk = 0;
      }
    };
    var rows1 = function (cands) {
      var go = [], i, k;
      // rows laid out before are measured again (a sidebar's width may have come since)
      for (i = 0; i < cands.length; i++) if (cands[i].__eslRow === 1) { unrow(cands[i]); cands[i].__eslRow = 0; }
      for (i = 0; i < cands.length; i++) {
        var el = cands[i], ec = w.getComputedStyle(el, null), kids = [], grow = 0, n = 0, ord = -1, inOrder = true;
        if (!ec || el.clientWidth < 100) continue;   // not laid out (inside display:none)
        for (k = el.firstChild; k; k = k.nextSibling) {
          if (k.nodeType !== 1) continue;
          var kc = w.getComputedStyle(k, null);
          if (!kc || kc.getPropertyValue('display') === 'none') continue;
          var pos = kc.getPropertyValue('position');
          if (pos === 'absolute' || pos === 'fixed') continue;
          n++;
          var o = parseFloat(kc.getPropertyValue('-webkit-box-ordinal-group')) || 1;
          if (o < ord) inOrder = false;   // floats follow source order
          ord = o;
          var fl = parseFloat(kc.getPropertyValue('-webkit-box-flex')) || 0;
          if (fl > 0 && basisOf(kc, 1) !== null) grow += fl; else fl = 0;
          kids.push([k, kc, fl]);
        }
        if (n < 2) continue;   // children not there yet (React): try again next scan
        el.__eslRow = 2;
        if (n <= 8 && grow && inOrder) go.push([el, kids, ec, el.clientWidth - px(ec, 'padding-left') - px(ec, 'padding-right'), grow]);
      }
      if (!go.length) return;
      style();
      // rigid items float first, which makes them shrink to fit wherever they sit; the
      // growing ones are left alone until their width is known (laying README-sized
      // content out at 0px wide took minutes)
      for (i = 0; i < go.length; i++) {
        go[i][0].className += ' __eslr';
        for (k = 0; k < go[i][1].length; k++) {
          var it = go[i][1][k];
          if (!it[2]) { it[0].__eslRk = 1; it[0].style.cssFloat = 'left'; }
        }
      }
      var plan = [];
      for (i = 0; i < go.length; i++) {
        var avail = go[i][3], used = 0, mins = 0, g = [];
        for (k = 0; k < go[i][1].length; k++) {
          var t = go[i][1][k], tc = t[1], out = px(tc, 'margin-left') + px(tc, 'margin-right');
          if (!t[2]) { used += t[0].getBoundingClientRect().width + out; continue; }
          var edge = px(tc, 'padding-left') + px(tc, 'padding-right') + px(tc, 'border-left-width') + px(tc, 'border-right-width');
          var bb = tc.getPropertyValue('box-sizing') === 'border-box', b = Math.max(basisOf(tc, avail), px(tc, 'min-width'));
          used += out + (bb ? 0 : edge);
          mins += b;
          g.push([t[0], b, t[2], bb ? edge : 0]);
        }
        plan.push([go[i][0], avail - used - mins, g, go[i][4]]);
      }
      for (i = 0; i < plan.length; i++) {
        var room = plan[i][1];
        if (room < -0.5) { unrow(plan[i][0]); continue; }   // doesn't fit on one line: leave it stacked
        for (k = 0; k < plan[i][2].length; k++) {
          var gi = plan[i][2][k], wpx = Math.floor(gi[1] + room * gi[2] / plan[i][3]);
          gi[0].__eslRk = 1; gi[0].style.cssFloat = 'left'; gi[0].style.maxWidth = 'none';
          gi[0].style.width = Math.max(wpx, gi[3]) + 'px';
        }
        plan[i][0].__eslRow = 1;
        if (rowsOn.indexOf(plan[i][0]) < 0) rowsOn.push(plan[i][0]);
      }
    };
    // Floats alone snag: a short tile catches under a taller one on the line above,
    // leaving ragged columns. Break the lines the way flex-wrap does instead: fill a
    // line with the children's margin boxes, and the first child of each next line
    // gets clear:left, so a line starts below the tallest tile of the one before.
    var px = function (cs, n) { return parseFloat(cs.getPropertyValue(n)) || 0; };
    var rowsAll = function (boxes) {
      var kidsOf = [], b, k, i;
      for (b = 0; b < boxes.length; b++) {
        var kids = [];
        for (k = boxes[b].firstChild; k; k = k.nextSibling)
          if (k.nodeType === 1) {
            if (/(^|\s)__eslwc(\s|$)/.test(k.className || '')) k.className = k.className.replace(/(^|\s)__eslwc(?=\s|$)/g, '');
            kids.push(k);
          }
        kidsOf.push(kids);
      }
      var breaks = [];
      for (b = 0; b < boxes.length; b++) {
        var bc = w.getComputedStyle(boxes[b], null);
        if (!bc) continue;
        var avail = boxes[b].clientWidth - px(bc, 'padding-left') - px(bc, 'padding-right'), x = 0;
        for (i = 0; i < kidsOf[b].length; i++) {
          var kid = kidsOf[b][i], kc = w.getComputedStyle(kid, null);
          if (!kc || kc.getPropertyValue('display') === 'none') continue;
          var pos = kc.getPropertyValue('position');
          if (pos === 'absolute' || pos === 'fixed') continue;
          var wd = kid.getBoundingClientRect().width + px(kc, 'margin-left') + px(kc, 'margin-right');
          if (x > 0 && x + wd > avail + 0.5) { breaks.push(kid); x = 0; }
          x += wd;
        }
      }
      for (i = 0; i < breaks.length; i++) breaks[i].className += ' __eslwc';
    };
    // flex-shrink. A modern flex item shrinks by default (flex-shrink:1); the 2009
    // box only shrinks children that are flexible (-webkit-box-flex > 0), so a row
    // holding a width:100% item next to others overflows (GitHub's header). For a
    // horizontal box whose in-flow children run past its right edge, and that isn't
    // a scroller (overflow other than visible: carousels overflow on purpose), its
    // widest rigid child gets a tiny flex, which lets the old box shrink it toward its
    // min-content width. A few rounds: a row may need more than one child to give way,
    // and inner rows change once their parent narrows.
    var shrink = function () {
      for (var round = 0; round < 3; round++) {
        var boxes = d.body.getElementsByTagName('*'), todo = [];
        for (var i = 0; i < boxes.length; i++) {
          var b = boxes[i], c = w.getComputedStyle(b, null);
          if (!c || c.getPropertyValue('display') !== '-webkit-box') continue;
          if (c.getPropertyValue('-webkit-box-orient') === 'vertical') continue;
          if (c.getPropertyValue('overflow-x') !== 'visible') continue;
          var right = b.getBoundingClientRect().right, widest = null, ww = 0, over = false;
          for (var k = b.firstChild; k; k = k.nextSibling) {
            if (k.nodeType !== 1) continue;
            var kc = w.getComputedStyle(k, null);
            if (!kc || kc.getPropertyValue('display') === 'none') continue;
            var pos = kc.getPropertyValue('position');
            if (pos === 'absolute' || pos === 'fixed') continue;
            var kr = k.getBoundingClientRect();
            if (kr.right > right + 1) over = true;
            if (parseFloat(kc.getPropertyValue('-webkit-box-flex')) === 0 && kr.width > ww
                && !/(^|\s)__esls(\s|$)/.test(k.className || '')) { widest = k; ww = kr.width; }
          }
          // only the widest: the old box would squeeze every flexible child, even
          // below its text (nav links overlapping); a modern row gives way mostly at
          // the big width:100% item, and the next round takes the next one if needed
          if (over && widest) todo.push(widest);
        }
        if (!todo.length) return;
        style();
        for (var t = 0; t < todo.length; t++) todo[t].className += ' __esls';
      }
    };
    var inScan = 0;
    var scanNow = function () {
      if (inScan) return;
      if (timer) { clearTimeout(timer); timer = 0; }
      inScan = 1;
      try { scan(); } finally { inScan = 0; }
    };
    var later = function (ms) { if (!timer) timer = setTimeout(scanNow, ms); };
    var reset = function () {
      for (var o = 0; o < owned.length; o++) {
        var a = owned[o].__eslAbs;
        if (a && a.x) owned[o].style.left = '';
        if (a && a.y) owned[o].style.top = '';
        owned[o].__eslAbs = null;
      }
      owned = [];
      for (var ri = 0; ri < rowsOn.length; ri++) unrow(rowsOn[ri]);
      rowsOn = [];
      var rs = d.body ? d.body.getElementsByTagName('*') : [];
      for (ri = 0; ri < rs.length; ri++) if (rs[ri].__eslRow) rs[ri].__eslRow = 0;
      var list = [];
      if (d.getElementsByClassName) {
        var m = d.getElementsByClassName(CLS), m2 = d.getElementsByClassName('__esls'),
            m3 = d.getElementsByClassName('__eslwc');
        for (var i = 0; i < m.length; i++) list.push(m[i]);
        for (i = 0; i < m2.length; i++) list.push(m2[i]);
        for (i = 0; i < m3.length; i++) list.push(m3[i]);
      }
      for (var k = 0; k < list.length; k++)
        list[k].className = list[k].className.replace(/(^|\s)__esl(wi?|wc|s)(?=\s|$)/g, '');
      later(200);
    };
    // content added later (React, lazy sections): rescan once the DOM settles. A
    // mutation listener slows every DOM change in this WebKit, so it only lives
    // until 15 s after load.
    var inserted = function () { later(500); };
    d.addEventListener('DOMNodeInserted', inserted, false);
    d.addEventListener('DOMContentLoaded', function () { scanNow(); }, false);
    w.addEventListener('load', function () {
      scanNow();
      setTimeout(function () { d.removeEventListener('DOMNodeInserted', inserted, false); later(0); }, 15000);
    }, false);
    w.addEventListener('resize', reset, false);
  })();

  // document.currentScript: the last script element in the document is the
  // running one for parser-inserted scripts, which is the common case.
  if (!('currentScript' in d)) {
    try {
      Object.defineProperty(d, 'currentScript', { configurable: true, get: function () {
        var s = d.getElementsByTagName('script');
        return s.length ? s[s.length - 1] : null;
      } });
    } catch (e) {}
  }
})(this);
